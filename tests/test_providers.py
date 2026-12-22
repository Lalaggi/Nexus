"""Tests for providers.resolve_provider selection logic."""

from __future__ import annotations

import json

import httpx
import pytest

from nexus.config import CONFIG
from nexus.providers import (
    ProviderError,
    StreamClient,
    _input_modalities,
    disable_unavailable_models,
    model_family,
    normalize_upstream_provider,
    openrouter_routing,
    pinned_upstream_base,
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


async def test_models_without_a_provider_key_are_disabled(db):
    await db.create_provider_account("nim", "NIM", "test-nim-key")
    nim_entry = await db.upsert_model_catalog_entry(
        "nim", "nim/usable", "Usable", enabled=1
    )
    or_entry = await db.upsert_model_catalog_entry(
        "openrouter", "openrouter/unusable", "Unusable", enabled=1
    )

    changed = await disable_unavailable_models(db)

    assert changed >= 1
    assert (await db.get_model_catalog_entry(nim_entry["id"]))["enabled"] == 1
    assert (await db.get_model_catalog_entry(or_entry["id"]))["enabled"] == 0


async def test_models_bound_to_a_disabled_account_are_disabled(db):
    first = await db.create_provider_account("openrouter", "First", "key-1")
    second = await db.create_provider_account("openrouter", "Second", "key-2")
    unbound = await db.upsert_model_catalog_entry(
        "openrouter", "openrouter/default-key", "Default key", enabled=1
    )
    bound = await db.upsert_model_catalog_entry(
        "openrouter", "openrouter/bound", "Bound", enabled=1
    )
    await db.set_model_catalog_account(bound["id"], second["id"])
    await db.update_provider_account(second["id"], enabled=False)

    await disable_unavailable_models(db)

    assert (await db.get_model_catalog_entry(unbound["id"]))["enabled"] == 1
    assert (await db.get_model_catalog_entry(bound["id"]))["enabled"] == 0
    assert first["id"]  # the other enabled account remains usable


def _entry(architecture) -> dict:
    return {"metadata_json": json.dumps({"architecture": architecture})}


def test_input_modalities_from_openrouter_list():
    entry = _entry(
        {
            "modality": "text+image+file+audio+video->text",
            "input_modalities": ["text", "image", "video", "file", "audio"],
            "output_modalities": ["text"],
        }
    )
    assert _input_modalities(entry) == frozenset(
        {"text", "image", "video", "file", "audio"}
    )


def test_input_modalities_from_packed_string_and_vision_alias():
    assert _input_modalities(_entry({"modality": "text+vision"})) == frozenset(
        {"text", "image"}
    )


def test_input_modalities_unknown_without_architecture():
    assert _input_modalities(None) is None
    assert _input_modalities({"metadata_json": "{}"}) is None
    assert _input_modalities(_entry({"modality": "bogus"})) is None


def test_model_family_normalization():
    assert model_family("anthropic/claude-sonnet-4.6") == "anthropic/claude-sonnet"
    assert model_family("anthropic/claude-sonnet-4.5") == "anthropic/claude-sonnet"
    assert model_family("meta/muse-ember-1.1") == "meta/muse-ember"
    assert model_family("openai/gpt-5") == "openai/gpt"
    assert model_family("~google/gemini-flash-latest") == "google/gemini-flash"
    assert model_family("x/y:free") == "x/y"


def test_pinned_upstream_base():
    assert pinned_upstream_base({"only": ["google-vertex"]}) == "google-vertex"
    assert pinned_upstream_base({"only": ["google-vertex", "meta"]}) == ""
    assert pinned_upstream_base({"order": ["meta"]}) == ""
    assert (
        pinned_upstream_base({"order": ["meta"], "allow_fallbacks": False}) == "meta"
    )
    assert pinned_upstream_base(None) == ""
    assert normalize_upstream_provider("Google Vertex") == "google-vertex"
    assert normalize_upstream_provider("google-vertex/us") == "google-vertex"


async def test_fresh_install_catalog_is_left_alone(db):
    catalog = await db.list_model_catalog()
    enabled_before = sum(1 for row in catalog if row["enabled"])
    assert enabled_before > 0
    assert await disable_unavailable_models(db) == 0
    assert sum(1 for row in await db.list_model_catalog() if row["enabled"]) == enabled_before
