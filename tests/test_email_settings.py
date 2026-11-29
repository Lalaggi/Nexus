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
    # Avoid touching Podman in tests.
    import nexus.tools.sandbox as sandbox_mod

    async def fake_sandbox_status():
        return {"available": False, "detail": "off"}

    monkeypatch.setattr(sandbox_mod, "sandbox_status", fake_sandbox_status)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    await db.close()


class FakeZurchinClient:
    def __init__(self, api_key: str, inbox_id: str) -> None:
        self.api_key = api_key
        self.inbox_id = inbox_id

    async def list_inboxes(self):
        from nexus.integrations.zurchin import ZurchinInbox

        return [
            ZurchinInbox(
                id="inbox-1",
                address="nexusassistant@email.lalaggi.xyz",
                kind="agent",
                access="agent",
                domain="email.lalaggi.xyz",
                display_name="Nexus assistant",
                hold_suspicious=True,
                status="active",
                created_at="2026-11-26T00:00:00Z",
            )
        ]

    async def get_inbox(self):
        from nexus.integrations.zurchin import ZurchinInbox

        return ZurchinInbox(
            id=self.inbox_id,
            address="nexusassistant@email.lalaggi.xyz",
            kind="agent",
            access="agent",
            domain="email.lalaggi.xyz",
            display_name="Nexus assistant",
            hold_suspicious=True,
            status="active",
            created_at="2026-11-26T00:00:00Z",
        )

    async def close(self) -> None:
        return None


async def test_email_endpoints(monkeypatch, client):
    import nexus.routes.settings as settings_mod

    monkeypatch.setattr(
        settings_mod,
        "ZurchinClient",
        lambda api_key, inbox_id: FakeZurchinClient(api_key, inbox_id),
    )

    # No key configured yet.
    response = await client.post("/api/settings/email/test")
    assert response.status_code == 400

    response = await client.get("/api/settings/email/inboxes")
    assert response.status_code == 400

    # Save a key + inbox via PUT /api/settings.
    response = await client.put(
        "/api/settings",
        json={
            "email_api_key": "pgn_test_key",
            "email_inbox_id": "inbox-1",
            "email_reply_mode": "approve",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email"]["configured"] is True
    assert body["email"]["inbox_id"] == "inbox-1"
    assert body["email"]["reply_mode"] == "approve"
    # Key is never echoed back in full; only a hint is shown.
    assert body["email"]["key_hint"] != "pgn_test_key"
    assert body["email"]["key_hint"].endswith("key") or body["email"]["key_hint"] == ""

    # Test connection reaches the inbox.
    response = await client.post("/api/settings/email/test")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["address"] == "nexusassistant@email.lalaggi.xyz"

    # List inboxes.
    response = await client.get("/api/settings/email/inboxes")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert len(data["inboxes"]) == 1
    assert data["inboxes"][0]["address"] == "nexusassistant@email.lalaggi.xyz"


async def test_integration_events_crud(tmp_path):
    db = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    try:
        await db.add_integration_event(
            integration="email",
            action="email.draft",
            target="msg-1",
            chat_id="chat-1",
            detail='{"draft_id": "draft-1"}',
        )
        events = await db.list_integration_events(integration="email")
        assert len(events) == 1
        assert events[0]["integration"] == "email"
        assert events[0]["action"] == "email.draft"
        assert events[0]["target"] == "msg-1"
        assert events[0]["chat_id"] == "chat-1"
        assert events[0]["detail"] == '{"draft_id": "draft-1"}'

        # Detail is encrypted at rest; the raw row should not contain plaintext.
        rows = await db._fetchall("SELECT detail FROM integration_events")
        assert '"draft_id"' not in rows[0]["detail"] and "draft-1" not in rows[0]["detail"]

        all_events = await db.list_integration_events()
        assert len(all_events) == 1
    finally:
        await db.close()
