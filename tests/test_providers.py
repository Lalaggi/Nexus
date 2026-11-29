"""Tests for providers.resolve_provider selection logic."""

from __future__ import annotations

import pytest

from nexus.config import CONFIG
from nexus.providers import ProviderError, resolve_provider


@pytest.fixture
async def db(tmp_path, monkeypatch):
    from nexus.crypto import get_cipher
    from nexus.db import Database

    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    yield database
    await database.close()


async def test_unknown_provider_raises(db):
    with pytest.raises(ProviderError) as exc:
        await resolve_provider(db, "not-a-provider", "nvidia/nemotron")
    assert "Unknown provider" in str(exc.value)


async def test_missing_api_key_raises(db, monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    monkeypatch.setattr(CONFIG, "nvidia_api_key", "")
    with pytest.raises(ProviderError) as exc:
        await resolve_provider(db, "nim", "nvidia/nemotron-3.5-super-vl-120b-a12b")
    assert "No API key configured" in str(exc.value)


async def test_resolves_nim_with_key(db, monkeypatch):
    await db.set_setting("nim_api_key", "test-nim-key")
    resolved = await resolve_provider(
        db, "nim", "nvidia/nemotron-3.5-super-vl-120b-a12b"
    )
    assert resolved.provider.id == "nim"
    assert resolved.model_id == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert resolved.key == "test-nim-key"
    assert "nvidia.com" in resolved.provider.base_url


async def test_resolves_openrouter_with_key(db, monkeypatch):
    await db.set_setting("openrouter_api_key", "test-or-key")
    resolved = await resolve_provider(db, "openrouter", "nvidia/nemotron-3.5-super-vl:free")
    assert resolved.provider.id == "openrouter"
    assert resolved.key == "test-or-key"
    assert "openrouter.ai" in resolved.provider.base_url


async def test_shorthand_model_resolves_to_catalog_default(db, monkeypatch):
    await db.set_setting("nim_api_key", "test-nim-key")
    # "nemotron-3.5-super-vl" has no "/", so it should resolve to the catalog
    # default for nim.
    resolved = await resolve_provider(db, "nim", "nemotron-3.5-super-vl")
    assert resolved.model_id == "nvidia/nemotron-3.5-super-vl-120b-a12b"


async def test_shorthand_with_no_catalog_model_passes_through(db, monkeypatch):
    # Clear catalog so there's no default to fall back to.
    await db.conn.execute("DELETE FROM model_catalog")
    await db.conn.commit()
    await db.set_setting("nim_api_key", "test-nim-key")
    # No crash; the shorthand is passed through as the model id.
    resolved = await resolve_provider(db, "nim", "nemotron-3.5-super-vl")
    assert resolved.model_id == "nemotron-3.5-super-vl"
