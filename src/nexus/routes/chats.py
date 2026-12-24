"""Chat, message, and task endpoints."""
# Copyright (C) 2026 Ellie Wells <elilovescomputers@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..agent import run_turn
from ..config import CONFIG
from ..db import Database
from ..providers import ProviderError, resolve_provider, resolve_selection
from ..runs import Run, RunConflict, RunRegistry
from ..tools.clarify import format_answers_text, validate_answers
from ..tools.files import unique_filename

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chats"])


def db_of(request: Request) -> Database:
    return request.app.state.db


def runs_of(request: Request) -> RunRegistry:
    registry = getattr(request.app.state, "runs", None)
    if registry is None:
        registry = RunRegistry()
        request.app.state.runs = registry
    return registry


def _active_run_payload(registry: RunRegistry, chat_id: str) -> dict | None:
    run = registry.active_for_chat(chat_id)
    if run is None:
        return None
    return {"message_id": run.message_id, "seq": run.seq, "status": run.status}


def _public_message(message: dict) -> dict:
    """Return a message without the internal output kept for context replay.

    ``tool_events[*].output`` exists so later turns can rebuild what a tool
    returned. The UI only needs the summary/data already shown in the timeline,
    so trim it from API responses to keep chat loads small.
    ``reasoning_steps`` (verbatim provider reasoning details, incl. opaque
    encrypted blobs) is likewise server-only replay state, never UI data.
    """
    public = dict(message)
    public.pop("reasoning_steps", None)
    events = public.get("tool_events")
    if events:
        public["tool_events"] = [
            {key: value for key, value in event.items() if key != "output"}
            for event in events
            if isinstance(event, dict)
        ]
    versions = public.get("versions")
    if versions:
        public["versions"] = [_public_message(version) for version in versions]
    return public


class ChatCreate(BaseModel):
    title: str | None = None
    model: str | None = None
    provider: str | None = None


class ChatPatch(BaseModel):
    title: str | None = None
    goal: str | None = None
    model: str | None = None
    provider: str | None = None


class SendMessage(BaseModel):
    content: str = ""
    attachment_ids: list[str] = Field(default_factory=list)
    model: str | None = None
    provider: str | None = None


class RegenerateBody(BaseModel):
    model: str | None = None
    provider: str | None = None


class EditResendBody(BaseModel):
    content: str = ""
    attachment_ids: list[str] = Field(default_factory=list)
    model: str | None = None
    provider: str | None = None


class SwitchBranchBody(BaseModel):
    node_id: str
    limit: int | None = Field(default=None, ge=1, le=100)


class QuestionAnswerBody(BaseModel):
    question_id: str
    selected_option_ids: list[str] = Field(default_factory=list)
    free_text: str = ""


class AnswerQuestionsBody(BaseModel):
    answers: list[QuestionAnswerBody] = Field(default_factory=list)
    model: str | None = None
    provider: str | None = None


class TaskPatch(BaseModel):
    status: str | None = None
    title: str | None = None
    detail: str | None = None


@router.get("/chats")
async def list_chats(request: Request) -> list[dict]:
    return await db_of(request).list_chats()


@router.post("/chats")
async def create_chat(request: Request, body: ChatCreate | None = None) -> dict:
    db = db_of(request)
    title = ((body.title if body else None) or "New chat").strip()[:120]
    # Store a consistent pair from the start. A hardcoded fallback model here
    # used to be paired with whatever provider resolved later, so a new chat
    # could hold a NIM model id while being routed to OpenRouter.
    provider, model = await resolve_selection(
        db,
        body.provider if body else None,
        body.model if body else None,
    )
    return await db.create_chat(title, model=model, provider=provider)


@router.get("/chats/{chat_id}")
async def get_chat(
    request: Request,
    chat_id: str,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    before: Annotated[str | None, Query(pattern=r"^[0-9]{1,18}:[^:]+$", max_length=128)] = None,
) -> dict:
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    # Warn the frontend if the chat's stored model is no longer enabled, so it
    # can show a stale-selection notice and fall back to the default.
    model_available = True
    if chat.get("model") and chat.get("provider") and chat["provider"] != "auto":
        entry = await db.get_model_catalog_entry_by_model(chat["provider"], chat["model"])
        model_available = entry is not None and bool(entry["enabled"])
    result: dict = {
        "chat": chat,
        "tasks": await db.list_tasks(chat_id),
        "model_available": model_available,
        "active_run": _active_run_payload(runs_of(request), chat_id),
        "pending_questions": await db.get_pending_questions(chat_id),
    }
    if limit is None and before is None:
        messages = await db.get_path_messages(chat_id)
    else:
        # Cursor tokens are "<depth>:<node_id>" over the active branch path.
        cursor = before.split(":", 1)[1] if before is not None else None
        messages, _has_older, token = await db.list_path_page(chat_id, limit or 24, cursor)
        result["next_before"] = token
    result["messages"] = [_public_message(message) for message in messages]
    return result


@router.patch("/chats/{chat_id}")
async def patch_chat(request: Request, chat_id: str, body: ChatPatch) -> dict:
    db = db_of(request)
    if await db.get_chat(chat_id) is None:
        raise HTTPException(404, "Chat not found")
    await db.update_chat(chat_id, **body.model_dump(exclude_none=True))
    return await db.get_chat(chat_id)  # type: ignore[return-value]


@router.delete("/chats/{chat_id}")
async def delete_chat(request: Request, chat_id: str) -> dict:
    db = db_of(request)
    if await db.get_chat(chat_id) is None:
        raise HTTPException(404, "Chat not found")
    await runs_of(request).cancel_chat_and_wait(chat_id)
    await db.delete_chat(chat_id)
    for directory in (
        CONFIG.chat_workspace_dir(chat_id),
        CONFIG.chat_outputs_dir(chat_id),
        CONFIG.chat_uploads_dir(chat_id),
    ):
        if directory.exists():
            try:
                shutil.rmtree(directory)
            except OSError as exc:
                logger.warning("Failed to remove chat directory %s: %s", directory, exc)
    return {"ok": True}


@router.get("/chats/{chat_id}/tasks")
async def list_tasks(request: Request, chat_id: str) -> dict:
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return {"tasks": await db.list_tasks(chat_id), "goal": chat.get("goal", "")}


@router.patch("/tasks/{task_id}")
async def patch_task(request: Request, task_id: str, body: TaskPatch) -> dict:
    db = db_of(request)
    task = await db.get_task(task_id)
    if task is None:
        raise HTTPException(404, "Task not found")
    updated = await db.update_task(task_id, **body.model_dump(exclude_none=True))
    return {"task": updated, "tasks": await db.list_tasks(task["chat_id"])}


def _format_sse(event: dict) -> str:
    seq = event.get("seq")
    prefix = f"id: {seq}\n" if isinstance(seq, int) else ""
    return f"{prefix}data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _sse_response(
    request: Request,
    run: Run,
    *,
    after: int = 0,
    prefix: list[dict] | None = None,
) -> StreamingResponse:
    """Stream a run's events without owning the run.

    The 15 second comment is only a liveness check: a client that goes away
    (Android freezing the WebView, a closed tab) simply unsubscribes.  Only an
    explicit stop request sets the run's cancel event.
    """

    async def generator():
        replay, queue = run.subscribe(after)
        try:
            for event in [*(prefix or []), *replay]:
                yield _format_sse(event)
                if event.get("type") == "done":
                    return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": ping\n\n"
                    continue
                if event is None:
                    break
                yield _format_sse(event)
                if event.get("type") == "done":
                    break
        finally:
            run.unsubscribe(queue)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _begin_run(
    request: Request,
    chat_id: str,
    message_id: str,
    *,
    model_id: str | None = None,
    continuation: bool = False,
    first_event: dict | None = None,
    initial_content: str = "",
    node_id: str = "",
) -> Run:
    db = db_of(request)
    registry = runs_of(request)
    try:
        run = await registry.create(
            db,
            chat_id,
            message_id,
            first_event=first_event,
            initial_content=initial_content,
            node_id=node_id,
        )
    except RunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    registry.start(
        run,
        lambda: run_turn(
            db,
            chat_id,
            message_id,
            run.emit,
            run,
            model_id=model_id,
            continuation=continuation,
        ),
    )
    return run


async def _prepare_attachments(
    db: Database, ids: list[str], chat_id: str | None = None
) -> list[dict]:
    attachments = []
    seen: set[str] = set()
    for upload_id in ids[:10]:
        if upload_id in seen:
            continue
        seen.add(upload_id)
        upload = await db.get_upload(upload_id)
        if upload is None:
            continue
        filename = upload["filename"]
        upload_chat_id = upload.get("chat_id")

        # If the upload has no chat_id yet, it lives in the temp directory.
        # Move it to this chat's per-chat uploads dir and update the record.
        # Names are made unique against the destination: clipboard images all
        # arrive as "image.png", and moving with the raw name would overwrite
        # an earlier attachment in the same chat.
        if upload_chat_id is None and chat_id is not None:
            src = CONFIG.tempuploads_dir / filename
            if not src.is_file():
                logger.warning("Temp upload is missing for %s (%s)", upload_id, filename)
                continue
            dst_dir = CONFIG.chat_uploads_dir(chat_id)
            dst_dir.mkdir(parents=True, exist_ok=True)
            filename = unique_filename(dst_dir, filename)
            src.replace(dst_dir / filename)
            await db.attach_upload(upload_id, chat_id, filename)
            upload_chat_id = chat_id

        if upload_chat_id:
            url = f"/api/files/chats/{quote(str(upload_chat_id))}/uploads/{quote(filename)}"
        else:
            url = f"/api/files/uploads/{quote(filename)}"
        attachments.append(
            {
                "id": upload["id"],
                "name": filename,
                "mime": upload["mime"],
                "size": upload["size"],
                "url": url,
            }
        )
    return attachments


@router.post("/chats/{chat_id}/messages")
async def send_message(request: Request, chat_id: str, body: SendMessage):
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    attachments = await _prepare_attachments(db, body.attachment_ids, chat_id)
    if not body.content.strip() and not attachments:
        raise HTTPException(400, "Message is empty.")

    # Remember the model choice on the chat so it persists across turns. The
    # provider and model are resolved together so a stale or partial selection
    # can't pair a model with a provider that doesn't serve it.
    model_hint = (body.model or "").strip() or chat.get("model")
    provider_hint = body.provider or chat.get("provider")
    selected_provider, selected_model = await resolve_selection(
        db,
        provider_hint,
        model_hint,
        prefer_model=bool((body.model or "").strip()) and not body.provider,
    )
    if selected_model != chat.get("model") or selected_provider != chat.get("provider"):
        await db.update_chat(chat_id, model=selected_model, provider=selected_provider)

    try:
        resolved = await resolve_provider(db, selected_provider, selected_model)
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc

    # A plain composer message sent while questions are pending (the UI
    # normally disables the composer instead) supersedes them: the model
    # treats the message as the user moving on without answering.
    await db.discard_pending_questions(chat_id, status="superseded")

    previous_leaf_id = chat.get("active_leaf_version_id") or ""
    user_message = await db.add_message(
        chat_id, "user", body.content.strip(), attachments=attachments
    )
    nexus = await db.add_message(
        chat_id,
        "assistant",
        "",
        reply_to_version_id=user_message.get("active_version_id", ""),
        status="streaming",
        model=resolved.model_id,
        provider=resolved.provider.id,
        model_label=resolved.name,
    )
    user_entry = await db.get_node_message(user_message.get("active_version_id", ""))
    first_event = {
        "type": "user_message",
        "message": _public_message(user_entry) if user_entry else user_message,
        "chat": chat,
        "provider": resolved.provider.id,
        "provider_label": resolved.provider.label,
        "account": resolved.account_label,
        "account_id": resolved.account_id,
        "model": resolved.name,
        "model_id": resolved.model_id,
    }
    try:
        run = await _begin_run(
            request,
            chat_id,
            nexus["id"],
            model_id=selected_model,
            first_event=first_event,
            node_id=nexus.get("active_version_id", ""),
        )
    except HTTPException:
        # The optimistic rows would otherwise linger as an empty streaming
        # reply if another request won the race for this chat. The branch
        # pointer moved with them, so put it back where it was.
        await db.delete_message(nexus["id"])
        await db.delete_message(user_message["id"])
        await db.set_active_leaf(chat_id, previous_leaf_id)
        raise
    # ``first_event`` is already sent as the prefix; replay from just after it
    # rather than from the run's current seq, which could skip early meta or
    # delta events emitted between starting the task and opening the stream.
    after = int((run.first_event or {}).get("seq") or 0)
    return _sse_response(
        request,
        run,
        after=after,
        prefix=[run.first_event] if run.first_event is not None else [first_event],
    )


async def _resolve_generation(
    db: Database, chat: dict, model: str | None, provider: str | None
) -> tuple[str, str, object]:
    """Resolve the model for a regenerate/edit-resend run.

    The composer selection sent by the client always wins; the chat's stored
    model is only a fallback for a client that sent none, and it is never
    overwritten here (the stored model purely re-seeds the composer when a
    chat is reopened, and sends are what update it). The pair is resolved
    together so a stale or partial selection can't pair a model with a
    provider that doesn't serve it.
    """
    override_model = (model or "").strip() or None
    override_provider = (provider or "").strip() or None
    selected_provider, selected_model = await resolve_selection(
        db,
        override_provider or chat.get("provider"),
        override_model or chat.get("model"),
        prefer_model=bool(override_model) and not override_provider,
    )
    try:
        resolved = await resolve_provider(db, selected_provider, selected_model)
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    return selected_provider, selected_model, resolved


@router.post("/chats/{chat_id}/regenerate")
async def regenerate(request: Request, chat_id: str, body: RegenerateBody | None = None):
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    leaf = await db.get_leaf_node(chat_id)
    if leaf is None:
        raise HTTPException(400, "Nothing to regenerate.")

    _provider, selected_model, resolved = await _resolve_generation(
        db, chat, body.model if body else None, body.provider if body else None
    )

    # Regenerating the reply that asked questions discards them: the new
    # sibling reply replaces the turn those questions belonged to.
    await db.discard_pending_questions(chat_id, status="discarded")

    # Regeneration is leaf-only by design: it appends a sibling reply at the
    # tip of the active branch. Retrying an older reply would rewind the
    # visible path, which the edit flow already covers via the prompt.
    node = await db.create_regenerate_node(
        chat_id,
        model=resolved.model_id,  # type: ignore[attr-defined]
        provider=resolved.provider.id,  # type: ignore[attr-defined]
        model_label=resolved.name,  # type: ignore[attr-defined]
    )
    if node is None:
        raise HTTPException(400, "Nothing to regenerate.")
    try:
        run = await _begin_run(
            request,
            chat_id,
            node.get("message_id") or "",
            model_id=selected_model,
            node_id=node.get("id") or "",
        )
    except HTTPException:
        # Another request won the race for this chat. Keep the new branch
        # node (marked error) rather than deleting history or silently
        # rewinding the user's branch pointer.
        await db.set_node_status(node.get("id") or "", "error")
        raise
    return _sse_response(request, run)


@router.post("/chats/{chat_id}/nodes/{node_id}/edit-resend")
async def edit_resend(
    request: Request, chat_id: str, node_id: str, body: EditResendBody
):
    """Edit a user message on the active path and regenerate from there.

    Creates a sibling user node plus a fresh assistant sibling, moves the
    branch leaf to the new reply, and streams the reply. The original node
    and everything after it stay intact on their branch. Tool side effects
    from the rewound span are not rolled back (they are real-world actions);
    the client warns about them before submitting.
    """
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    node = await db.get_node_message(node_id)
    if node is None or node.get("chat_id") != chat_id:
        raise HTTPException(404, "Message not found")
    if node.get("role") != "user":
        raise HTTPException(400, "Only user messages can be edited.")
    if not await db.node_on_path(chat_id, node_id):
        raise HTTPException(409, "That message is not on the current branch.")

    attachments = await _prepare_attachments(db, body.attachment_ids, chat_id)
    content = body.content.strip()
    if not content and not attachments:
        raise HTTPException(400, "Message is empty.")
    existing_ids = {str(a.get("id")) for a in (node.get("attachments") or [])}
    new_ids = {str(a.get("id")) for a in attachments}
    if content == (node.get("content") or "").strip() and new_ids == existing_ids:
        raise HTTPException(400, "Message is unchanged.")

    _provider, selected_model, resolved = await _resolve_generation(
        db, chat, body.model, body.provider
    )
    # Rewinding past the reply that asked questions discards them; the old
    # branch keeps them (marked discarded) if the user switches back.
    await db.discard_pending_questions(chat_id, status="discarded")
    user_node, assistant_node = await db.create_edit_resend(
        chat_id,
        node_id,
        content,
        attachments,
        model=resolved.model_id,  # type: ignore[attr-defined]
        provider=resolved.provider.id,  # type: ignore[attr-defined]
        model_label=resolved.name,  # type: ignore[attr-defined]
    )
    user_entry = await db.get_node_message(user_node.get("id") or "")
    first_event = {
        "type": "edit_message",
        "message": _public_message(user_entry) if user_entry else None,
        "assistant_message_id": assistant_node.get("message_id") or "",
        "node_id": assistant_node.get("id") or "",
        "chat_id": chat_id,
    }
    try:
        run = await _begin_run(
            request,
            chat_id,
            assistant_node.get("message_id") or "",
            model_id=selected_model,
            first_event=first_event,
            node_id=assistant_node.get("id") or "",
        )
    except HTTPException:
        await db.set_node_status(assistant_node.get("id") or "", "error")
        raise
    after = int((run.first_event or {}).get("seq") or 0)
    return _sse_response(
        request,
        run,
        after=after,
        prefix=[run.first_event] if run.first_event is not None else [first_event],
    )


@router.post("/chats/{chat_id}/questions/{set_id}/answer")
async def answer_questions(
    request: Request, chat_id: str, set_id: str, body: AnswerQuestionsBody
):
    """Answer a pending clarifying-question set and start the next turn.

    The answers become a normal user message (readable Q/A text) carrying
    structured ``answers`` metadata, and a fresh assistant reply streams
    back over SSE exactly like a composer send.
    """
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    pending = await db.get_pending_questions(chat_id)
    if pending is None or pending["id"] != set_id:
        raise HTTPException(409, "These questions are no longer pending.")
    normalized, error = validate_answers(
        pending["questions"], [answer.model_dump() for answer in body.answers]
    )
    if error or normalized is None:
        raise HTTPException(400, error or "Invalid answers.")

    # The composer selection wins, like a normal send, and is persisted
    # back to the chat.
    model_hint = (body.model or "").strip() or chat.get("model")
    provider_hint = body.provider or chat.get("provider")
    selected_provider, selected_model = await resolve_selection(
        db,
        provider_hint,
        model_hint,
        prefer_model=bool((body.model or "").strip()) and not body.provider,
    )
    if selected_model != chat.get("model") or selected_provider != chat.get("provider"):
        await db.update_chat(chat_id, model=selected_model, provider=selected_provider)
    try:
        resolved = await resolve_provider(db, selected_provider, selected_model)
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc

    content = format_answers_text(pending["questions"], normalized)
    previous_leaf_id = chat.get("active_leaf_version_id") or ""
    # Mark answered before creating the turn so a concurrent send cannot
    # also answer (or supersede) the same set; reverted on the race below.
    await db.set_questions_status(pending["node_id"], "answered", answers=normalized)
    user_message = await db.add_message(
        chat_id, "user", content, answers=normalized
    )
    nexus = await db.add_message(
        chat_id,
        "assistant",
        "",
        reply_to_version_id=user_message.get("active_version_id", ""),
        status="streaming",
        model=resolved.model_id,
        provider=resolved.provider.id,
        model_label=resolved.name,
    )
    user_entry = await db.get_node_message(user_message.get("active_version_id", ""))
    first_event = {
        "type": "user_message",
        "message": _public_message(user_entry) if user_entry else user_message,
        "chat": chat,
        "provider": resolved.provider.id,
        "provider_label": resolved.provider.label,
        "account": resolved.account_label,
        "account_id": resolved.account_id,
        "model": resolved.name,
        "model_id": resolved.model_id,
    }
    try:
        run = await _begin_run(
            request,
            chat_id,
            nexus["id"],
            model_id=selected_model,
            first_event=first_event,
            node_id=nexus.get("active_version_id", ""),
        )
    except HTTPException:
        await db.delete_message(nexus["id"])
        await db.delete_message(user_message["id"])
        await db.set_active_leaf(chat_id, previous_leaf_id)
        await db.set_questions_status(pending["node_id"], "pending")
        raise
    after = int((run.first_event or {}).get("seq") or 0)
    return _sse_response(
        request,
        run,
        after=after,
        prefix=[run.first_event] if run.first_event is not None else [first_event],
    )


@router.post("/chats/{chat_id}/questions/{set_id}/discard")
async def discard_questions(request: Request, chat_id: str, set_id: str):
    """Dismiss a pending question set without starting a turn."""
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    pending = await db.get_pending_questions(chat_id)
    if pending is None or pending["id"] != set_id:
        raise HTTPException(409, "These questions are no longer pending.")
    updated = await db.set_questions_status(pending["node_id"], "discarded")
    return {"ok": True, "questions": updated, "pending_questions": None}


@router.post("/chats/{chat_id}/switch-branch")
async def switch_branch(request: Request, chat_id: str, body: SwitchBranchBody):
    """Jump the visible branch to a sibling subtree and return the new path page."""
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    try:
        new_leaf = await db.switch_branch(chat_id, body.node_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if new_leaf is None:
        raise HTTPException(404, "Version not found")
    messages, _has_older, token = await db.list_path_page(chat_id, body.limit or 24)
    return {
        "messages": [_public_message(message) for message in messages],
        "next_before": token,
        "leaf_node_id": new_leaf,
        # Branch memory: questions pending on the branch switched to (or
        # away from) follow the visible path, like everything else.
        "pending_questions": await db.get_pending_questions(chat_id),
    }


@router.post("/chats/{chat_id}/messages/{message_id}/continue")
@router.post("/chats/{chat_id}/continue")
async def continue_message(
    request: Request,
    chat_id: str,
    message_id: str,
    body: dict,
):
    db = db_of(request)
    message = await db.get_message(message_id)
    if message is None or message["chat_id"] != chat_id:
        raise HTTPException(404, "Message not found")
    if message["role"] != "assistant":
        raise HTTPException(400, "Can only continue assistant messages")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    # Continue appends to the existing reply; seed the run with what is already
    # there so snapshots and progress saves never drop the first half.
    prefix = (message.get("content") or "").strip()
    if prefix in {"_Stopped._", "_Interrupted._"}:
        prefix = ""
    previous_status = message.get("status") or "complete"
    await db.set_message_status(message_id, "streaming")
    try:
        run = await _begin_run(
            request,
            chat_id,
            message["id"],
            model_id=body.get("model_id"),
            continuation=True,
            initial_content=prefix,
            node_id=message.get("active_version_id", ""),
        )
    except HTTPException:
        await db.set_message_status(message_id, previous_status)
        raise
    return _sse_response(request, run)


@router.get("/chats/{chat_id}/runs/{message_id}/stream")
async def resume_run(
    request: Request,
    chat_id: str,
    message_id: str,
    after: Annotated[int, Query(ge=0)] = 0,
):
    """Reattach to a backend-owned run, replaying events after ``after``."""
    run = runs_of(request).get(message_id)
    if run is None or run.chat_id != chat_id:
        raise HTTPException(404, "Run not found")
    return _sse_response(request, run, after=after)


@router.get("/chats/{chat_id}/messages/{message_id}/versions")
async def list_message_versions(chat_id: str, message_id: str, request: Request) -> dict:
    db = db_of(request)
    message = await db.get_message(message_id)
    if message is None or message["chat_id"] != chat_id:
        raise HTTPException(404, "Message not found")
    return {
        "message_id": message_id,
        "active_version_id": message.get("active_version_id", ""),
        "versions": [_public_message(version) for version in message.get("versions", [])],
    }


@router.post("/messages/{message_id}/versions/{version_id}/activate")
async def activate_message_version(message_id: str, version_id: str, request: Request) -> dict:
    """Compatibility shim: tree branch switching by version id.

    The frontend uses ``POST /chats/{id}/switch-branch``; this route is kept
    for older callers/tests and now moves the chat's branch leaf instead of
    flipping per-slot active pointers.
    """
    db = db_of(request)
    message = await db.get_message(message_id)
    version = await db.get_message_version(version_id)
    if message is None or version is None or version["message_id"] != message_id:
        raise HTTPException(404, "Version not found")
    chat_id = message["chat_id"]
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    try:
        new_leaf = await db.switch_branch(chat_id, version_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if new_leaf is None:
        raise HTTPException(404, "Version not found")
    entry = await db.get_node_message(version_id)
    if entry is None:
        raise HTTPException(404, "Version not found")
    return {"messages": [_public_message(entry)]}


@router.post("/chats/{chat_id}/stop")
async def stop_chat(request: Request, chat_id: str):
    return {"stopped": runs_of(request).cancel_chat(chat_id)}


@router.get("/models")
async def models(request: Request) -> dict:
    db = db_of(request)
    catalog = await db.list_model_catalog()
    return {
        "models": [
            {
                "id": row["id"],
                "provider": row["provider"],
                "model_id": row["model_id"],
                "name": row["name"],
                "enabled": bool(row["enabled"]),
                "is_default": bool(row["is_default"]),
                "source": row["source"],
            }
            for row in catalog
        ]
    }
