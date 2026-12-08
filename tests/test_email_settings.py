from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI

from nexus.crypto import Cipher
from nexus.db import Database
from nexus.integrations.openemail import Mailbox, Whoami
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


class FakeOpenEmailClient:
    def __init__(self, api_key: str, mailbox_id: str = "") -> None:
        self.api_key = api_key
        self.mailbox_id = mailbox_id
        self.who = Whoami(
            type="mailbox",
            account_id="account-1",
            mailbox_id="mailbox-1",
            credential_id="credential-1",
            key_id=None,
            scope="full",
            kind=None,
            idle_expires_at=None,
            permitted_recipients=None,
        )

    async def whoami(self) -> Whoami:
        return self.who

    async def get_mailbox(self, mailbox_id: str | None = None) -> Mailbox:
        return Mailbox(
            id=mailbox_id or self.mailbox_id or "mailbox-1",
            address="nexus@email.lalaggi.xyz",
            account_id="account-1",
            message_count=3,
        )

    async def close(self) -> None:
        return None


async def test_email_endpoints(monkeypatch, client):
    import nexus.routes.settings as settings_mod

    monkeypatch.setattr(
        settings_mod,
        "OpenEmailClient",
        lambda api_key, mailbox_id="": FakeOpenEmailClient(api_key, mailbox_id),
    )

    # No credential configured yet.
    response = await client.post("/api/settings/email/test")
    assert response.status_code == 400

    # Save only the app password. The mailbox id is discovered by the test call.
    response = await client.put(
        "/api/settings",
        json={"email_api_key": "oemp_test_key", "email_signature": "— Nexus"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email"]["configured"] is True
    assert body["email"]["provider"] == "openemail"
    assert body["email"]["mailbox_id"] == ""
    assert body["email"]["key_hint"] != "oemp_test_key"
    assert body["email"]["key_hint"].endswith("_key") or body["email"]["key_hint"] == ""

    # Test connection discovers and stores the mailbox.
    response = await client.post("/api/settings/email/test")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["address"] == "nexus@email.lalaggi.xyz"
    assert data["mailbox_id"] == "mailbox-1"
    assert data["scope"] == "full"
    assert "nexus@email.lalaggi.xyz" in data["detail"]

    snapshot = (await client.get("/api/settings")).json()
    assert snapshot["email"]["mailbox_id"] == "mailbox-1"
    assert snapshot["email"]["address"] == "nexus@email.lalaggi.xyz"

    # Clearing removes the credential and cached mailbox details.
    response = await client.put("/api/settings", json={"clear_email": True})
    assert response.status_code == 200, response.text
    email = response.json()["email"]
    assert email["configured"] is False
    assert email["mailbox_id"] == ""
    assert email["address"] == ""


async def test_email_test_accepts_unsaved_credentials(monkeypatch, client):
    import nexus.routes.settings as settings_mod

    monkeypatch.setattr(
        settings_mod,
        "OpenEmailClient",
        lambda api_key, mailbox_id="": FakeOpenEmailClient(api_key, mailbox_id),
    )

    response = await client.post(
        "/api/settings/email/test",
        json={"api_key": "oemp_unsaved_key"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["ok"] is True
    assert data["mailbox_id"] == "mailbox-1"

    # A successful test persists the credential and discovered mailbox.
    snapshot = (await client.get("/api/settings")).json()
    assert snapshot["email"]["configured"] is True
    assert snapshot["email"]["mailbox_id"] == "mailbox-1"
    assert snapshot["email"]["address"] == "nexus@email.lalaggi.xyz"


async def test_email_test_rejects_account_key_without_mailbox(monkeypatch, client):
    import nexus.routes.settings as settings_mod

    class AccountKeyClient(FakeOpenEmailClient):
        def __init__(self, api_key: str, mailbox_id: str = "") -> None:
            super().__init__(api_key, mailbox_id)
            self.who = Whoami(
                type="account",
                account_id="account-1",
                mailbox_id=None,
                credential_id=None,
                key_id="key-1",
                scope=None,
                kind=None,
                idle_expires_at=None,
                permitted_recipients=None,
            )

    monkeypatch.setattr(
        settings_mod,
        "OpenEmailClient",
        lambda api_key, mailbox_id="": AccountKeyClient(api_key, mailbox_id),
    )
    await client.put("/api/settings", json={"email_api_key": "oek_test_key"})
    response = await client.post("/api/settings/email/test")
    assert response.status_code == 400
    assert "mailbox id" in response.json()["error"].lower()


async def test_integration_events_crud(tmp_path):
    db = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await db.connect()
    try:
        await db.add_integration_event(
            integration="email",
            action="email.send",
            target="msg-1",
            chat_id="chat-1",
            detail='{"delivery_id": "delivery-1"}',
        )
        events = await db.list_integration_events(integration="email")
        assert len(events) == 1
        assert events[0]["integration"] == "email"
        assert events[0]["action"] == "email.send"
        assert events[0]["target"] == "msg-1"
        assert events[0]["chat_id"] == "chat-1"
        assert events[0]["detail"] == '{"delivery_id": "delivery-1"}'

        # Detail is encrypted at rest; the raw row should not contain plaintext.
        rows = await db._fetchall("SELECT detail FROM integration_events")
        assert '"delivery_id"' not in rows[0]["detail"] and "delivery-1" not in rows[0]["detail"]

        all_events = await db.list_integration_events()
        assert len(all_events) == 1
    finally:
        await db.close()
