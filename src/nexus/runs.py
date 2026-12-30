"""Backend-owned chat runs with replayable event logs.

A run used to belong to the HTTP request that started it.  When Android froze
the WebView socket, the request was torn down and the run was cancelled with
it.  Runs now live here instead: they own their task, a monotonically
sequenced event log, and a set of subscribers.  Losing a client only removes a
subscriber; only an explicit stop sets the cancel event.
"""
# Copyright (C) 2026 Ellie Wells <elilovescomputers@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .db import Database

logger = logging.getLogger(__name__)

# Keep the replay buffer bounded.  A very long answer can produce tens of
# thousands of tiny delta events; the aggregate snapshot is enough to rebuild
# the UI when a client's cursor falls outside the retained window.
MAX_EVENTS = 20_000
# Persist partial output often enough that a crash loses at most a couple of
# seconds of text, but not so often that Fernet encryption dominates streaming.
PROGRESS_INTERVAL = 2.0
# Finished runs stay available briefly so a POST stream that was slow to start
# can still replay the turn (and a client can reconnect just after the end).
TERMINAL_TTL = 600.0
# Cooperative cancellation (the run's cancel event) only works where code
# checks it. If a run has not finished this long after Stop was pressed,
# its task is cancelled outright so a wedged tool call cannot brick the
# chat in "running" forever.
CANCEL_ESCALATION_SECONDS = 5.0

TERMINAL_STATUSES = {"done", "cancelled", "error", "interrupted", "awaiting_user"}


class RunConflict(RuntimeError):
    """Raised when a chat already has an active run."""


@dataclass
class Run:
    """One assistant turn, independent of any HTTP request."""

    chat_id: str
    message_id: str
    node_id: str = ""
    db: Database | None = None
    initial_content: str = ""
    initial_reasoning: str = ""
    initial_tool_events: list[dict] | None = None
    initial_reasoning_steps: list[dict] | None = None
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    # True once the hard-cancel backstop (RunRegistry._begin_cancel) has
    # been armed for this run; guards against duplicate escalation tasks
    # when the user mashes the Stop button.
    cancel_escalation_started: bool = False
    seq: int = 0
    status: str = "running"
    task: asyncio.Task[None] | None = None
    events: deque[dict] = field(default_factory=lambda: deque(maxlen=MAX_EVENTS))
    subscribers: set[asyncio.Queue[dict | None]] = field(default_factory=set)
    meta: dict | None = None
    first_event: dict | None = None
    content_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    # Per-step reasoning records for provider-native replay (see
    # providers.lower_reasoning_fields). Owned/mutated by agent.run_turn;
    # persisted verbatim by progress saves so an interrupted turn keeps the
    # exact tool-call reasoning it had already produced.
    reasoning_steps: list[dict] = field(default_factory=list)
    tool_events: list[dict] = field(default_factory=list)
    # The pending clarifying-question set once an ask_questions call pauses
    # this run, so snapshots and late terminal events can restore the card.
    pending_questions: dict | None = None
    duration_ms: int = 0
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    last_persisted_at: float = 0.0
    dirty: bool = False
    done_emitted: bool = False
    terminal_event: dict | None = None

    def __post_init__(self) -> None:
        if self.initial_content:
            self.content_parts.append(self.initial_content)
        if self.initial_reasoning:
            self.reasoning_parts.append(self.initial_reasoning)
        if self.initial_tool_events:
            self.tool_events = [dict(event) for event in self.initial_tool_events]
        if self.initial_reasoning_steps:
            self.reasoning_steps = [dict(step) for step in self.initial_reasoning_steps]

    @property
    def content(self) -> str:
        return "".join(self.content_parts)

    @property
    def reasoning(self) -> str:
        return "".join(self.reasoning_parts)

    @property
    def running(self) -> bool:
        return self.status == "running" and (
            self.task is None or not self.task.done()
        )

    @property
    def earliest_seq(self) -> int:
        return self.events[0]["seq"] if self.events else 0

    def has_output(self) -> bool:
        return bool(self.content or self.reasoning or self.tool_events)

    def _duration(self) -> int:
        if self.duration_ms:
            return self.duration_ms
        return int((time.monotonic() - self.started_at) * 1000)

    def snapshot(self) -> dict:
        """Return the current UI state at the run's latest sequence number."""
        meta = self.meta or {}
        status = self.status
        if status == "running":
            status = "streaming"
        elif status in {"done", "cancelled"}:
            status = "complete"
        return {
            "type": "snapshot",
            "seq": self.seq,
            "message_id": self.message_id,
            "content": self.content,
            "reasoning": self.reasoning,
            "questions": self.pending_questions,
            "awaiting_user": bool(
                self.pending_questions and self.pending_questions.get("status") == "pending"
            ),
            "tool_events": [dict(event) for event in self.tool_events],
            "duration_ms": self._duration(),
            "status": status,
            "version_id": meta.get("version_id", ""),
            "node_id": meta.get("node_id", self.node_id),
            "parent_version_id": meta.get("parent_version_id", ""),
            "version": meta.get("version", 1),
            "version_source": meta.get("version_source", "original"),
            "reply_to_version_id": meta.get("reply_to_version_id", ""),
            "siblings": meta.get("siblings", meta.get("versions", [])),
            "versions": meta.get("versions", []),
            "model": meta.get("model_id", ""),
            "model_label": meta.get("model", ""),
            "provider": meta.get("provider", ""),
        }

    def terminal_done(self) -> dict:
        """A terminal event for clients that joined after the real one."""
        if self.terminal_event is not None:
            return dict(self.terminal_event)
        return {
            "type": "done",
            "seq": self.seq,
            "message_id": self.message_id,
            "content": self.content,
            "reasoning": self.reasoning,
            "tool_events": [dict(event) for event in self.tool_events],
            "duration_ms": self._duration(),
            "cancelled": self.status in {"cancelled", "interrupted"},
            "truncated": False,
            "finish_reason": "",
            "continuations": 0,
            "status": self.status,
            "awaiting_user": bool(
                self.pending_questions and self.pending_questions.get("status") == "pending"
            ),
            "questions": self.pending_questions,
        }

    def _apply(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "meta":
            self.meta = dict(event)
        elif kind == "delta":
            self.content_parts.append(str(event.get("text") or ""))
            self.dirty = True
        elif kind == "reasoning":
            self.reasoning_parts.append(str(event.get("text") or ""))
            self.dirty = True
        elif kind == "tool_call":
            self.tool_events.append(
                {
                    "id": str(event.get("id") or ""),
                    "name": str(event.get("name") or "tool"),
                    "args": event.get("args") if isinstance(event.get("args"), dict) else {},
                    "status": "running",
                }
            )
            self.dirty = True
        elif kind == "tool_result":
            call_id = str(event.get("id") or "")
            for tool_event in self.tool_events:
                if tool_event.get("id") == call_id:
                    tool_event.update(
                        {
                            "status": "done",
                            "ok": bool(event.get("ok")),
                            "summary": str(event.get("summary") or ""),
                            "duration": event.get("duration"),
                            "data": event.get("data"),
                        }
                    )
                    break
            self.dirty = True
        elif kind == "question":
            self.pending_questions = {
                "id": str(event.get("set_id") or ""),
                "status": str(event.get("status") or "pending"),
                "questions": event.get("questions") or [],
            }
            self.dirty = True
        elif kind == "done":
            if isinstance(event.get("questions"), dict):
                self.pending_questions = dict(event["questions"])
            self.done_emitted = True
            self.terminal_event = dict(event)
            self.content_parts = [str(event.get("content") or "")]
            self.reasoning_parts = [str(event.get("reasoning") or "")]
            final_tools = event.get("tool_events")
            if isinstance(final_tools, list):
                self.tool_events = [dict(item) for item in final_tools if isinstance(item, dict)]
            self.duration_ms = int(event.get("duration_ms") or self._duration())
            self.status = str(event.get("status") or self.status)

    async def emit(self, event: dict) -> dict:
        """Sequence, log, fan out, and aggregate one event."""
        if event.get("type") == "done" and self.done_emitted:
            return self.terminal_event or event
        self.seq += 1
        payload = {**event, "seq": self.seq}
        self.events.append(payload)
        self._apply(payload)
        for queue in list(self.subscribers):
            queue.put_nowait(payload)
        if payload.get("type") not in {"done", "user_message", "meta"}:
            await self._maybe_persist(force=payload.get("type") in {"tool_call", "tool_result"})
        if self.first_event is None and payload.get("type") in {"user_message", "edit_message"}:
            self.first_event = payload
        return payload

    async def _maybe_persist(self, force: bool = False) -> None:
        if self.db is None or not self.dirty:
            return
        now = time.monotonic()
        if not force and now - self.last_persisted_at < PROGRESS_INTERVAL:
            return
        self.last_persisted_at = now
        self.dirty = False
        try:
            await self.db.save_message_progress(
                self.message_id,
                self.content,
                self.reasoning,
                self.tool_events,
                duration_ms=self._duration(),
                version_id=self.node_id or None,
                reasoning_steps=self.reasoning_steps,
            )
        except Exception as exc:  # a progress write must never kill the run
            self.dirty = True
            logger.warning("Failed to persist progress for %s: %s", self.message_id, exc)

    def subscribe(self, after: int = 0) -> tuple[list[dict], asyncio.Queue[dict | None]]:
        """Return replay events and a live queue.

        A snapshot replaces replay when the client has no usable cursor (a
        fresh page load) or its cursor fell out of the retained log window.
        """
        queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.subscribers.add(queue)
        after = max(0, int(after or 0))
        use_snapshot = (
            self.has_output()
            and (after <= 0 or after < self.earliest_seq or after > self.seq)
        )
        if use_snapshot:
            replay = [self.snapshot()]
        else:
            replay = [event for event in self.events if event["seq"] > after]
        if self.status in TERMINAL_STATUSES:
            if not any(event.get("type") == "done" for event in replay):
                replay.append(self.terminal_done())
            queue.put_nowait(None)
        return replay, queue

    def unsubscribe(self, queue: asyncio.Queue[dict | None]) -> None:
        self.subscribers.discard(queue)

    async def finish(self, status: str) -> None:
        """Mark the run terminal and release subscribers."""
        if self.finished_at is not None:
            return
        # ``run_turn`` normally emits its own ``done`` with the real message
        # status (``complete``, ``error``, ``interrupted``).  Do not overwrite
        # that with the registry's generic terminal status.
        if self.done_emitted and self.terminal_event is not None:
            status = str(self.terminal_event.get("status") or status)
        self.status = status
        self.finished_at = time.monotonic()
        if not self.done_emitted:
            await self.emit(
                {
                    "type": "done",
                    "message_id": self.message_id,
                    "content": self.content,
                    "reasoning": self.reasoning,
                    "tool_events": [dict(event) for event in self.tool_events],
                    "duration_ms": self._duration(),
                    "cancelled": status in {"cancelled", "interrupted"},
                    "truncated": False,
                    "finish_reason": "",
                    "continuations": 0,
                    "status": status,
                }
            )
        for queue in list(self.subscribers):
            queue.put_nowait(None)
        self.subscribers.clear()


class RunRegistry:
    """Owns active runs and the per-chat conflict index."""

    def __init__(self) -> None:
        self._runs: dict[str, Run] = {}
        self._active_by_chat: dict[str, str] = {}

    def _prune(self) -> None:
        cutoff = time.monotonic() - TERMINAL_TTL
        for message_id, run in list(self._runs.items()):
            if run.finished_at is not None and run.finished_at < cutoff:
                self._runs.pop(message_id, None)
                if self._active_by_chat.get(run.chat_id) == message_id:
                    self._active_by_chat.pop(run.chat_id, None)

    def active_for_chat(self, chat_id: str) -> Run | None:
        message_id = self._active_by_chat.get(chat_id)
        if not message_id:
            return None
        run = self._runs.get(message_id)
        if run is None or not run.running:
            self._active_by_chat.pop(chat_id, None)
            return None
        return run

    def get(self, message_id: str) -> Run | None:
        self._prune()
        return self._runs.get(message_id)

    async def create(
        self,
        db: Database,
        chat_id: str,
        message_id: str,
        *,
        first_event: dict | None = None,
        initial_content: str = "",
        initial_reasoning: str = "",
        initial_tool_events: list[dict] | None = None,
        initial_reasoning_steps: list[dict] | None = None,
        node_id: str = "",
    ) -> Run:
        self._prune()
        if self.active_for_chat(chat_id) is not None:
            raise RunConflict("This conversation is already generating a response.")
        run = Run(
            chat_id=chat_id,
            message_id=message_id,
            node_id=node_id,
            db=db,
            initial_content=initial_content,
            initial_reasoning=initial_reasoning,
            initial_tool_events=initial_tool_events,
            initial_reasoning_steps=initial_reasoning_steps,
        )
        self._runs[message_id] = run
        self._active_by_chat[chat_id] = message_id
        if first_event is not None:
            await run.emit(first_event)
        return run

    def start(self, run: Run, runner: Callable[[], Awaitable[None]]) -> None:
        run.task = asyncio.create_task(self._execute(run, runner))

    async def _execute(self, run: Run, runner: Callable[[], Awaitable[None]]) -> None:
        final = "done"
        try:
            await runner()
        except asyncio.CancelledError:
            final = "interrupted"
            raise
        except Exception as exc:
            final = "error"
            logger.exception("Run %s failed: %s", run.message_id, exc)
            try:
                await run.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            except Exception:
                pass
        finally:
            try:
                await run.finish(final)
            finally:
                if self._active_by_chat.get(run.chat_id) == run.message_id:
                    self._active_by_chat.pop(run.chat_id, None)

    def _begin_cancel(self, run: Run) -> None:
        """Set the cooperative cancel event and arm the hard backstop.

        The event ends the turn promptly where code checks it (the
        provider stream, the sandbox). A tool wedged in an await that
        never checks it would otherwise leave the run — and the chat UI
        showing "running command" — stuck forever, so if the run task
        is still alive after the grace period it is cancelled. The run
        then ends as interrupted through the normal CancelledError path
        (the agent persists the reply, subscribers receive `done`).
        """
        run.cancel.set()
        if run.cancel_escalation_started:
            return
        run.cancel_escalation_started = True
        task = run.task
        if task is None or task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _escalate() -> None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=CANCEL_ESCALATION_SECONDS
                )
            except TimeoutError:
                if not task.done():
                    logger.warning(
                        "Run %s ignored the stop request for %.0fs; cancelling its task",
                        run.message_id,
                        CANCEL_ESCALATION_SECONDS,
                    )
                    task.cancel()
            except (asyncio.CancelledError, Exception):
                # The run finished (or failed) on its own; shield
                # re-raises its outcome here. Nothing left to escalate.
                return

        asyncio.create_task(_escalate())

    def cancel_chat(self, chat_id: str) -> bool:
        run = self.active_for_chat(chat_id)
        if run is None:
            return False
        self._begin_cancel(run)
        return True

    async def cancel_chat_and_wait(self, chat_id: str, timeout: float = 5.0) -> bool:
        run = self.active_for_chat(chat_id)
        if run is None:
            return False
        self._begin_cancel(run)
        if run.task is not None and not run.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(run.task), timeout=timeout)
            except (TimeoutError, asyncio.CancelledError, Exception):
                pass
            if not run.task.done():
                # Still wedged after the cooperative grace period:
                # cancel the task outright rather than abandoning the
                # run (the escalation backstop does the same thing for
                # the fire-and-forget stop endpoint).
                run.task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(run.task), timeout=timeout)
                except (TimeoutError, asyncio.CancelledError, Exception):
                    pass
        return True

    async def shutdown(self) -> None:
        tasks: list[asyncio.Task[None]] = []
        for run in list(self._runs.values()):
            if run.status != "running":
                continue
            run.cancel.set()
            if run.task is not None and not run.task.done():
                run.task.cancel()
                tasks.append(run.task)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
