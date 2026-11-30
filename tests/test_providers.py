"""Tests for providers.resolve_provider selection logic."""

from __future__ import annotations

import json

import httpx
import pytest

from nexus.config import CONFIG
from nexus.providers import (
    ProviderError,
    StreamClient,
    openrouter_routing,
    resolve_provider,
    resolve_selection,
)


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


async def _make_openrouter_default(db):
    entry = await db.upsert_model_catalog_entry(
        "openrouter", "deepseek/deepseek-chat", "DeepSeek Chat", enabled=1
    )
    await db.set_model_catalog_default(entry["id"])
    return entry


async def test_mismatched_model_is_replaced_with_provider_default(db, monkeypatch):
    await db.set_setting("openrouter_api_key", "test-or-key")
    await _make_openrouter_default(db)
    # A NIM model id must never be sent to OpenRouter; the requested provider
    # wins and its default model is used instead.
    resolved = await resolve_provider(
        db, "openrouter", "nvidia/nemotron-3.5-super-vl-120b-a12b"
    )
    assert resolved.provider.id == "openrouter"
    assert resolved.model_id == "deepseek/deepseek-chat"


async def test_provider_is_inferred_from_model(db):
    provider, model_id = await resolve_selection(
        db, "auto", "nvidia/nemotron-3.5-super-vl-120b-a12b"
    )
    assert (provider, model_id) == ("nim", "nvidia/nemotron-3.5-super-vl-120b-a12b")


async def test_no_hints_uses_catalog_default_pair(db):
    await _make_openrouter_default(db)
    provider, model_id = await resolve_selection(db, None, None)
    assert (provider, model_id) == ("openrouter", "deepseek/deepseek-chat")


async def test_shorthand_without_provider_uses_default_pair(db):
    await _make_openrouter_default(db)
    provider, model_id = await resolve_selection(db, None, "nemotron-3.5-super-vl")
    assert (provider, model_id) == ("openrouter", "deepseek/deepseek-chat")


async def test_explicit_model_without_provider_wins(db):
    await _make_openrouter_default(db)
    # An explicit model request may carry a stale fallback provider; the model
    # is honoured and its owning provider is used instead.
    provider, model_id = await resolve_selection(
        db, "nim", "deepseek/deepseek-chat", prefer_model=True
    )
    assert (provider, model_id) == ("openrouter", "deepseek/deepseek-chat")


async def test_openrouter_routing_ignore(db):
    await db.set_setting("openrouter_provider_ignore", "deepinfra, together")
    assert await openrouter_routing(db) == {"ignore": ["deepinfra", "together"]}


async def test_openrouter_routing_allowlist_wins_over_blocklist(db):
    await db.set_setting("openrouter_provider_only", "anthropic")
    await db.set_setting("openrouter_provider_ignore", "openai")
    assert await openrouter_routing(db) == {"only": ["anthropic"]}


async def test_openrouter_routing_order_and_fallbacks(db):
    await db.set_setting("openrouter_provider_order", "anthropic, openai")
    await db.set_setting("openrouter_allow_fallbacks", "false")
    assert await openrouter_routing(db) == {
        "order": ["anthropic", "openai"],
        "allow_fallbacks": False,
    }


async def test_openrouter_request_includes_provider_routing(db):
    await db.set_setting("openrouter_api_key", "test-or-key")
    await db.set_setting("openrouter_provider_only", "anthropic, openai")
    await db.set_setting("openrouter_allow_fallbacks", "false")
    resolved = await resolve_provider(db, "openrouter", "openai/gpt-4o")

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
        )

    client = StreamClient(
        resolved.provider, resolved.key, transport=httpx.MockTransport(handler)
    )
    async for _ in client.stream([{"role": "user", "content": "hi"}]):
        pass

    assert len(captured) == 1
    body = json.loads(captured[0].content)
    assert body["provider"] == {
        "only": ["anthropic", "openai"],
        "allow_fallbacks": False,
    }


async def test_nim_request_has_no_provider_routing(db):
    await db.set_setting("nim_api_key", "test-nim-key")
    resolved = await resolve_provider(db, "nim", "nvidia/nemotron")

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
        )

    client = StreamClient(
        resolved.provider, resolved.key, transport=httpx.MockTransport(handler)
    )
    async for _ in client.stream([{"role": "user", "content": "hi"}]):
        pass

    assert len(captured) == 1
    body = json.loads(captured[0].content)
    assert "provider" not in body
