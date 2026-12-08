from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexus.integrations.openemail import (
    EmailAddress,
    EmailContent,
    EmailMessage,
    EmailRecipient,
    EmailReplyResult,
    EmailThread,
    OpenEmailClient,
    OpenEmailError,
    ReplyContext,
    _content_from_payload,
    _thread_from_payload,
)
from nexus.tools import email as email_tools


class FakeSetting:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values
        self.events: list[dict] = []

    async def get_setting(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)

    async def add_integration_event(self, **kwargs: object) -> None:
        self.events.append(dict(kwargs))


def inbound_message(*, junk: bool = False, message_id: str = "msg-in") -> EmailMessage:
    return EmailMessage(
        id=message_id,
        thread_id="thread-1",
        direction="in",
        from_address="ellie@example.com",
        from_name="Ellie",
        to=["nexus@example.com"],
        cc=[],
        subject="Hello Nexus",
        snippet="Can you help me?",
        received_at=1796751818,
        sent_at=None,
        labels=["INBOX"],
        flags=[],
        auth={"junk": junk, "spf": "pass", "dkim": "pass", "dmarc": "pass"},
        has_attachment=False,
    )


def make_thread(*, inbound: bool = True, junk: bool = False) -> EmailThread:
    message = inbound_message(junk=junk)
    return EmailThread(
        id="thread-1",
        subject="Hello Nexus",
        message_count=1,
        unread_count=1,
        last_message_at=1796751818,
        participants=[EmailAddress(address="ellie@example.com", name="Ellie")],
        labels=["INBOX"],
        messages=[message],
        reply_context=ReplyContext(
            to="ellie@example.com",
            from_address="nexus@example.com",
            subject="Re: Hello Nexus",
            in_reply_to="<message@example.com>",
            references=["<message@example.com>"],
            inbound_source_id="msg-in" if inbound else None,
        ),
    )


class FakeOpenEmailClient:
    def __init__(self, api_key: str, mailbox_id: str = "") -> None:
        self.api_key = api_key
        self.mailbox_id = mailbox_id
        self.calls: list[dict] = []
        self.thread = make_thread()
        self.content = EmailContent(text="Can you help me?", html=None)
        self.content_error: OpenEmailError | None = None
        self.reply_result = EmailReplyResult(
            delivery_id="delivery-1",
            recipients=[EmailRecipient(address="ellie@example.com", status="delivered")],
            sent_copy="saved",
            sent_thread_id="thread-1",
        )
        self.reply_error: OpenEmailError | None = None

    async def list_threads(self, folder: str = "inbox", unread_only: bool = False, limit: int = 20):
        self.calls.append(
            {"op": "list_threads", "folder": folder, "unread_only": unread_only, "limit": limit}
        )
        return [
            EmailThread(
                id="thread-1",
                subject="Hello",
                message_count=2,
                unread_count=1,
                last_message_at=1796751818,
                participants=[EmailAddress(address="ellie@example.com", name="Ellie")],
                labels=["INBOX"],
            )
        ]

    async def get_thread(
        self, thread_id: str, message_limit: int = 20, folder: str | None = None
    ) -> EmailThread:
        self.calls.append(
            {
                "op": "get_thread",
                "thread_id": thread_id,
                "message_limit": message_limit,
                "folder": folder,
            }
        )
        return self.thread

    async def get_message_content(self, message_id: str) -> EmailContent:
        self.calls.append({"op": "get_message_content", "message_id": message_id})
        if self.content_error is not None:
            raise self.content_error
        return self.content

    async def reply(
        self, thread_id: str, text: str, idempotency_key: str | None = None, save: bool = True
    ) -> EmailReplyResult:
        self.calls.append(
            {
                "op": "reply",
                "thread_id": thread_id,
                "text": text,
                "idempotency_key": idempotency_key,
                "save": save,
            }
        )
        if self.reply_error is not None:
            raise self.reply_error
        return self.reply_result

    async def close(self) -> None:
        return None


def make_ctx(values: dict[str, str]) -> SimpleNamespace:
    class Ctx:
        chat_id = "chat-1"
        db = FakeSetting(values)

    return Ctx()


@pytest.fixture
def configured_ctx(monkeypatch):
    client = FakeOpenEmailClient("oemp_test", "mailbox-1")
    monkeypatch.setattr(
        email_tools, "OpenEmailClient", lambda api_key, mailbox_id="": client
    )
    ctx = make_ctx(
        {
            "email_api_key": "oemp_test",
            "email_mailbox_id": "mailbox-1",
            "email_signature": "\n\n— Nexus",
        }
    )
    return ctx, client


@pytest.mark.asyncio
async def test_email_list(configured_ctx):
    ctx, client = configured_ctx
    result = await email_tools.email_list(ctx, {"folder": "inbox", "unread_only": True})
    assert result.ok is True
    assert len(result.data["threads"]) == 1
    assert result.data["threads"][0]["id"] == "thread-1"
    assert "Hello" in result.content
    call = client.calls[0]
    assert call == {
        "op": "list_threads",
        "folder": "inbox",
        "unread_only": True,
        "limit": 20,
    }


@pytest.mark.asyncio
async def test_email_read(configured_ctx):
    ctx, client = configured_ctx
    result = await email_tools.email_read(
        ctx, {"thread_id": "thread-1", "folder": "spam"}
    )
    assert result.ok is True
    assert result.data["thread"]["id"] == "thread-1"
    assert len(result.data["messages"]) == 1
    message = result.data["messages"][0]
    assert message["from_address"] == "ellie@example.com"
    assert message["text"] == "Can you help me?"
    assert message["junk"] is False
    assert "Can you help me?" in result.content
    assert client.calls[0]["folder"] == "spam"
    assert client.calls[1]["op"] == "get_message_content"


@pytest.mark.asyncio
async def test_email_read_tolerates_body_failure(configured_ctx):
    ctx, client = configured_ctx
    client.content_error = OpenEmailError(422, "unparseable_message", "bad MIME")
    result = await email_tools.email_read(ctx, {"thread_id": "thread-1"})
    assert result.ok is True
    message = result.data["messages"][0]
    assert message["text"] is None
    assert "bad MIME" in message["body_error"]
    assert "body unavailable" in result.content


@pytest.mark.asyncio
async def test_email_reply_sends_directly(configured_ctx):
    ctx, client = configured_ctx
    result = await email_tools.email_reply(
        ctx, {"thread_id": "thread-1", "text": "Sure, I can help."}
    )
    assert result.ok is True
    assert result.data["status"] == "sent"
    assert result.data["recipients"][0]["address"] == "ellie@example.com"
    reply = next(call for call in client.calls if call["op"] == "reply")
    assert reply["thread_id"] == "thread-1"
    assert "Sure, I can help." in reply["text"]
    assert "— Nexus" in reply["text"]
    assert reply["idempotency_key"].startswith("nexus:chat-1:msg-in:")
    assert ctx.db.events[0]["action"] == "email.send"
    assert ctx.db.events[0]["target"] == "msg-in"


@pytest.mark.asyncio
async def test_email_reply_refuses_when_newest_message_is_outbound(configured_ctx):
    ctx, client = configured_ctx
    client.thread = make_thread(inbound=False)
    result = await email_tools.email_reply(ctx, {"thread_id": "thread-1", "text": "Hi"})
    assert result.ok is False
    assert "no unanswered inbound" in result.content.lower()
    assert not any(call["op"] == "reply" for call in client.calls)


@pytest.mark.asyncio
async def test_email_reply_refuses_junk(configured_ctx):
    ctx, client = configured_ctx
    client.thread = make_thread(junk=True)
    result = await email_tools.email_reply(ctx, {"thread_id": "thread-1", "text": "Hi"})
    assert result.ok is False
    assert "junk" in result.content.lower()
    assert not any(call["op"] == "reply" for call in client.calls)


@pytest.mark.asyncio
async def test_email_reply_reports_recipient_not_verified(configured_ctx):
    ctx, client = configured_ctx
    client.reply_result = EmailReplyResult(
        delivery_id="delivery-1",
        recipients=[
            EmailRecipient(
                address="ellie@example.com",
                status="failed",
                error="recipient_not_verified",
                source="verified_recipients",
            )
        ],
    )
    result = await email_tools.email_reply(ctx, {"thread_id": "thread-1", "text": "Hi"})
    assert result.ok is False
    assert "production access" in result.content
    assert "recipient_not_verified" in result.content
    # The attempt is still recorded for the audit trail.
    assert ctx.db.events[0]["action"] == "email.send"


@pytest.mark.asyncio
async def test_email_not_configured():
    ctx = make_ctx({})
    result = await email_tools.email_reply(ctx, {"thread_id": "t", "text": "Hi"})
    assert result.ok is False
    assert "not configured" in result.content.lower()


def test_reply_parameters_have_no_arbitrary_recipient():
    properties = email_tools.PARAMETERS_REPLY["properties"]
    assert "to" not in properties
    assert "message_id" not in properties
    assert set(email_tools.PARAMETERS_REPLY["required"]) == {"thread_id", "text"}


def test_thread_payload_parses_directions_and_reply_context():
    row = {
        "threadId": "thread-1",
        "messageCount": 2,
        "messages": [
            {
                "id": "msg-in",
                "threadId": "thread-1",
                "from": [{"email": "ellie@example.com", "name": "Ellie"}],
                "to": [{"email": "nexus@example.com"}],
                "subject": "Hello Nexus",
                "snippet": "Can you help me?",
                "receivedAt": 1796751818,
                "sentAt": None,
                "labels": [{"name": "INBOX"}],
                "flags": [],
                "auth": {"junk": False, "spf": "pass"},
                "hasAttachment": False,
            },
            {
                "id": "msg-out",
                "threadId": "thread-1",
                "from": [{"email": "nexus@example.com", "name": "Nexus"}],
                "to": [{"email": "ellie@example.com"}],
                "subject": "Re: Hello Nexus",
                "snippet": "Sure",
                "receivedAt": 1796751900,
                "sentAt": 1796751900,
                "labels": [{"name": "Sent"}],
                "flags": ["seen"],
                "auth": None,
                "hasAttachment": False,
            },
        ],
        "replyContext": {
            "to": "ellie@example.com",
            "from": "nexus@example.com",
            "subject": "Re: Hello Nexus",
            "inReplyTo": "<message@example.com>",
            "references": ["<message@example.com>"],
            "inboundSourceId": None,
        },
    }
    thread = _thread_from_payload(row, own_address="nexus@example.com")
    assert thread.id == "thread-1"
    assert [message.direction for message in thread.messages] == ["in", "out"]
    assert thread.messages[0].is_junk is False
    assert thread.reply_context is not None
    assert thread.reply_context.inbound_source_id is None
    assert thread.unread_count == 1


def test_content_payload_handles_body_objects():
    content = _content_from_payload(
        {
            "text": {
                "section": "1",
                "content": "Hello there",
                "size": 11,
                "truncated": True,
                "charset": "utf-8",
            },
            "html": None,
            "headers": {"subject": "Hi"},
            "attachments": [
                {
                    "filename": "report.pdf",
                    "contentType": "application/pdf",
                    "size": 1024,
                    "inline": False,
                }
            ],
        }
    )
    assert content.text == "Hello there"
    assert content.text_truncated is True
    assert content.html is None
    assert content.attachments[0].filename == "report.pdf"


@pytest.mark.asyncio
async def test_client_reply_posts_to_thread_with_idempotency(monkeypatch):
    client = OpenEmailClient("oemp_test", "mailbox-1")
    calls: list[tuple] = []

    async def fake_request(method, path, json=None, params=None, headers=None):
        calls.append((method, path, json, params, headers))
        return {
            "deliveryId": "delivery-1",
            "recipients": [
                {"address": "ellie@example.com", "status": "delivered", "deliveryId": "d1"}
            ],
            "sentCopy": "saved",
            "sentThreadId": "thread-1",
        }

    monkeypatch.setattr(client, "_request", fake_request)
    result = await client.reply("thread-1", "Hello", idempotency_key="nexus:chat:msg:digest")
    assert result.delivery_id == "delivery-1"
    assert result.recipients[0].status == "delivered"
    method, path, body, params, headers = calls[0]
    assert method == "POST"
    assert path == "/mailboxes/mailbox-1/threads/thread-1/reply"
    assert body == {"text": "Hello"}
    assert params == {"save": "true"}
    assert headers == {"X-Delivery-Id": "nexus:chat:msg:digest"}
