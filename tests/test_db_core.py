"""Backend tests for db.py core CRUD and migrations."""

from __future__ import annotations

from pathlib import Path

import pytest

from nexus.crypto import get_cipher
from nexus.db import Database


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    yield database
    await database.close()


async def test_create_and_list_chats(db):
    chat = await db.create_chat("First chat", goal="say hi")
    assert chat["id"]
    assert chat["title"] == "First chat"
    assert chat["goal"] == "say hi"

    chats = await db.list_chats()
    assert len(chats) == 1
    assert chats[0]["id"] == chat["id"]
    assert chats[0]["title"] == "First chat"
    assert chats[0]["goal"] == "say hi"


async def test_get_and_update_chat(db):
    chat = await db.create_chat("Title")
    await db.update_chat(chat["id"], title="Renamed", goal="new goal")
    got = await db.get_chat(chat["id"])
    assert got["title"] == "Renamed"
    assert got["goal"] == "new goal"


async def test_get_chat_missing_returns_none(db):
    assert await db.get_chat("does-not-exist") is None


async def test_delete_chat_removes_children(db):
    chat = await db.create_chat("Chat")
    await db.add_message(chat["id"], "user", content="hello")
    await db.create_task(chat["id"], "Task one")
    await db.add_upload("file.txt", "text/plain", 5, "excerpt", chat_id=chat["id"])

    await db.delete_chat(chat["id"])

    assert await db.get_chat(chat["id"]) is None
    assert (await db.list_messages(chat["id"])) == []
    assert (await db.list_tasks(chat["id"])) == []


async def test_add_message_returns_active_version(db):
    chat = await db.create_chat("Chat")
    message = await db.add_message(chat["id"], "user", content="hello")
    assert message["active_version_id"]
    assert message["content"] == "hello"
    assert len(message["versions"]) == 1
    assert message["versions"][0]["version"] == 1
    assert message["versions"][0]["content"] == "hello"


async def test_update_message_changes_active_version(db):
    chat = await db.create_chat("Chat")
    message = await db.add_message(chat["id"], "user", content="hello")
    version_id = message["active_version_id"]

    await db.update_message(message["id"], content="hello world")
    got = await db.get_message(message["id"])
    assert got["content"] == "hello world"
    assert got["active_version_id"] == version_id
    version = await db.get_message_version(version_id)
    assert version["content"] == "hello world"


async def test_create_message_version_appends(db):
    chat = await db.create_chat("Chat")
    message = await db.add_message(chat["id"], "user", content="original")
    v1 = message["active_version_id"]

    await db.create_message_version(message["id"], content="edited", source="edit", activate=True)
    got = await db.get_message(message["id"])
    assert got["content"] == "edited"
    assert got["active_version_id"] != v1

    versions = await db.list_message_versions(message["id"])
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[0]["source"] == "original"
    assert versions[1]["source"] == "edit"


async def test_activate_message_version_switches(db):
    chat = await db.create_chat("Chat")
    message = await db.add_message(chat["id"], "user", content="original")
    v1 = message["active_version_id"]

    await db.create_message_version(message["id"], content="edited", source="edit", activate=True)
    v2 = (await db.get_message(message["id"]))["active_version_id"]

    await db.activate_message_version(message["id"], v1)
    got = await db.get_message(message["id"])
    assert got["content"] == "original"
    assert got["active_version_id"] == v1


async def test_settings_roundtrip(db):
    assert await db.get_setting("missing", "default") == "default"
    await db.set_setting("foo", "bar")
    assert await db.get_setting("foo") == "bar"
    await db.set_setting("foo", "baz")
    assert await db.get_setting("foo") == "baz"
    await db.delete_setting("foo")
    assert await db.get_setting("foo", "default") == "default"


async def test_tasks_crud(db):
    chat = await db.create_chat("Chat")
    task = await db.create_task(chat["id"], "Task", detail="details", status="in_progress")
    assert task["status"] == "in_progress"

    updated = await db.update_task(task["id"], status="done")
    assert updated["status"] == "done"

    tasks = await db.list_tasks(chat["id"])
    assert len(tasks) == 1
    assert tasks[0]["status"] == "done"


async def test_notes_roundtrip(db):
    await db.set_note("Editor", "Neovim")
    got = await db.get_note("editor")
    assert got["key"] == "editor"
    assert got["value"] == "Neovim"

    notes = await db.list_notes()
    assert [n["key"] for n in notes] == ["editor"]

    await db.set_note("editor", "Helix")
    assert (await db.get_note("editor"))["value"] == "Helix"

    await db.delete_note("editor")
    assert await db.get_note("editor") is None


async def test_custom_models_crud(db):
    assert await db.add_custom_model("My Model", "user/my-model") is not None
    assert await db.add_custom_model("My Model", "user/my-model") is None  # dup

    got = await db.get_custom_model("user/my-model")
    assert got["name"] == "My Model"

    await db.delete_custom_model("user/my-model")
    assert await db.get_custom_model("user/my-model") is None


async def test_model_catalog_seeded(db):
    catalog = await db.list_model_catalog()
    assert len(catalog) == 2
    enabled = await db.list_model_catalog(enabled_only=True)
    assert len(enabled) == 2

    default = await db.get_default_model_catalog_entry()
    assert default["is_default"] == 1

    nim_id = await db.get_enabled_model_id_for_provider("nim")
    assert nim_id == "nvidia/nemotron-3.5-super-vl-120b-a12b"


async def test_model_catalog_toggle_and_default(db):
    entries = await db.list_model_catalog()
    openrouter = [e for e in entries if e["provider"] == "openrouter"][0]

    await db.set_model_catalog_enabled(openrouter["id"], False)
    enabled = await db.list_model_catalog(enabled_only=True)
    assert all(e["id"] != openrouter["id"] for e in enabled)

    nim = [e for e in entries if e["provider"] == "nim"][0]
    await db.set_model_catalog_default(nim["id"])
    defaults = await db.list_model_catalog()
    assert sum(1 for e in defaults if e["is_default"]) == 1


async def test_encryption_at_rest_roundtrip(db):
    chat = await db.create_chat("Secret title", goal="secret goal")
    await db.add_message(chat["id"], "user", content="secret content")
    await db.set_setting("sensitive", "secret value")
    await db.set_note("note", "secret note")
    await db.create_task(chat["id"], "Secret task")

    # Raw stored bytes should not contain plaintext.
    conn = db.conn
    rows = await conn.execute("SELECT title, goal FROM chats")
    row = await rows.fetchone()
    assert "Secret title" not in row[0]
    assert "secret goal" not in row[1]

    # Decrypted reads return plaintext.
    assert (await db.get_chat(chat["id"]))["title"] == "Secret title"
    assert (await db.get_chat(chat["id"]))["goal"] == "secret goal"


def test_uses_tmp_path(tmp_path):
    assert tmp_path.exists()
