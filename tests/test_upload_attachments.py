"""Regression tests for attaching temp uploads to a chat."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexus.config import CONFIG
from nexus.crypto import get_cipher
from nexus.db import Database
from nexus.routes.chats import _prepare_attachments


@pytest.fixture
async def ctx(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(CONFIG, "home", home)
    CONFIG.tempuploads_dir.mkdir(parents=True)
    db = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await db.connect()
    yield SimpleNamespace(db=db, home=home)
    await db.close()


async def _add_temp_upload(db, name: str, payload: bytes, mime: str = "image/png") -> dict:
    CONFIG.tempuploads_dir.mkdir(parents=True, exist_ok=True)
    (CONFIG.tempuploads_dir / name).write_bytes(payload)
    return await db.add_upload(name, mime, len(payload), "")


async def test_repeated_clipboard_names_do_not_overwrite_earlier_uploads(ctx):
    chat = await ctx.db.create_chat("Pasted images")
    first_bytes = b"first screenshot"
    second_bytes = b"second screenshot"

    first = await _add_temp_upload(ctx.db, "image.png", first_bytes)
    first_attachment = (await _prepare_attachments(ctx.db, [first["id"]], chat["id"]))[0]
    assert first_attachment["name"] == "image.png"

    # Clipboard screenshots are all called image.png. Before the fix, moving
    # the second upload into the chat replaced the first file on disk, so the
    # earlier message started rendering the new screenshot.
    second = await _add_temp_upload(ctx.db, "image.png", second_bytes)
    second_attachment = (await _prepare_attachments(ctx.db, [second["id"]], chat["id"]))[0]

    assert second_attachment["name"] == "image-2.png"
    assert second_attachment["url"].endswith("/image-2.png")

    uploads = CONFIG.chat_uploads_dir(chat["id"])
    assert (uploads / "image.png").read_bytes() == first_bytes
    assert (uploads / "image-2.png").read_bytes() == second_bytes

    stored = await ctx.db.get_upload(second["id"])
    assert stored is not None
    assert stored["filename"] == "image-2.png"
    assert stored["chat_id"] == chat["id"]


async def test_duplicate_attachment_ids_are_sent_once(ctx):
    chat = await ctx.db.create_chat("Duplicate ids")
    upload = await _add_temp_upload(ctx.db, "photo.png", b"image")

    attachments = await _prepare_attachments(ctx.db, [upload["id"], upload["id"]], chat["id"])

    assert len(attachments) == 1
    assert attachments[0]["id"] == upload["id"]


async def test_missing_temp_upload_is_skipped(ctx):
    chat = await ctx.db.create_chat("Missing")
    upload = await ctx.db.add_upload("gone.png", "image/png", 10, "")

    assert await _prepare_attachments(ctx.db, [upload["id"]], chat["id"]) == []
