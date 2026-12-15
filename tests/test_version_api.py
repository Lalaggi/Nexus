from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from nexus.crypto import Cipher
from nexus.db import Database
from nexus.routes import chats


class _FakeRun:
    """Minimal run stand-in: replays an immediate done event."""

    def __init__(self, first_event=None):
        self.first_event = first_event or {"type": "meta", "seq": 0}
        self.message_id = ""

    def subscribe(self, after=0):
        done = {
            "type": "done",
            "seq": 999,
            "status": "complete",
            "content": "reply",
            "reasoning": "",
            "tool_events": [],
        }
        return [done], asyncio.Queue()

    def unsubscribe(self, queue):
        pass


@pytest.fixture
async def client(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(chats.router)
    db = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    app.state.db = db

    captured: dict = {}

    async def fake_begin(request, chat_id, message_id, **kwargs):
        captured.update(kwargs)
        captured["message_id"] = message_id
        return _FakeRun(kwargs.get("first_event"))

    async def fake_resolve(db_, provider, model):
        return SimpleNamespace(
            model_id=model,
            name="Fake Model",
            account_label="",
            account_id="",
            provider=SimpleNamespace(id=provider, label=provider),
        )

    monkeypatch.setattr(chats, "_begin_run", fake_begin)
    monkeypatch.setattr(chats, "resolve_provider", fake_resolve)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http, db, captured
    await db.close()


async def _seed(http, db, chat_id):
    user = await db.add_message(chat_id, "user", "ask A")
    assistant = await db.add_message(
        chat_id, "assistant", "reply A", reply_to_version_id=user["active_version_id"]
    )
    return user, assistant


async def test_version_list_create_and_activate(client):
    http, db, _captured = client
    chat = await http.post("/api/chats", json={"title": "c"})
    assert chat.status_code == 200, chat.text
    chat_id = chat.json()["id"]

    _user_msg, assistant = await _seed(http, db, chat_id)
    message_id = assistant["id"]
    active_version_id = assistant["active_version_id"]
    assert len(assistant["versions"]) == 1
    assert assistant["versions"][0]["version"] == 1
    assert assistant["versions"][0]["content"] == "reply A"

    listed = await http.get(f"/api/chats/{chat_id}/messages/{message_id}/versions")
    assert listed.status_code == 200, listed.text
    data = listed.json()
    assert data["active_version_id"] == active_version_id
    assert [v["version"] for v in data["versions"]] == [1]

    # A second version appended at the DB level (the route-level edit flow
    # is edit-resend, covered below) shows up in the same listing.
    await db.create_message_version(message_id, content="edited reply", source="edit")
    listed = await http.get(f"/api/chats/{chat_id}/messages/{message_id}/versions")
    versions = listed.json()["versions"]
    assert len(versions) == 2
    assert versions[1]["content"] == "edited reply"

    # The activate shim switches the branch back to version 1.
    activated = await http.post(f"/api/messages/{message_id}/versions/{active_version_id}/activate")
    assert activated.status_code == 200, activated.text
    assert activated.json()["messages"][0]["active_version_id"] == active_version_id
    assert activated.json()["messages"][0]["content"] == "reply A"


async def test_editing_a_user_message_resubmits_as_a_new_branch(client):
    http, db, captured = client
    chat = await http.post("/api/chats", json={"title": "c"})
    chat_id = chat.json()["id"]
    user_msg, assistant = await _seed(http, db, chat_id)
    user_node_id = user_msg["active_version_id"]

    response = await http.post(
        f"/api/chats/{chat_id}/nodes/{user_node_id}/edit-resend",
        json={"content": "ask B"},
    )
    assert response.status_code == 200, response.text

    # The prompt slot now has two sibling versions; v2 is the edit.
    versions = await db.list_message_versions(user_msg["id"])
    assert len(versions) == 2
    assert versions[1]["source"] == "edit"
    assert versions[1]["content"] == "ask B"
    assert versions[1]["parent_version_id"] == versions[0]["parent_version_id"]

    # The assistant slot gained a sibling replying to the edited prompt;
    # the original reply still hangs off the original prompt.
    replies = await db.list_message_versions(assistant["id"])
    assert len(replies) == 2
    assert replies[0]["parent_version_id"] == user_node_id
    assert replies[1]["parent_version_id"] == versions[1]["id"]

    # The visible path is the new branch only.
    path = await db.get_path_messages(chat_id)
    assert [m["content"] for m in path] == ["ask B", ""]
    assert captured["node_id"] == replies[1]["id"]


async def test_unknown_message_returns_404(client):
    http, _db, _captured = client
    response = await http.get("/api/chats/nope/messages/nope/versions")
    assert response.status_code == 404
    response = await http.post("/api/messages/nope/versions/nope/activate")
    assert response.status_code == 404
