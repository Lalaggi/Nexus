from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexus.tools import email as email_tools


class FakeSetting:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    async def get_setting(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)

    async def add_integration_event(self, **kwargs: object) -> None:
        return None


class FakeZurchinClient:
    def __init__(self, api_key: str, inbox_id: str, mode: str = "ok") -> None:
        self.api_key = api_key
        self.inbox_id = inbox_id
        self.mode = mode
        self.calls: list[dict] = []

    async def list_inboxes(self):
        return []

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

    async def list_threads(self, folder="inbox", unread_only=False, limit=20):
        self.calls.append({"op": "list_threads", "folder": folder, "unread_only": unread_only})
        from nexus.integrations.zurchin import ZurchinThread

        return [
            ZurchinThread(
                id="thread-1",
                subject="Hello",
                folder="inbox",
                starred=False,
                status="open",
                owner_type="agent",
                message_count=1,
                unread_count=1,
                last_message_at="2026-11-26T10:00:00Z",
                created_at="2026-11-26T10:00:00Z",
                messages=[],
            )
        ]

    async def get_thread(self, thread_id, message_limit=20):
        self.calls.append({"op": "get_thread", "thread_id": thread_id})
        from nexus.integrations.zurchin import ZurchinMessage, ZurchinThread

        inbound = ZurchinMessage(
            id="msg-in",
            thread_id=thread_id,
            inbox_id=self.inbox_id,
            direction="in",
            status="received",
            is_held=False,
            from_address="ellie@email.lalaggi.xyz",
            from_name="Ellie Wells",
            to=["nexusassistant@email.lalaggi.xyz"],
            cc=[],
            subject="Hello Nexus",
            text="Can you help me?",
            html=None,
            spam=False,
            seen=False,
            firewall={"verdict": "clean", "signals": []},
            attachments=[],
            created_at="2026-11-26T10:00:00Z",
            sent_at=None,
        )
        return ZurchinThread(
            id=thread_id,
            subject="Hello Nexus",
            folder="inbox",
            starred=False,
            status="open",
            owner_type="agent",
            message_count=1,
            unread_count=1,
            last_message_at="2026-11-26T10:00:00Z",
            created_at="2026-11-26T10:00:00Z",
            messages=[inbound],
        )

    async def create_draft(self, to, subject, text, reply_to=None):
        self.calls.append(
            {"op": "create_draft", "to": to, "subject": subject, "reply_to": reply_to}
        )
        from nexus.integrations.zurchin import DraftResult

        return DraftResult(draft_id="draft-1", status="held")

    async def send_reply(self, to, subject, text, reply_to=None, idempotency_key=None):
        self.calls.append({"op": "send_reply", "to": to, "subject": subject, "reply_to": reply_to})
        from nexus.integrations.zurchin import SendResult

        return SendResult(message_id="msg-out", thread_id="thread-1", status="sent")

    async def close(self) -> None:
        return None


def make_ctx(values: dict[str, str], client: FakeZurchinClient) -> SimpleNamespace:
    monkeypatch_client = client

    class Ctx:
        chat_id = "chat-1"
        db = FakeSetting(values)

    return Ctx()


@pytest.fixture
def configured_ctx(monkeypatch):
    client = FakeZurchinClient("pgn_test_key", "inbox-1")
    monkeypatch.setattr(email_tools, "ZurchinClient", lambda api_key, inbox_id: client)
    ctx = make_ctx(
        {
            "email_api_key": "pgn_test_key",
            "email_inbox_id": "inbox-1",
            "email_reply_mode": "approve",
            "email_signature": "\n\n— Nexus",
        },
        client,
    )
    return ctx, client


@pytest.mark.asyncio
async def test_email_list(configured_ctx):
    ctx, client = configured_ctx
    result = await email_tools.email_list(ctx, {})
    assert result.ok is True
    assert len(result.data["threads"]) == 1
    assert result.data["threads"][0]["id"] == "thread-1"
    assert client.calls and client.calls[0]["op"] == "list_threads"


@pytest.mark.asyncio
async def test_email_read(configured_ctx):
    ctx, client = configured_ctx
    result = await email_tools.email_read(ctx, {"thread_id": "thread-1"})
    assert result.ok is True
    assert result.data["thread"]["id"] == "thread-1"
    assert len(result.data["messages"]) == 1
    msg = result.data["messages"][0]
    assert msg["from_address"] == "ellie@email.lalaggi.xyz"
    assert msg["text"] == "Can you help me?"
    assert msg["firewall_verdict"] == "clean"


@pytest.mark.asyncio
async def test_email_reply_approve_mode(configured_ctx):
    ctx, client = configured_ctx
    result = await email_tools.email_reply(
        ctx, {"thread_id": "thread-1", "text": "Sure, I can help."}
    )
    assert result.ok is True
    assert result.data["status"] == "held"
    assert result.data["to"] == "ellie@email.lalaggi.xyz"
    # A draft was created and approval requested.
    assert any(c["op"] == "create_draft" for c in client.calls)
    assert not any(c["op"] == "send_reply" for c in client.calls)


@pytest.mark.asyncio
async def test_email_reply_send_mode(configured_ctx, monkeypatch):
    client = FakeZurchinClient("pgn_key", "inbox-1")
    monkeypatch.setattr(email_tools, "ZurchinClient", lambda api_key, inbox_id: client)
    ctx = make_ctx(
        {
            "email_api_key": "pgn_key",
            "email_inbox_id": "inbox-1",
            "email_reply_mode": "send",
            "email_signature": "",
        },
        client,
    )
    result = await email_tools.email_reply(
        ctx, {"thread_id": "thread-1", "text": "Sure, I can help."}
    )
    assert result.ok is True
    assert result.data["status"] == "sent"
    assert any(c["op"] == "send_reply" for c in client.calls)


@pytest.mark.asyncio
async def test_email_reply_derives_recipient(configured_ctx):
    ctx, client = configured_ctx
    await email_tools.email_reply(ctx, {"thread_id": "thread-1", "text": "Hi"})
    call = next(c for c in client.calls if c["op"] == "create_draft")
    assert call["to"] == ["ellie@email.lalaggi.xyz"]
    assert call["subject"] == "Re: Hello Nexus"
    assert call["reply_to"] == "msg-in"


@pytest.mark.asyncio
async def test_email_reply_no_inbound_message(configured_ctx):
    ctx, client = configured_ctx
    # Thread with only outbound messages.
    client.mode = "outbound_only"
    from nexus.integrations.zurchin import ZurchinMessage, ZurchinThread

    outbound = ZurchinMessage(
        id="msg-out",
        thread_id="thread-1",
        inbox_id="inbox-1",
        direction="out",
        status="sent",
        is_held=False,
        from_address="nexusassistant@email.lalaggi.xyz",
        from_name="Nexus",
        to=["ellie@email.lalaggi.xyz"],
        cc=[],
        subject="Hi",
        text="Hi",
        html=None,
        spam=False,
        seen=True,
        firewall=None,
        attachments=[],
        created_at="2026-11-26T10:00:00Z",
        sent_at="2026-11-26T10:00:00Z",
    )

    async def fake_get_thread(thread_id, message_limit=20):
        return ZurchinThread(
            id=thread_id,
            subject="Hi",
            folder="inbox",
            starred=False,
            status="open",
            owner_type="agent",
            message_count=1,
            unread_count=0,
            last_message_at="2026-11-26T10:00:00Z",
            created_at="2026-11-26T10:00:00Z",
            messages=[outbound],
        )

    client.get_thread = fake_get_thread
    result = await email_tools.email_reply(ctx, {"thread_id": "thread-1", "text": "Hi"})
    assert result.ok is False
    assert "no inbound message" in result.content.lower()


@pytest.mark.asyncio
async def test_email_not_configured():
    ctx = SimpleNamespace(chat_id="chat-1", db=FakeSetting({}))
    result = await email_tools.email_reply(ctx, {"thread_id": "t", "text": "Hi"})
    assert result.ok is False
    assert "not configured" in result.content.lower()


@pytest.mark.asyncio
async def test_email_reply_refuses_suspicious_in_send_mode(configured_ctx, monkeypatch):
    client = FakeZurchinClient("pgn_key", "inbox-1")
    monkeypatch.setattr(email_tools, "ZurchinClient", lambda api_key, inbox_id: client)
    ctx = make_ctx(
        {
            "email_api_key": "pgn_key",
            "email_inbox_id": "inbox-1",
            "email_reply_mode": "send",
            "email_signature": "",
        },
        client,
    )
    # Make the inbound message suspicious.
    from nexus.integrations.zurchin import ZurchinMessage, ZurchinThread

    inbound = ZurchinMessage(
        id="msg-in",
        thread_id="thread-1",
        inbox_id="inbox-1",
        direction="in",
        status="received",
        is_held=False,
        from_address="ellie@email.lalaggi.xyz",
        from_name="Ellie",
        to=["nexusassistant@email.lalaggi.xyz"],
        cc=[],
        subject="Hi",
        text="Hi",
        html=None,
        spam=False,
        seen=False,
        firewall={"verdict": "suspicious", "signals": [{"kind": "assistant_directive"}]},
        attachments=[],
        created_at="2026-11-26T10:00:00Z",
        sent_at=None,
    )

    async def fake_get_thread(thread_id, message_limit=20):
        return ZurchinThread(
            id=thread_id,
            subject="Hi",
            folder="inbox",
            starred=False,
            status="open",
            owner_type="agent",
            message_count=1,
            unread_count=1,
            last_message_at="2026-11-26T10:00:00Z",
            created_at="2026-11-26T10:00:00Z",
            messages=[inbound],
        )

    client.get_thread = fake_get_thread
    result = await email_tools.email_reply(ctx, {"thread_id": "thread-1", "text": "Hi"})
    assert result.ok is False
    assert "suspicious" in result.content.lower()
    assert not any(c["op"] == "send_reply" for c in client.calls)


def test_thread_from_payload_parses_messages_at_top_level():
    """_thread_from_payload must parse messages supplied separately from the
    conversation row (as Zurchin returns them next to "data"), not only inside it."""
    from nexus.integrations.zurchin import ZurchinClient, ZurchinMessage

    row = {
        "id": "thread-1",
        "subject": "Hello Nexus",
        "folder": "inbox",
        "message_count": 1,
        "unread_count": 1,
    }
    raw_messages = [
        {
            "id": "msg-in",
            "thread_id": "thread-1",
            "inbox_id": "inbox-1",
            "direction": "in",
            "status": "received",
            "is_held": False,
            "from": {"address": "ellie@example.com", "name": "Ellie"},
            "to": ["nexus@example.com"],
            "cc": [],
            "subject": "Hello Nexus",
            "text": "Can you help me?",
            "html": None,
            "spam": False,
            "seen": False,
            "firewall": {"verdict": "clean", "signals": []},
            "attachments": [],
            "created_at": "2026-11-26T10:00:00Z",
        }
    ]
    thread = ZurchinClient._thread_from_payload(
        row, include_messages=True, raw_messages=raw_messages
    )
    assert thread.id == "thread-1"
    assert len(thread.messages) == 1
    msg = thread.messages[0]
    assert msg.text == "Can you help me?"
    assert msg.from_address == "ellie@example.com"
    assert msg.direction == "in"


def test_thread_from_payload_bare_row_still_works():
    """A bare conversation row with messages embedded must still parse."""
    from nexus.integrations.zurchin import ZurchinClient

    row = {
        "id": "thread-1",
        "subject": "Hello Nexus",
        "folder": "inbox",
        "messages": [
            {
                "id": "msg-in",
                "thread_id": "thread-1",
                "direction": "in",
                "from": {"address": "ellie@example.com"},
                "text": "Can you help me?",
            }
        ],
    }
    thread = ZurchinClient._thread_from_payload(row, include_messages=True)
    assert len(thread.messages) == 1
    assert thread.messages[0].text == "Can you help me?"


def test_thread_from_payload_messages_dict_with_data():
    """Zurchin returns messages as {"data": [...], "has_more": ..., "next_cursor": ...},
    not a bare list. _thread_from_payload must extract from the wrapper."""
    from nexus.integrations.zurchin import ZurchinClient

    row = {
        "id": "thread-1",
        "subject": "Hello Nexus",
        "folder": "inbox",
        "messages": {
            "data": [
                {
                    "id": "msg-in",
                    "thread_id": "thread-1",
                    "direction": "in",
                    "from": {"address": "ellie@example.com"},
                    "text": "Can you help me?",
                }
            ],
            "has_more": False,
            "next_cursor": None,
        },
    }
    thread = ZurchinClient._thread_from_payload(row, include_messages=True)
    assert len(thread.messages) == 1
    assert thread.messages[0].text == "Can you help me?"


@pytest.mark.asyncio
async def test_get_thread_wrapped_response_parses_messages(monkeypatch):
    """get_thread must extract messages from Zurchin's real response shape: the
    conversation is the top-level object and messages is {"data": [...]}."""
    from nexus.integrations.zurchin import ZurchinClient

    client = ZurchinClient("pgn_test_key", "inbox-1")
    wrapped = {
        "id": "thread-1",
        "subject": "Hello Nexus",
        "folder": "inbox",
        "message_count": 1,
        "unread_count": 1,
        "last_message_at": "2026-11-26T10:00:00Z",
        "created_at": "2026-11-26T10:00:00Z",
        "messages": {
            "data": [
                {
                    "id": "msg-in",
                    "thread_id": "thread-1",
                    "inbox_id": "inbox-1",
                    "direction": "in",
                    "status": "received",
                    "is_held": False,
                    "from": {"address": "ellie@example.com", "name": "Ellie"},
                    "to": ["nexus@example.com"],
                    "cc": [],
                    "subject": "Hello Nexus",
                    "text": "Can you help me?",
                    "html": None,
                    "spam": False,
                    "seen": False,
                    "firewall": {"verdict": "clean", "signals": []},
                    "attachments": [],
                    "created_at": "2026-11-26T10:00:00Z",
                    "sent_at": None,
                },
            ],
            "has_more": False,
            "next_cursor": None,
        },
    }

    async def fake_request(method, path, json=None, params=None, headers=None):
        return wrapped

    monkeypatch.setattr(client, "_request", fake_request)
    thread = await client.get_thread("thread-1", message_limit=20)
    assert thread.id == "thread-1"
    assert len(thread.messages) == 1
    assert thread.messages[0].text == "Can you help me?"
    assert thread.messages[0].from_address == "ellie@example.com"
    assert thread.message_count == 1
    assert thread.unread_count == 1


@pytest.mark.asyncio
async def test_email_read_wrapped_api_response(configured_ctx, monkeypatch):
    """email_read must surface message bodies when Zurchin wraps messages next to
    data — this is the reported bug (metadata only, no body)."""
    ctx, _ = configured_ctx
    from nexus.integrations.zurchin import ZurchinClient

    client = ZurchinClient("pgn_test_key", "inbox-1")
    wrapped = {
        "id": "thread-1",
        "subject": "Hello Nexus",
        "folder": "inbox",
        "message_count": 1,
        "unread_count": 1,
        "last_message_at": "2026-11-26T10:00:00Z",
        "created_at": "2026-11-26T10:00:00Z",
        "messages": {
            "data": [
                {
                    "id": "msg-in",
                    "thread_id": "thread-1",
                    "inbox_id": "inbox-1",
                    "direction": "in",
                    "status": "received",
                    "is_held": False,
                    "from": {"address": "ellie@email.lalaggi.xyz", "name": "Ellie Wells"},
                    "to": ["nexusassistant@email.lalaggi.xyz"],
                    "cc": [],
                    "subject": "Hello Nexus",
                    "text": "Can you help me?",
                    "html": None,
                    "spam": False,
                    "seen": False,
                    "firewall": {"verdict": "clean", "signals": []},
                    "attachments": [],
                    "created_at": "2026-11-26T10:00:00Z",
                    "sent_at": None,
                },
            ],
            "has_more": False,
            "next_cursor": None,
        },
    }

    async def fake_request(method, path, json=None, params=None, headers=None):
        return wrapped

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(email_tools, "ZurchinClient", lambda api_key, inbox_id: client)

    result = await email_tools.email_read(ctx, {"thread_id": "thread-1"})
    assert result.ok is True
    assert len(result.data["messages"]) == 1
    msg = result.data["messages"][0]
    assert msg["text"] == "Can you help me?"
    assert msg["from_address"] == "ellie@email.lalaggi.xyz"
    assert msg["firewall_verdict"] == "clean"
    assert "Can you help me?" in result.content


@pytest.mark.asyncio
async def test_email_reply_wrapped_api_response(configured_ctx, monkeypatch):
    """email_reply must find an inbound message when Zurchin returns messages as
    {"data": [...]} — the reported "no inbound message to reply to" bug."""
    ctx, _ = configured_ctx
    from nexus.integrations.zurchin import ZurchinClient

    client = ZurchinClient("pgn_test_key", "inbox-1")
    wrapped = {
        "id": "thread-1",
        "subject": "Hello Nexus",
        "folder": "inbox",
        "message_count": 1,
        "unread_count": 1,
        "last_message_at": "2026-11-26T10:00:00Z",
        "created_at": "2026-11-26T10:00:00Z",
        "messages": {
            "data": [
                {
                    "id": "msg-in",
                    "thread_id": "thread-1",
                    "inbox_id": "inbox-1",
                    "direction": "in",
                    "status": "received",
                    "is_held": False,
                    "from": {"address": "ellie@email.lalaggi.xyz", "name": "Ellie Wells"},
                    "to": ["nexusassistant@email.lalaggi.xyz"],
                    "cc": [],
                    "subject": "Hello Nexus",
                    "text": "Can you help me?",
                    "html": None,
                    "spam": False,
                    "seen": False,
                    "firewall": {"verdict": "clean", "signals": []},
                    "attachments": [],
                    "created_at": "2026-11-26T10:00:00Z",
                    "sent_at": None,
                },
            ],
            "has_more": False,
            "next_cursor": None,
        },
    }

    calls: list[tuple[str, str, dict | None]] = []

    async def fake_request(method, path, json=None, params=None, headers=None):
        calls.append((method, path, json))
        if path.endswith("/threads/thread-1"):
            return wrapped
        if path.endswith("/drafts"):
            return {"id": "draft-1", "status": "draft"}
        if path.endswith("/approval"):
            return {"status": "held"}
        return {}

    monkeypatch.setattr(client, "_request", fake_request)
    monkeypatch.setattr(email_tools, "ZurchinClient", lambda api_key, inbox_id: client)

    result = await email_tools.email_reply(
        ctx, {"thread_id": "thread-1", "text": "Sure, I can help."}
    )
    assert result.ok is True
    assert result.data["status"] == "held"
    assert result.data["to"] == "ellie@email.lalaggi.xyz"
    draft_calls = [c for c in calls if c[1].endswith("/drafts")]
    assert len(draft_calls) == 1
    assert draft_calls[0][2]["reply_to"] == "msg-in"
    assert not any(c[1].endswith("/messages") for c in calls)
