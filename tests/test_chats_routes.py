"""Backend tests for chat routes (ASGI transport, no model calls)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from nexus.crypto import get_cipher
from nexus.db import Database
from nexus.routes import chats
from nexus.runs import RunRegistry


@pytest.fixture
async def ctx(tmp_path):
    app = FastAPI()
    app.include_router(chats.router)
    db = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await db.connect()
    app.state.db = db
    app.state.runs = RunRegistry()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield SimpleNamespace(http=http, db=db, app=app)
    await db.close()


async def _make_chat(ctx, title="T"):
    response = await ctx.http.post("/api/chats", json={"title": title})
    assert response.status_code == 200
    return response.json()


async def test_create_chat_uses_catalog_default_pair(ctx):
    # Make an OpenRouter model the default, like a user who switched away from
    # the seeded NIM Nemotron default.
    entry = await ctx.db.upsert_model_catalog_entry(
        "openrouter", "deepseek/deepseek-chat", "DeepSeek Chat", enabled=1
    )
    await ctx.db.set_model_catalog_default(entry["id"])

    created = await _make_chat(ctx, "Default pair")
    assert created["provider"] == "openrouter"
    assert created["model"] == "deepseek/deepseek-chat"


async def test_create_chat_repairs_mismatched_pair(ctx):
    entry = await ctx.db.upsert_model_catalog_entry(
        "openrouter", "deepseek/deepseek-chat", "DeepSeek Chat", enabled=1
    )
    await ctx.db.set_model_catalog_default(entry["id"])

    response = await ctx.http.post(
        "/api/chats",
        json={
            "title": "Mismatch",
            "provider": "openrouter",
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        },
    )
    assert response.status_code == 200
    created = response.json()
    assert created["provider"] == "openrouter"
    assert created["model"] == "deepseek/deepseek-chat"


async def test_list_chats_empty(ctx):
    response = await ctx.http.get("/api/chats")
    assert response.status_code == 200
    assert response.json() == []


async def test_create_and_get_chat(ctx):
    created = await _make_chat(ctx, "My chat")
    chat_id = created["id"]

    response = await ctx.http.get(f"/api/chats/{chat_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["chat"]["id"] == chat_id
    assert body["chat"]["title"] == "My chat"
    assert body["messages"] == []
    assert body["tasks"] == []
    assert body["model_available"] is True


async def test_get_missing_chat_404(ctx):
    response = await ctx.http.get("/api/chats/nope")
    assert response.status_code == 404


async def test_chat_history_pages_preserve_order_and_versions(ctx):
    chat = await _make_chat(ctx)
    chat_id = chat["id"]
    path = f"/api/chats/{chat_id}"
    messages = [
        await ctx.db.add_message(chat_id, "user", content=f"Message {index}")
        for index in range(5)
    ]
    await ctx.db.create_message_version(messages[-1]["id"], content="Edited", source="edit")

    latest = (await ctx.http.get(path, params={"limit": 2})).json()
    assert [m["content"] for m in latest["messages"]] == ["Message 3", "Edited"]
    assert [v["content"] for v in latest["messages"][-1]["versions"]] == ["Message 4", "Edited"]

    # New turns do not shift the older page or repeat a message at its boundary.
    await ctx.db.add_message(chat_id, "user", "New turn")
    middle = (await ctx.http.get(path, params={"limit": 2, "before": latest["next_before"]})).json()
    assert [m["content"] for m in middle["messages"]] == ["Message 1", "Message 2"]
    earliest = (await ctx.http.get(path, params={"limit": 2, "before": middle["next_before"]})).json()
    assert [m["id"] for m in earliest["messages"]] == [messages[0]["id"]]
    assert earliest["next_before"] is None

    full = (await ctx.http.get(path)).json()
    assert len(full["messages"]) == 6
    assert "next_before" not in full


async def test_chat_history_cursor_walks_the_branch_path(ctx):
    # Path paging follows parent pointers, so legacy duplicate ``seq``
    # values no longer affect ordering: the branch order is creation order.
    chat_id = (await _make_chat(ctx))["id"]
    first = await ctx.db.add_message(chat_id, "user", "First")
    second = await ctx.db.add_message(chat_id, "user", "Second")
    await ctx.db.conn.execute("UPDATE messages SET seq = ? WHERE id = ?", (first["seq"], second["id"]))
    await ctx.db.conn.commit()

    path = f"/api/chats/{chat_id}"
    latest = (await ctx.http.get(path, params={"limit": 1})).json()
    assert latest["messages"][0]["id"] == second["id"]
    older = (await ctx.http.get(path, params={"limit": 1, "before": latest["next_before"]})).json()
    assert older["messages"][0]["id"] == first["id"]
    assert older["next_before"] is None
    assert (await ctx.http.get(path, params={"before": "bad-cursor"})).status_code == 422
    assert (await ctx.http.get(path, params={"limit": 101})).status_code == 422


async def test_patch_chat(ctx):
    created = await _make_chat(ctx, "Old")
    chat_id = created["id"]

    response = await ctx.http.patch(f"/api/chats/{chat_id}", json={"title": "New"})
    assert response.status_code == 200
    assert response.json()["title"] == "New"


async def test_delete_chat(ctx):
    created = await _make_chat(ctx, "To delete")
    chat_id = created["id"]

    response = await ctx.http.delete(f"/api/chats/{chat_id}")
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    response = await ctx.http.get(f"/api/chats/{chat_id}")
    assert response.status_code == 404


async def test_tasks_crud_through_routes(ctx):
    created = await _make_chat(ctx, "Tasks chat")
    chat_id = created["id"]

    response = await ctx.http.get(f"/api/chats/{chat_id}/tasks")
    assert response.status_code == 200
    assert response.json()["tasks"] == []

    task = await ctx.db.create_task(chat_id, "Do it", status="in_progress")

    response = await ctx.http.get(f"/api/chats/{chat_id}/tasks")
    assert response.status_code == 200
    tasks = response.json()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["title"] == "Do it"
    assert tasks[0]["status"] == "in_progress"

    response = await ctx.http.patch(f"/api/tasks/{task['id']}", json={"status": "done"})
    assert response.status_code == 200
    assert response.json()["task"]["status"] == "done"


async def test_message_version_routes(ctx):
    created = await _make_chat(ctx, "Versions chat")
    chat_id = created["id"]

    message = await ctx.db.add_message(chat_id, "user", content="original")
    message_id = message["id"]

    response = await ctx.http.get(
        f"/api/chats/{chat_id}/messages/{message_id}/versions"
    )
    assert response.status_code == 200
    versions = response.json()["versions"]
    assert len(versions) == 1
    assert versions[0]["version"] == 1

    # Edited versions are created by the edit-resend flow (see
    # test_tree_branching.py); the DB-level append still backs seeding.
    await ctx.db.create_message_version(message_id, content="edited", source="edit")
    versions = (await ctx.http.get(
        f"/api/chats/{chat_id}/messages/{message_id}/versions"
    )).json()["versions"]
    assert [v["version"] for v in versions] == [1, 2]

    # Activate version 1 (compatibility shim over branch switching).
    v1_id = versions[0]["id"]
    response = await ctx.http.post(
        f"/api/messages/{message_id}/versions/{v1_id}/activate"
    )
    assert response.status_code == 200
    assert response.json()["messages"][0]["content"] == "original"
    assert response.json()["messages"][0]["active_version_id"] == v1_id

    # The old in-place PATCH edit is retired: editing always resubmits.
    response = await ctx.http.patch(
        f"/api/messages/{message_id}", json={"content": "patched"}
    )
    assert response.status_code == 404


async def test_get_chat_exposes_an_active_run(ctx):
    chat = await _make_chat(ctx, "Running")
    assistant = await ctx.db.add_message(chat["id"], "assistant", "", status="streaming")
    run = await ctx.app.state.runs.create(ctx.db, chat["id"], assistant["id"])
    await run.emit({"type": "delta", "text": "Hel"})

    body = (await ctx.http.get(f"/api/chats/{chat['id']}")).json()
    assert body["active_run"] == {
        "message_id": assistant["id"],
        "seq": 1,
        "status": "running",
    }

    await run.emit({"type": "delta", "text": "lo"})
    await run.finish("done")
    body = (await ctx.http.get(f"/api/chats/{chat['id']}")).json()
    assert body["active_run"] is None


async def test_run_replay_streams_events_after_the_cursor(ctx):
    chat = await _make_chat(ctx, "Replay")
    assistant = await ctx.db.add_message(chat["id"], "assistant", "", status="streaming")
    run = await ctx.app.state.runs.create(ctx.db, chat["id"], assistant["id"])
    await run.emit({"type": "delta", "text": "first"})
    await run.emit({"type": "delta", "text": "second"})
    await run.finish("done")

    response = await ctx.http.get(
        f"/api/chats/{chat['id']}/runs/{assistant['id']}/stream", params={"after": 1}
    )
    assert response.status_code == 200
    events = [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert [event["seq"] for event in events] == [2, 3]
    assert events[0]["text"] == "second"
    assert events[-1]["type"] == "done"

    missing = await ctx.http.get(f"/api/chats/{chat['id']}/runs/nope/stream")
    assert missing.status_code == 404


async def test_stop_route_cancels_the_active_run(ctx):
    chat = await _make_chat(ctx, "Stop")
    assistant = await ctx.db.add_message(chat["id"], "assistant", "", status="streaming")
    registry = ctx.app.state.runs
    run = await registry.create(ctx.db, chat["id"], assistant["id"])
    started = asyncio.Event()

    async def runner():
        started.set()
        await run.cancel.wait()
        await ctx.db.update_message(assistant["id"], "_Stopped._", status="complete")
        await run.emit(
            {
                "type": "done",
                "message_id": assistant["id"],
                "content": "_Stopped._",
                "reasoning": "",
                "tool_events": [],
                "duration_ms": 5,
                "cancelled": True,
                "status": "complete",
            }
        )

    registry.start(run, runner)
    await asyncio.wait_for(started.wait(), timeout=1)

    response = await ctx.http.post(f"/api/chats/{chat['id']}/stop")
    assert response.status_code == 200
    assert response.json() == {"stopped": True}
    assert run.task is not None
    await asyncio.wait_for(run.task, timeout=1)
    assert run.cancel.is_set()
    assert registry.active_for_chat(chat["id"]) is None

    # A second stop finds nothing left to cancel.
    again = await ctx.http.post(f"/api/chats/{chat['id']}/stop")
    assert again.json() == {"stopped": False}


async def test_closing_a_stream_does_not_cancel_the_run(ctx):
    class FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    run = await ctx.app.state.runs.create(ctx.db, "chat", "message")
    response = chats._sse_response(FakeRequest(), run)
    iterator = response.body_iterator

    pending = asyncio.create_task(anext(iterator))
    await asyncio.sleep(0)
    await run.emit({"type": "delta", "text": "still here"})
    chunk = await asyncio.wait_for(pending, timeout=1)
    assert "still here" in (chunk.decode() if isinstance(chunk, bytes) else chunk)

    await iterator.aclose()
    assert not run.cancel.is_set()
    assert run.status == "running"


async def test_send_message_rejects_a_second_run_for_the_chat(ctx):
    chat = await _make_chat(ctx, "Busy")
    run = await ctx.app.state.runs.create(ctx.db, chat["id"], "assistant")
    response = await ctx.http.post(
        f"/api/chats/{chat['id']}/messages", json={"content": "hello"}
    )
    assert response.status_code == 409
    await run.finish("done")


async def test_send_message_streams_through_the_run_registry(ctx, monkeypatch):
    async def fake_selection(*args, **kwargs):
        return "nim", "fake/model"

    async def fake_resolve(*args, **kwargs):
        return SimpleNamespace(
            provider=SimpleNamespace(id="nim", label="NVIDIA NIM"),
            name="Fake model",
            model_id="fake/model",
            account_label="Test key",
            account_id="acc_1",
        )

    async def fake_run_turn(db, chat_id, message_id, emit, run, model_id=None, continuation=False):
        await emit(
            {
                "type": "meta",
                "message_id": message_id,
                "provider": "nim",
                "model": "Fake model",
                "model_id": "fake/model",
                "version_id": "",
                "version": 1,
            }
        )
        await emit({"type": "delta", "text": "hello"})
        await db.update_message(message_id, "hello", status="complete")
        await emit(
            {
                "type": "done",
                "message_id": message_id,
                "content": "hello",
                "reasoning": "",
                "tool_events": [],
                "duration_ms": 5,
                "status": "complete",
            }
        )

    monkeypatch.setattr(chats, "resolve_selection", fake_selection)
    monkeypatch.setattr(chats, "resolve_provider", fake_resolve)
    monkeypatch.setattr(chats, "run_turn", fake_run_turn)

    chat = await _make_chat(ctx, "Stream")
    response = await ctx.http.post(
        f"/api/chats/{chat['id']}/messages", json={"content": "hi"}
    )
    assert response.status_code == 200
    events = [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events[0]["type"] == "user_message"
    assert events[0]["seq"] == 1
    assert any(event["type"] == "delta" and event["text"] == "hello" for event in events)
    assert events[-1]["type"] == "done"

    body = (await ctx.http.get(f"/api/chats/{chat['id']}")).json()
    assert body["active_run"] is None
    assistant = next(message for message in body["messages"] if message["role"] == "assistant")
    assert assistant["content"] == "hello"
    assert assistant["status"] == "complete"


async def test_stream_after_prefix_keeps_events_emitted_before_subscribe(ctx):
    run = await ctx.app.state.runs.create(ctx.db, "chat", "message")
    first = await run.emit(
        {"type": "user_message", "message": {"id": "user", "role": "user", "content": "hi"}}
    )
    await run.emit({"type": "meta", "message_id": "message"})
    await run.emit({"type": "delta", "text": "early"})
    await run.finish("done")

    class FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    response = chats._sse_response(FakeRequest(), run, after=first["seq"], prefix=[first])
    chunks = [chunk async for chunk in response.body_iterator]
    events = [
        json.loads(line[len("data: ") :])
        for chunk in chunks
        for line in (chunk.decode() if isinstance(chunk, bytes) else chunk).splitlines()
        if line.startswith("data: ")
    ]
    assert [event["type"] for event in events] == ["user_message", "meta", "delta", "done"]
    assert events[2]["text"] == "early"


async def test_continue_route_appends_to_the_existing_reply(ctx, monkeypatch):
    async def fake_run_turn(db, chat_id, message_id, emit, run, model_id=None, continuation=False):
        assert continuation
        assert run.content == "half"
        await emit({"type": "delta", "text": " more"})
        await db.update_message(message_id, "half more", status="complete")
        await emit(
            {
                "type": "done",
                "message_id": message_id,
                "content": "half more",
                "reasoning": "",
                "tool_events": [],
                "duration_ms": 5,
                "status": "complete",
            }
        )

    monkeypatch.setattr(chats, "run_turn", fake_run_turn)
    chat = await _make_chat(ctx, "Continue")
    assistant = await ctx.db.add_message(chat["id"], "assistant", "half", status="complete")

    path = f"/api/chats/{chat['id']}/messages/{assistant['id']}/continue"
    response = await ctx.http.post(path, json={})
    assert response.status_code == 200
    events = [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert any(
        (event["type"] == "delta" and event["text"] == " more")
        or (event["type"] == "snapshot" and event["content"] == "half more")
        for event in events
    )
    assert events[-1]["type"] == "done"
    assert events[-1]["content"] == "half more"
    stored = await ctx.db.get_message(assistant["id"])
    assert stored["content"] == "half more"
    assert stored["status"] == "complete"
