"""Backend tests for chat routes (ASGI transport, no model calls)."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from nexus.crypto import get_cipher
from nexus.db import Database
from nexus.routes import chats


@pytest.fixture
async def ctx(tmp_path):
    app = FastAPI()
    app.include_router(chats.router)
    db = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await db.connect()
    app.state.db = db
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield SimpleNamespace(http=http, db=db)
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


async def test_chat_history_cursor_handles_duplicate_sequence_numbers(ctx):
    chat_id = (await _make_chat(ctx))["id"]
    first = await ctx.db.add_message(chat_id, "user", "First")
    second = await ctx.db.add_message(chat_id, "user", "Second")
    await ctx.db.conn.execute("UPDATE messages SET seq = ? WHERE id = ?", (first["seq"], second["id"]))
    await ctx.db.conn.commit()

    path = f"/api/chats/{chat_id}"
    latest = (await ctx.http.get(path, params={"limit": 1})).json()
    older = (await ctx.http.get(path, params={"limit": 1, "before": latest["next_before"]})).json()
    assert [older["messages"][0]["id"], latest["messages"][0]["id"]] == sorted(
        [first["id"], second["id"]]
    )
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

    # Create an edited version.
    response = await ctx.http.post(
        f"/api/chats/{chat_id}/messages/{message_id}/versions",
        json={"content": "edited"},
    )
    assert response.status_code == 200
    versions = response.json()["message"]["versions"]
    assert [v["version"] for v in versions] == [1, 2]

    # Activate version 1.
    v1_id = versions[0]["id"]
    response = await ctx.http.post(
        f"/api/messages/{message_id}/versions/{v1_id}/activate"
    )
    assert response.status_code == 200
    assert len(response.json()["messages"]) >= 1

    # Patch message content.
    response = await ctx.http.patch(
        f"/api/messages/{message_id}", json={"content": "patched"}
    )
    assert response.status_code == 200
    assert response.json()["message"]["content"] == "patched"
