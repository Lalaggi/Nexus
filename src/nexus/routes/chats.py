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
    """
    public = dict(message)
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


class TaskPatch(BaseModel):
    status: str | None = None
    title: str | None = None
    detail: str | None = None


class MessagePatch(BaseModel):
    content: str | None = None


class MessageVersionCreate(BaseModel):
    content: str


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
    }
    if limit is None and before is None:
        messages = await db.list_messages(chat_id)
    else:
        cursor = None
        if before is not None:
            seq, message_id = before.split(":", 1)
            cursor = (int(seq), message_id)
        messages, has_older = await db.list_message_page(chat_id, limit or 24, cursor)
        result["next_before"] = f"{messages[0]['seq']}:{messages[0]['id']}" if has_older else None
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
    first_event = {
        "type": "user_message",
        "message": user_message,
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
        )
    except HTTPException:
        # The optimistic rows would otherwise linger as an empty streaming
        # reply if another request won the race for this chat.
        await db.delete_message(nexus["id"])
        await db.delete_message(user_message["id"])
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


@router.post("/chats/{chat_id}/regenerate")
async def regenerate(request: Request, chat_id: str, body: RegenerateBody | None = None):
    db = db_of(request)
    chat = await db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    if runs_of(request).active_for_chat(chat_id) is not None:
        raise HTTPException(409, "This conversation is already generating a response.")
    messages = await db.list_messages(chat_id)
    if not messages:
        raise HTTPException(400, "Nothing to regenerate.")

    last_user_index = None
    for index in range(len(messages) - 1, -1, -1):
        if messages[index]["role"] == "user":
            last_user_index = index
            break
    if last_user_index is None:
        raise HTTPException(400, "No user message to regenerate from.")
    user_message = messages[last_user_index]
    reply_to_version_id = user_message.get("active_version_id", "")

    # An explicit model/provider on regenerate lets "retry this reply with
    # another model" become a new version of the same message rather than a
    # chat-wide switch.
    override_model = (body.model if body else None) or None
    override_provider = (body.provider if body else None) or None

    selected_model_hint = override_model or chat.get("model")
    selected_provider_hint = override_provider or chat.get("provider")
    selected_provider, selected_model = await resolve_selection(
        db,
        selected_provider_hint,
        selected_model_hint,
        prefer_model=bool(override_model) and not override_provider,
    )
    try:
        resolved = await resolve_provider(db, selected_provider, selected_model)
    except ProviderError as exc:
        raise HTTPException(400, str(exc)) from exc
    if override_model or override_provider:
        await db.update_chat(chat_id, model=selected_model, provider=selected_provider)

    # Regeneration appends a new version to the existing assistant message
    # instead of creating a duplicate sibling. Previous versions are kept so
    # each user version can carry its own chain of responses (alternate
    # timelines) that the user can switch between.
    assistant = None
    for message in messages[last_user_index + 1 :]:
        if message["role"] == "assistant":
            assistant = message
            break

    if assistant is not None:
        previous_version_id = assistant.get("active_version_id", "")
        assistant_message = await db.create_message_version(
            assistant["id"],
            content="",
            source="regenerate",
            reply_to_version_id=reply_to_version_id,
            status="streaming",
            model=resolved.model_id,
            provider=resolved.provider.id,
            model_label=resolved.name,
        )
        if assistant_message is None:
            raise HTTPException(404, "Assistant message not found")
    else:
        previous_version_id = ""
        assistant_message = await db.add_message(
            chat_id,
            "assistant",
            "",
            source="regenerate",
            reply_to_version_id=reply_to_version_id,
            status="streaming",
            model=resolved.model_id,
            provider=resolved.provider.id,
            model_label=resolved.name,
        )

    try:
        run = await _begin_run(
            request,
            chat_id,
            assistant_message["id"],
            model_id=selected_model,
        )
    except HTTPException:
        # Another request won the race for this chat. Restore the previous
        # timeline instead of leaving an empty interrupted version.
        if assistant is not None and previous_version_id:
            await db.activate_message_version(assistant["id"], previous_version_id)
        elif assistant is None:
            await db.delete_message(assistant_message["id"])
        raise
    return _sse_response(request, run)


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


@router.patch("/messages/{message_id}")
async def patch_message(message_id: str, body: MessagePatch, request: Request):
    db = db_of(request)
    message = await db.get_message(message_id)
    if message is None:
        raise HTTPException(404, "Message not found")
    if body.content is None:
        raise HTTPException(400, "Content is required.")
    content = body.content.strip()
    if not content and not message.get("attachments"):
        raise HTTPException(400, "Message is empty.")
    if content == (message.get("content") or ""):
        return {"ok": True, "message": _public_message(message)}
    updated = await db.create_message_version(message_id, content=content, source="edit")
    if updated is None:
        raise HTTPException(404, "Message not found")
    return {"ok": True, "message": _public_message(updated)}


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


@router.post("/chats/{chat_id}/messages/{message_id}/versions")
async def create_message_version(
    chat_id: str, message_id: str, body: MessageVersionCreate, request: Request
) -> dict:
    db = db_of(request)
    message = await db.get_message(message_id)
    if message is None or message["chat_id"] != chat_id:
        raise HTTPException(404, "Message not found")
    content = body.content.strip()
    if not content and not message.get("attachments"):
        raise HTTPException(400, "Message is empty.")
    if content == (message.get("content") or ""):
        return {"ok": True, "message": _public_message(message)}
    updated = await db.create_message_version(message_id, content=content, source="edit")
    if updated is None:
        raise HTTPException(404, "Message not found")
    return {"ok": True, "message": _public_message(updated)}


@router.post("/messages/{message_id}/versions/{version_id}/activate")
async def activate_message_version(message_id: str, version_id: str, request: Request) -> dict:
    db = db_of(request)
    message = await db.get_message(message_id)
    version = await db.get_message_version(version_id)
    if message is None or version is None or version["message_id"] != message_id:
        raise HTTPException(404, "Version not found")

    updated_messages: list[dict] = []
    activated = await db.activate_message_version(message_id, version_id)
    if activated is not None:
        updated_messages.append(activated)

    # Switching one side of an edited turn should switch the other side too, so
    # an edited user message and the reply it produced move together.
    if message["role"] == "assistant":
        linked_id = version.get("reply_to_version_id") or ""
        if linked_id:
            linked_version = await db.get_message_version(linked_id)
            if linked_version and linked_version["message_id"] != message_id:
                linked_message = await db.get_message(linked_version["message_id"])
                if linked_message and linked_message["role"] == "user":
                    linked_updated = await db.activate_message_version(
                        linked_message["id"], linked_version["id"]
                    )
                    if linked_updated is not None:
                        updated_messages.append(linked_updated)
    elif message["role"] == "user":
        following = await db.next_message(message["chat_id"], int(message["seq"]))
        if following and following["role"] == "assistant":
            candidate = await db.latest_version_for_reply(following["id"], version_id)
            if candidate is not None:
                following_updated = await db.activate_message_version(
                    following["id"], candidate["id"]
                )
                if following_updated is not None:
                    updated_messages.append(following_updated)

    await db.touch_chat(message["chat_id"])
    return {"messages": [_public_message(updated) for updated in updated_messages]}


@router.delete("/messages/{message_id}/after")
async def delete_messages_after(message_id: str, request: Request):
    db = db_of(request)
    message = await db.get_message(message_id)
    if message is None:
        raise HTTPException(404, "Message not found")
    await db.delete_messages_after(message["chat_id"], message["seq"])
    await db.touch_chat(message["chat_id"])
    return {"ok": True, "message_id": message_id}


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
