"""Tests for OpenRouter provider-routing settings."""

from __future__ import annotations

from cryptography.fernet import Fernet
from fastapi import FastAPI
import httpx
import pytest

from nexus.crypto import Cipher
from nexus.db import Database
from nexus.routes import settings


@pytest.fixture
async def client(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(settings.router)
    db = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    app.state.db = db

    async def fake_sandbox_status():
        return {"available": False, "detail": "off"}

    monkeypatch.setattr(settings, "sandbox_status", fake_sandbox_status)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    await db.close()


async def test_openrouter_routing_defaults(client):
    response = await client.get("/api/settings")
    assert response.status_code == 200
    assert response.json()["openrouter_routing"] == {
        "order": [],
        "only": [],
        "ignore": [],
        "allow_fallbacks": True,
    }


async def test_openrouter_routing_roundtrip(client):
    response = await client.put(
        "/api/settings",
        json={
            "openrouter_provider_order": "anthropic, openai",
            "openrouter_provider_only": "Anthropic, openai",
            "openrouter_allow_fallbacks": False,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["openrouter_routing"] == {
        "order": ["anthropic", "openai"],
        "only": ["anthropic", "openai"],
        "ignore": [],
        "allow_fallbacks": False,
    }


async def test_openrouter_routing_rejects_allow_and_block(client):
    response = await client.put(
        "/api/settings",
        json={
            "openrouter_provider_only": "anthropic",
            "openrouter_provider_ignore": "deepinfra",
        },
    )
    assert response.status_code == 400
    assert "cannot both" in response.json()["detail"]


async def test_openrouter_routing_rejects_bad_slug(client):
    response = await client.put(
        "/api/settings",
        json={"openrouter_provider_only": "not a slug!"},
    )
    assert response.status_code == 400
    assert "Invalid OpenRouter provider slug" in response.json()["detail"]


async def test_openrouter_routing_clears(client):
    await client.put("/api/settings", json={"openrouter_provider_only": "anthropic"})
    response = await client.put("/api/settings", json={"openrouter_provider_only": ""})
    assert response.status_code == 200
    assert response.json()["openrouter_routing"]["only"] == []
