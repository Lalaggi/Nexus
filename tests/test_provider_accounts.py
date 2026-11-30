"""Tests for multi-account providers, model binding, and per-key ZDR routing."""

from __future__ import annotations

import json

import httpx
import pytest
from cryptography.fernet import Fernet

from nexus.crypto import Cipher
from nexus.db import Database
from nexus.providers import (
    ProviderError,
    StreamClient,
    list_accounts,
    openrouter_routing,
    resolve_provider,
)
from nexus.routes import settings as settings_routes


@pytest.fixture
async def db(tmp_path, monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    database = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await database.connect()
    yield database
    await database.close()


async def test_old_model_catalog_schema_upgrades_in_place(tmp_path):
    """An existing catalog without account_id must not break startup.

    Regression: SCHEMA used to create idx_model_catalog_account before
    _ensure_columns added the column, so executescript failed with
    ``no such column: account_id`` on every old database.
    """
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE model_catalog (
            id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            model_id TEXT NOT NULL,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            is_default INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'discovered',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(provider, model_id)
        );
        INSERT INTO model_catalog
            (id, provider, model_id, name, enabled, is_default, source, created_at, updated_at)
        VALUES ('old', 'openrouter', 'old/model', 'Old Model', 1, 0, 'discovered', 'x', 'x');
        """
    )
    conn.commit()
    conn.close()

    db = Database(path, cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    try:
        columns = {
            row[1]
            for row in await (await db.conn.execute("PRAGMA table_info(model_catalog)")).fetchall()
        }
        assert {"account_id", "metadata_json", "context_length"} <= columns
        indexes = {
            row[1]
            for row in await (await db.conn.execute("PRAGMA index_list(model_catalog)")).fetchall()
        }
        assert "idx_model_catalog_account" in indexes
        rows = await db.list_model_catalog()
        assert rows[0]["account_id"] == ""
        assert rows[0]["metadata_json"] == "{}"
        assert rows[0]["context_length"] == 0
    finally:
        await db.close()


async def test_legacy_setting_becomes_default_account(tmp_path, monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    path = tmp_path / "nexus.db"
    cipher = Cipher(Fernet.generate_key())

    first = Database(path, cipher=cipher)
    await first.connect()
    await first.set_setting("nim_api_key", "legacy-nim-key")
    await first.close()

    second = Database(path, cipher=cipher)
    await second.connect()
    accounts = await second.list_provider_accounts("nim")
    assert len(accounts) == 1
    assert accounts[0]["label"] == "NVIDIA NIM"
    assert accounts[0]["is_default"] is True
    assert accounts[0]["api_key"] == "legacy-nim-key"
    assert await second.get_setting("nim_api_key", "") == ""
    await second.close()


async def test_model_is_bound_to_a_specific_account(db):
    default = await db.create_provider_account(
        "openrouter", "Work ZDR", "work-key", options={"zdr": True}, is_default=True
    )
    other = await db.create_provider_account("openrouter", "Muse", "muse-key")
    entry = await db.upsert_model_catalog_entry(
        "openrouter", "muse/spark-1.3-contributor", "Muse Spark", enabled=1
    )
    await db.set_model_catalog_account(entry["id"], other["id"])

    resolved = await resolve_provider(db, "openrouter", "muse/spark-1.3-contributor")
    assert resolved.key == "muse-key"
    assert resolved.account_label == "Muse"
    assert resolved.account_id == other["id"]
    assert resolved.provider.routing == {}  # this account has no ZDR constraint

    default_model = await db.upsert_model_catalog_entry(
        "openrouter", "nvidia/nemotron-3.5-super-vl:free", "Nemotron", enabled=1
    )
    resolved_default = await resolve_provider(db, "openrouter", "nvidia/nemotron-3.5-super-vl:free")
    assert resolved_default.key == "work-key"
    assert resolved_default.account_id == default["id"]
    assert resolved_default.provider.routing == {"zdr": True}
    assert default_model["account_id"] == ""


async def test_bound_disabled_account_is_an_error(db):
    account = await db.create_provider_account("openrouter", "Work", "work-key", is_default=True)
    entry = await db.upsert_model_catalog_entry(
        "openrouter", "confidential/model", "Confidential", enabled=1
    )
    await db.set_model_catalog_account(entry["id"], account["id"])
    await db.update_provider_account(account["id"], enabled=False)

    with pytest.raises(ProviderError) as exc:
        await resolve_provider(db, "openrouter", "confidential/model")
    assert "disabled" in str(exc.value).lower()


async def test_openrouter_routing_merges_account_options(db):
    await db.set_setting("openrouter_provider_only", "anthropic")
    account = await db.create_provider_account(
        "openrouter",
        "ZDR",
        "zdr-key",
        options={"zdr": True, "data_collection": "deny"},
    )
    routing = await openrouter_routing(db, _as_account(account))
    assert routing == {
        "only": ["anthropic"],
        "zdr": True,
        "data_collection": "deny",
    }


async def test_stream_sends_account_headers_and_zdr(db):
    account = await db.create_provider_account(
        "openrouter", "ZDR", "zdr-key", options={"zdr": True, "headers": {"X-Test": "yes"}}
    )
    resolved = await resolve_provider(
        db, "openrouter", "nvidia/nemotron-3.5-super-vl:free", account_id=account["id"]
    )

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
        )

    client = StreamClient(resolved.provider, resolved.key, transport=httpx.MockTransport(handler))
    async for _ in client.stream([{"role": "user", "content": "hi"}]):
        pass

    assert captured[0].headers["X-Test"] == "yes"
    body = json.loads(captured[0].content)
    assert body["provider"] == {"zdr": True}


async def test_sync_binds_discovered_models_to_reporting_account(db, monkeypatch):
    default = await db.create_provider_account(
        "openrouter", "Work ZDR", "work-key", options={"zdr": True}, is_default=True
    )
    muse = await db.create_provider_account("openrouter", "Muse", "muse-key")
    accounts = await list_accounts(db, "openrouter")
    assert {account.id for account in accounts} == {default["id"], muse["id"]}

    async def fake_fetch(provider, account):
        if account.id == muse["id"]:
            return [
                {"id": "muse/spark-1.3-contributor", "name": "Muse Spark 1.3 Contributor"},
                {"id": "shared/model", "name": "Shared", "context_length": 128000},
            ]
        return [{"id": "shared/model", "name": "Shared"}]

    monkeypatch.setattr(settings_routes, "_fetch_account_models", fake_fetch)
    result = await settings_routes._sync_provider_models(
        db, "openrouter", accounts, remove_stale=False
    )
    assert result["ok"] is True
    assert result["synced"] == 3

    muse_entry = await db.get_model_catalog_entry_by_model(
        "openrouter", "muse/spark-1.3-contributor"
    )
    shared = await db.get_model_catalog_entry_by_model("openrouter", "shared/model")
    assert muse_entry["account_id"] == muse["id"]
    # The default account is synced first, so shared models stay on the
    # provider default rather than whichever key happened to report last.
    assert shared["account_id"] == default["id"]
    assert shared["context_length"] == 128000


def _as_account(row: dict):
    from nexus.providers import _account_from_row

    return _account_from_row(row)


async def test_provider_account_endpoints(tmp_path, monkeypatch):
    from fastapi import FastAPI

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    app = FastAPI()
    app.include_router(settings_routes.router)
    db = Database(tmp_path / "api.db", cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    app.state.db = db

    async def fake_sandbox_status():
        return {"available": False, "detail": "off"}

    monkeypatch.setattr(settings_routes, "sandbox_status", fake_sandbox_status)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        created = await http.post(
            "/api/providers/openrouter/accounts",
            json={"label": "Work ZDR", "api_key": "work-key-1234", "zdr": True, "is_default": True},
        )
        assert created.status_code == 200, created.text
        account = created.json()["account"]
        assert account["label"] == "Work ZDR"
        assert account["zdr"] is True
        assert account["is_default"] is True
        assert account["key_hint"] == "…1234"

        second = await http.post(
            "/api/providers/openrouter/accounts",
            json={"label": "Muse", "api_key": "muse-key"},
        )
        assert second.status_code == 200, second.text
        muse = second.json()["account"]

        patched = await http.patch(
            f"/api/providers/accounts/{muse['id']}",
            json={"zdr": False, "enabled": True},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["account"]["zdr"] is None

        defaulted = await http.post(f"/api/providers/accounts/{muse['id']}/default")
        assert defaulted.status_code == 200, defaulted.text
        assert defaulted.json()["account"]["is_default"] is True

        snapshot = await http.get("/api/settings")
        providers = {item["id"]: item for item in snapshot.json()["providers"]}
        assert len(providers["openrouter"]["accounts"]) == 2
        assert providers["openrouter"]["available"] is True

        deleted = await http.delete(f"/api/providers/accounts/{account['id']}")
        assert deleted.status_code == 200, deleted.text

        remaining = await http.get("/api/providers/accounts?provider=openrouter")
        assert [item["label"] for item in remaining.json()["accounts"]] == ["Muse"]

    await db.close()
