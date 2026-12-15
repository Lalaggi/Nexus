"""Hybrid tree branching: edit-resend, leaf-only regenerate, branch memory.

The visible transcript is always the root->leaf path. Editing a user node
creates a sibling user node + a fresh assistant sibling and moves the leaf;
switching to a sibling lands on that subtree's remembered tip.
"""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from nexus.agent import build_context
from nexus.crypto import Cipher, get_cipher
from nexus.db import Database
from nexus.routes import chats
from nexus.runs import RunRegistry


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    yield database
    await database.close()


async def _chain(db, chat_id):
    """U1 A1 U2 A2 as a linear active path; returns version ids by label."""
    u1 = await db.add_message(chat_id, "user", "ask one")
    a1 = await db.add_message(
        chat_id, "assistant", "reply one", reply_to_version_id=u1["active_version_id"]
    )
    u2 = await db.add_message(chat_id, "user", "ask two")
    a2 = await db.add_message(
        chat_id, "assistant", "reply two", reply_to_version_id=u2["active_version_id"]
    )
    return {
        "u1": u1["active_version_id"],
        "a1": a1["active_version_id"],
        "u2": u2["active_version_id"],
        "a2": a2["active_version_id"],
        "u2_slot": u2["id"],
        "a2_slot": a2["id"],
    }


async def _path_contents(db, chat_id):
    return [m["content"] for m in await db.get_path_messages(chat_id)]


async def test_edit_resend_rewinds_and_branches(db):
    chat = await db.create_chat("t")
    ids = await _chain(db, chat["id"])
    assert await _path_contents(db, chat["id"]) == [
        "ask one",
        "reply one",
        "ask two",
        "reply two",
    ]

    user_node, assistant_node = await db.create_edit_resend(
        chat["id"], ids["u2"], "ask two differently", []
    )
    # The edited prompt is a sibling of the original (same parent), and the
    # new reply hangs off the edited prompt — the old reply is untouched.
    assert user_node["parent_version_id"] == ids["a1"]
    assert assistant_node["parent_version_id"] == user_node["id"]
    assert assistant_node["message_id"] == ids["a2_slot"]
    old_reply = await db.get_message_version(ids["a2"])
    assert old_reply["parent_version_id"] == ids["u2"]

    assert await _path_contents(db, chat["id"]) == [
        "ask one",
        "reply one",
        "ask two differently",
        "",
    ]

    # Sibling metadata rides along for the switcher.
    path = await db.get_path_messages(chat["id"])
    edited = path[2]
    assert edited["sibling_count"] == 2
    assert edited["sibling_index"] == 2
    assert [s["content"] for s in edited["siblings"]] == ["ask two", "ask two differently"]


async def test_switch_branch_remembers_subtree_tip(db):
    chat = await db.create_chat("t")
    ids = await _chain(db, chat["id"])
    edited_user, edited_reply = await db.create_edit_resend(
        chat["id"], ids["u2"], "ask two differently", []
    )

    # Switching back to the original prompt lands on its old reply, not
    # the newest branch.
    leaf = await db.switch_branch(chat["id"], ids["u2"])
    assert leaf == ids["a2"]
    assert await _path_contents(db, chat["id"]) == [
        "ask one",
        "reply one",
        "ask two",
        "reply two",
    ]

    # Continue the old branch one more turn...
    u3 = await db.add_message(chat["id"], "user", "follow up")
    a3 = await db.add_message(
        chat["id"], "assistant", "follow reply", reply_to_version_id=u3["active_version_id"]
    )

    # ...then jump to the edited branch and back: the old branch tip is
    # remembered (a3), because each node tracks its last-active child.
    leaf = await db.switch_branch(chat["id"], edited_user["id"])
    assert leaf == edited_reply["id"]
    leaf = await db.switch_branch(chat["id"], ids["u2"])
    assert leaf == a3["active_version_id"]
    assert (await _path_contents(db, chat["id"]))[-1] == "follow reply"


async def test_switch_requires_a_true_sibling(db):
    chat = await db.create_chat("t")
    ids = await _chain(db, chat["id"])
    _edited_user, edited_reply = await db.create_edit_resend(
        chat["id"], ids["u2"], "ask two differently", []
    )
    # The old reply hangs off the old prompt, while the current path's node
    # for that slot hangs off the edited prompt: different branch points,
    # so it is not switchable. (Switching to it is what the prompt's own
    # < n/m > control is for — it moves the whole turn pair together.)
    with pytest.raises(ValueError):
        await db.switch_branch(chat["id"], ids["a2"])
    # A node already on the path simply descends to its remembered tip.
    leaf = await db.switch_branch(chat["id"], ids["a1"])
    assert leaf == edited_reply["id"]


async def test_context_excludes_superseded_branch(db):
    chat = await db.create_chat("t")
    ids = await _chain(db, chat["id"])
    await db.create_edit_resend(chat["id"], ids["u2"], "ask two differently", [])

    context = await build_context(db, chat["id"])
    texts = [
        m["content"] if isinstance(m["content"], str) else str(m["content"])
        for m in context
    ]
    joined = "\n".join(texts)
    assert "ask two differently" in joined
    assert "ask two" not in joined.replace("ask two differently", "")
    assert "reply two" not in joined
    assert "reply one" in joined


class _FakeRun:
    def __init__(self, first_event=None):
        self.first_event = first_event or {"type": "meta", "seq": 0}

    def subscribe(self, after=0):
        return [
            {
                "type": "done",
                "seq": 999,
                "status": "complete",
                "content": "fresh reply",
                "reasoning": "",
                "tool_events": [],
            }
        ], asyncio.Queue()

    def unsubscribe(self, queue):
        pass


@pytest.fixture
async def client(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(chats.router)
    db = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    app.state.db = db
    app.state.runs = RunRegistry()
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
        yield SimpleNamespace(http=http, db=db, captured=captured)
    await db.close()


async def test_regenerate_is_leaf_only_and_uses_composer_model(client):
    chat = await client.http.post("/api/chats", json={"title": "c"})
    chat_id = chat.json()["id"]
    ids = await _chain(client.db, chat_id)
    chat_model_before = (await client.db.get_chat(chat_id))["model"]

    # Composer-selected model differs from the chat's stored model.
    response = await client.http.post(
        f"/api/chats/{chat_id}/regenerate",
        json={"model": "nvidia/nemotron-3.5-super-vl:free", "provider": "openrouter"},
    )
    assert response.status_code == 200, response.text

    # The run used the composer model, targeted the new leaf sibling node,
    # and did not re-point the chat's stored model.
    assert client.captured["model_id"] == "nvidia/nemotron-3.5-super-vl:free"
    replies = await client.db.list_message_versions(ids["a2_slot"])
    assert len(replies) == 2
    assert replies[1]["parent_version_id"] == ids["u2"]
    assert replies[1]["model"] == "nvidia/nemotron-3.5-super-vl:free"
    assert client.captured["node_id"] == replies[1]["id"]
    assert (await client.db.get_chat(chat_id))["model"] == chat_model_before

    # Still exactly one visible reply slot at the leaf.
    path = await client.db.get_path_messages(chat_id)
    assert [m["role"] for m in path] == ["user", "assistant", "user", "assistant"]
    assert path[-1]["sibling_count"] == 2


async def test_edit_resend_rejects_assistant_and_off_path_nodes(client):
    chat = await client.http.post("/api/chats", json={"title": "c"})
    chat_id = chat.json()["id"]
    ids = await _chain(client.db, chat_id)

    # Assistant nodes cannot be edited.
    response = await client.http.post(
        f"/api/chats/{chat_id}/nodes/{ids['a2']}/edit-resend",
        json={"content": "rewritten reply"},
    )
    assert response.status_code == 400

    # Unchanged text is a no-op rejection, not a silent branch.
    response = await client.http.post(
        f"/api/chats/{chat_id}/nodes/{ids['u2']}/edit-resend",
        json={"content": "ask two"},
    )
    assert response.status_code == 400

    # After rewinding, the original prompt is off-path and cannot be edited
    # until the user switches back to its branch.
    await client.db.create_edit_resend(chat_id, ids["u2"], "ask two differently", [])
    response = await client.http.post(
        f"/api/chats/{chat_id}/nodes/{ids['u2']}/edit-resend",
        json={"content": "third wording"},
    )
    assert response.status_code == 409


async def test_switch_branch_route_returns_new_path(client):
    chat = await client.http.post("/api/chats", json={"title": "c"})
    chat_id = chat.json()["id"]
    ids = await _chain(client.db, chat_id)
    edited_user, _edited_reply = await client.db.create_edit_resend(
        chat_id, ids["u2"], "ask two differently", []
    )

    response = await client.http.post(
        f"/api/chats/{chat_id}/switch-branch",
        json={"node_id": ids["u2"], "limit": 24},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [m["content"] for m in body["messages"]] == [
        "ask one",
        "reply one",
        "ask two",
        "reply two",
    ]
    assert body["leaf_node_id"] == ids["a2"]


LEGACY_SCHEMA = """
CREATE TABLE chats (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL DEFAULT 'auto',
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE messages (
    id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '', reasoning TEXT NOT NULL DEFAULT '',
    tool_events TEXT NOT NULL DEFAULT '[]', attachments TEXT NOT NULL DEFAULT '[]',
    duration_ms INTEGER NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '', model_label TEXT NOT NULL DEFAULT '',
    finish_reason TEXT NOT NULL DEFAULT '', truncated INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL, created_at TEXT NOT NULL,
    active_version_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE message_versions (
    id TEXT PRIMARY KEY, message_id TEXT NOT NULL, version INTEGER NOT NULL,
    content TEXT NOT NULL DEFAULT '', reasoning TEXT NOT NULL DEFAULT '',
    tool_events TEXT NOT NULL DEFAULT '[]', attachments TEXT NOT NULL DEFAULT '[]',
    duration_ms INTEGER NOT NULL DEFAULT 0, model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '', model_label TEXT NOT NULL DEFAULT '',
    finish_reason TEXT NOT NULL DEFAULT '', truncated INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'complete', source TEXT NOT NULL DEFAULT 'original',
    reply_to_version_id TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


async def test_legacy_database_backfills_tree_pointers(tmp_path):
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(LEGACY_SCHEMA)
    stamp = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO chats VALUES ('c1', 'Legacy', '', 'm', 'nim', ?, ?)", (stamp, stamp)
    )
    rows = [
        # slot, role, seq, active version, version rows (id, version, content, reply_to)
        ("u1", "user", 1, "v_u1", [("v_u1", 1, "ask one", "")]),
        ("a1", "assistant", 2, "v_a1", [("v_a1", 1, "reply one", "v_u1")]),
        (
            "u2",
            "user",
            3,
            "v_u2b",
            [("v_u2a", 1, "ask two", ""), ("v_u2b", 2, "ask two edited", "")],
        ),
        (
            "a2",
            "assistant",
            4,
            "v_a2b",
            [
                ("v_a2a", 1, "reply two", "v_u2a"),
                ("v_a2b", 2, "reply two edited", "v_u2b"),
            ],
        ),
    ]
    for slot_id, role, seq, active, versions in rows:
        conn.execute(
            "INSERT INTO messages (id, chat_id, role, content, seq, created_at,"
            " active_version_id) VALUES (?, 'c1', ?, ?, ?, ?, ?)",
            (slot_id, role, versions[-1][2], seq, stamp, active),
        )
        for vid, ver, content, reply_to in versions:
            conn.execute(
                "INSERT INTO message_versions (id, message_id, version, content,"
                " status, source, reply_to_version_id, created_at)"
                " VALUES (?, ?, ?, ?, 'complete', 'original', ?, ?)",
                (vid, slot_id, ver, content, reply_to, stamp),
            )
    conn.commit()
    conn.close()

    cipher = Cipher(Fernet.generate_key())
    db = Database(path, cipher=cipher)
    await db.connect()
    try:
        # The active spine reconstructs exactly, with tree pointers filled.
        assert await _path_contents(db, "c1") == [
            "ask one",
            "reply one",
            "ask two edited",
            "reply two edited",
        ]
        leaf = await db.get_leaf_node("c1")
        assert leaf["id"] == "v_a2b"
        assert leaf["depth"] == 3
        edited_prompt = await db.get_message_version("v_u2b")
        assert edited_prompt["parent_version_id"] == "v_a1"
        old_reply = await db.get_message_version("v_a2a")
        assert old_reply["parent_version_id"] == "v_u2a"

        # Switching to the pre-edit branch lands on its reply.
        new_leaf = await db.switch_branch("c1", "v_u2a")
        assert new_leaf == "v_a2a"
        assert await _path_contents(db, "c1") == [
            "ask one",
            "reply one",
            "ask two",
            "reply two",
        ]
    finally:
        await db.close()
