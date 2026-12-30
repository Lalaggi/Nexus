"""Tool registry and the shared execution context."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from ..db import Database

log = logging.getLogger(__name__)


@dataclass
class ToolResult:
    content: str
    summary: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    ok: bool = True
    # Optional native media content: [{"kind", "modality", "label", "mime",
    # "data", ...}] where data is base64 (raw, no data: prefix) and kind is
    # image|audio|video|file. The agent loop turns these into the matching
    # OpenRouter content parts for the next model step and never persists them.
    media: list[dict[str, Any]] = field(default_factory=list)
    # When True the agent loop ends the turn instead of continuing: the
    # result needs the user (ask_questions) before the model can proceed.
    awaiting_user: bool = False

    def as_message(self) -> str:
        return self.content


@dataclass
class ToolContext:
    chat_id: str
    db: Database
    # The assistant message/node this turn is streaming into. Tools that
    # attach state to the reply being built (ask_questions) need both.
    message_id: str = ""
    node_id: str = ""
    emit: Callable[[dict], Awaitable[None]] | None = None
    # Set when the user presses Stop for this turn. Long-running tools
    # (sandbox) race their work against this event so Stop takes effect
    # immediately instead of after the tool's own timeout. The agent loop
    # also checks it between steps, and runs.py escalates to cancelling
    # the run task if a tool never checks it (see RunRegistry._begin_cancel).
    cancel: asyncio.Event | None = None
    supports_vision: bool = True
    # OpenRouter-listed input modalities for the resolved model, or None when
    # unknown. Native audio/video/file parts require the modality to be
    # explicitly listed; images keep the legacy unknown-counts-as-yes rule.
    input_modalities: frozenset[str] | None = None
    provider_id: str = ""

    def has_modality(self, modality: str) -> bool:
        return self.input_modalities is not None and modality in self.input_modalities

    @property
    def supports_image(self) -> bool:
        return self.supports_vision and (
            self.input_modalities is None or "image" in self.input_modalities
        )

    async def notify(self, event: dict) -> None:
        # A UI/transport failure must not turn a successful tool call into a
        # reported tool failure in the agent loop.
        if self.emit is None:
            return
        try:
            await self.emit(event)
        except Exception:
            log.exception("Failed to emit tool event %s", event.get("type"))

    async def notify_tasks(self) -> None:
        tasks = await self.db.list_tasks(self.chat_id)
        chat = await self.db.get_chat(self.chat_id)
        await self.notify({"type": "tasks", "tasks": tasks, "goal": (chat or {}).get("goal", "")})


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[ToolContext, dict], Awaitable[ToolResult]]

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


_REGISTRY: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    _REGISTRY[tool.name] = tool
    return tool


def all_tools() -> list[Tool]:
    return list(_REGISTRY.values())


def schemas(enabled: set[str] | None = None) -> list[dict]:
    return [t.schema() for t in _REGISTRY.values() if enabled is None or t.name in enabled]


async def execute(name: str, raw_args: str | dict, ctx: ToolContext) -> ToolResult:
    tool = _REGISTRY.get(name)
    if tool is None:
        return ToolResult(
            content=f"Unknown tool: {name}. Available tools: {', '.join(sorted(_REGISTRY))}",
            ok=False,
            summary="Unknown tool",
        )
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError as exc:
            # Include a bounded snippet of what was received so the model can
            # see where its call was cut off and re-issue it in smaller pieces.
            snippet = raw_args.strip()[:500]
            return ToolResult(
                content=f"Invalid JSON arguments for {name}: {exc}. Received: {snippet}",
                ok=False,
                summary="Bad arguments",
            )
    else:
        args = raw_args
    if not isinstance(args, dict):
        return ToolResult(content=f"Arguments for {name} must be an object.", ok=False)

    try:
        return await tool.handler(ctx, args)
    except Exception as exc:  # tool failures must never kill the stream
        return ToolResult(
            content=f"{name} failed: {type(exc).__name__}: {exc}",
            ok=False,
            summary="Tool failed",
        )


def load_builtin_tools() -> None:
    # `browser` registers its tools only when ASSISTANT_BROWSER_ENABLED is set
    # (see tools/browser.py); importing it is always safe (Playwright is
    # imported lazily, only when a session actually connects).
    from . import browser, clarify, edit, email, files, notes, sandbox, search, tasks, webfetch  # noqa: F401
