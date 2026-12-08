"""Async client for OpenEmail's REST API.

OpenEmail hosts real mailboxes on a user's own domain and exposes REST, IMAP,
and JMAP. Nexus uses REST because it provides conversation grouping,
pre-computed reply context, server-side MIME parsing, and a thread-reply
endpoint that derives the recipient from the conversation.

Containment lives here and in ``tools/email.py``: the client has no compose
method and cannot address an arbitrary recipient. Its only outbound call is
``reply()``, which posts to an existing thread.

Docs: https://open.email/docs
"""
# Copyright (C) 2026 Ellie Wells <elilovescomputers@gmail.com>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://api.open.email/api/v1"
USER_AGENT = "Nexus/0.1 (email assistant)"

# Public folder names used by the email tools -> OpenEmail labels.
FOLDER_LABELS = {
    "inbox": "INBOX",
    "archive": "Archive",
    "spam": "Junk",
    "trash": "Trash",
}


class OpenEmailError(Exception):
    """Raised when the OpenEmail API returns an error.

    Attributes:
        status: HTTP status code.
        code: OpenEmail ``error`` code when present.
        message: Human-readable description.
    """

    def __init__(self, status: int, code: str | None, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def __str__(self) -> str:
        if self.code:
            return f"{self.status} {self.code}: {self.message}"
        return f"{self.status}: {self.message}"


@dataclass
class Whoami:
    """What the presented credential is and what it reaches."""

    type: str
    account_id: str | None
    mailbox_id: str | None
    credential_id: str | None
    key_id: str | None
    scope: str | None
    kind: str | None
    idle_expires_at: int | None
    permitted_recipients: list[str] | None


@dataclass
class Mailbox:
    id: str
    address: str
    account_id: str | None = None
    message_count: int = 0
    quota_bytes: int | None = None


@dataclass
class EmailAddress:
    address: str
    name: str | None = None


@dataclass
class EmailAttachment:
    filename: str
    content_type: str
    size: int
    inline: bool = False
    content_id: str | None = None


@dataclass
class EmailContent:
    text: str | None
    html: str | None
    text_truncated: bool = False
    html_truncated: bool = False
    headers: dict[str, Any] = field(default_factory=dict)
    attachments: list[EmailAttachment] = field(default_factory=list)


@dataclass
class EmailMessage:
    id: str
    thread_id: str | None
    direction: str  # "in" | "out"
    from_address: str | None
    from_name: str | None
    to: list[str]
    cc: list[str]
    subject: str | None
    snippet: str | None
    received_at: int | None
    sent_at: int | None
    labels: list[str]
    flags: list[str]
    auth: dict[str, Any] | None
    has_attachment: bool
    text: str | None = None
    html: str | None = None
    text_truncated: bool = False
    attachments: list[EmailAttachment] = field(default_factory=list)
    body_error: str | None = None

    @property
    def is_junk(self) -> bool:
        """True when OpenEmail stamped the inbound message as junk."""
        if self.auth and self.auth.get("junk") is True:
            return True
        return any(label.lower() == "junk" for label in self.labels)


@dataclass
class ReplyContext:
    to: str | None
    from_address: str | None
    subject: str | None
    in_reply_to: str | None
    references: list[str]
    inbound_source_id: str | None


@dataclass
class EmailThread:
    id: str
    subject: str | None
    message_count: int
    unread_count: int
    last_message_at: int | None
    participants: list[EmailAddress] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    messages: list[EmailMessage] = field(default_factory=list)
    reply_context: ReplyContext | None = None


@dataclass
class EmailRecipient:
    address: str
    status: str  # delivered | queued | filtered | failed
    delivery_id: str | None = None
    error: str | None = None
    source: str | None = None


@dataclass
class EmailReplyResult:
    delivery_id: str
    recipients: list[EmailRecipient]
    sent_copy: str | None = None
    sent_thread_id: str | None = None


def _address_list(rows: Any) -> list[EmailAddress]:
    addresses: list[EmailAddress] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        address = row.get("email") or row.get("address")
        if address:
            addresses.append(EmailAddress(address=str(address), name=row.get("name")))
    return addresses


def _label_names(rows: Any) -> list[str]:
    names: list[str] = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("name"):
            names.append(str(row["name"]))
    return names


def _body_part(part: Any) -> tuple[str | None, bool]:
    if isinstance(part, dict):
        return part.get("content"), bool(part.get("truncated"))
    if isinstance(part, str):
        return part, False
    return None, False


def _message_from_payload(row: dict[str, Any], own_address: str = "") -> EmailMessage:
    senders = _address_list(row.get("from"))
    sender = senders[0] if senders else None
    own = own_address.strip().lower()
    direction = "out" if own and sender and sender.address.lower() == own else "in"
    auth = row.get("auth") if isinstance(row.get("auth"), dict) else None
    return EmailMessage(
        id=str(row.get("id") or ""),
        thread_id=row.get("threadId"),
        direction=direction,
        from_address=sender.address if sender else None,
        from_name=sender.name if sender else None,
        to=[a.address for a in _address_list(row.get("to"))],
        cc=[a.address for a in _address_list(row.get("cc"))],
        subject=row.get("subject"),
        snippet=row.get("snippet"),
        received_at=row.get("receivedAt"),
        sent_at=row.get("sentAt"),
        labels=_label_names(row.get("labels")),
        flags=[str(flag) for flag in row.get("flags") or []],
        auth=auth,
        has_attachment=bool(row.get("hasAttachment")),
    )


def _content_from_payload(row: dict[str, Any]) -> EmailContent:
    text, text_truncated = _body_part(row.get("text"))
    html, html_truncated = _body_part(row.get("html"))
    attachments = [
        EmailAttachment(
            filename=str(item.get("filename") or "attachment"),
            content_type=str(item.get("contentType") or "application/octet-stream"),
            size=int(item.get("size") or 0),
            inline=bool(item.get("inline")),
            content_id=item.get("contentId"),
        )
        for item in row.get("attachments") or []
        if isinstance(item, dict)
    ]
    headers: dict[str, Any] = {}
    raw_headers = row.get("headers")
    if isinstance(raw_headers, dict):
        headers = {str(key): value for key, value in raw_headers.items()}
    return EmailContent(
        text=text,
        html=html,
        text_truncated=text_truncated,
        html_truncated=html_truncated,
        headers=headers,
        attachments=attachments,
    )


def _reply_context_from_payload(row: Any) -> ReplyContext | None:
    if not isinstance(row, dict):
        return None
    return ReplyContext(
        to=row.get("to"),
        from_address=row.get("from"),
        subject=row.get("subject"),
        in_reply_to=row.get("inReplyTo"),
        references=[str(ref) for ref in row.get("references") or []],
        inbound_source_id=row.get("inboundSourceId"),
    )


def _thread_from_payload(
    row: dict[str, Any], *, own_address: str = "", message_limit: int = 20
) -> EmailThread:
    messages = [
        _message_from_payload(message, own_address)
        for message in row.get("messages") or []
        if isinstance(message, dict)
    ]
    if message_limit > 0 and len(messages) > message_limit:
        messages = messages[-message_limit:]

    participants: list[EmailAddress] = []
    seen: set[str] = set()
    for message in messages:
        if not message.from_address:
            continue
        key = message.from_address.lower()
        if key in seen:
            continue
        seen.add(key)
        participants.append(EmailAddress(address=message.from_address, name=message.from_name))

    timestamps = [m.received_at for m in messages if m.received_at]
    return EmailThread(
        id=str(row.get("threadId") or ""),
        subject=messages[0].subject if messages else None,
        message_count=int(row.get("messageCount") or 0),
        unread_count=sum(1 for message in messages if "seen" not in message.flags),
        last_message_at=max(timestamps) if timestamps else None,
        participants=participants,
        labels=[],
        messages=messages,
        reply_context=_reply_context_from_payload(row.get("replyContext")),
    )


def _thread_from_list_item(row: dict[str, Any]) -> EmailThread:
    exemplar: dict[str, Any] = {}
    raw_exemplar = row.get("exemplar")
    if isinstance(raw_exemplar, dict):
        exemplar = raw_exemplar
    return EmailThread(
        id=str(row.get("threadId") or ""),
        subject=exemplar.get("subject"),
        message_count=int(row.get("messageCount") or 0),
        unread_count=int(row.get("unseenCount") or 0),
        last_message_at=row.get("lastReceivedAt"),
        participants=_address_list(row.get("participants")),
        labels=[str(label) for label in row.get("labels") or []],
    )


def _error_from_response(response: httpx.Response) -> tuple[str | None, str]:
    message = response.text or response.reason_phrase
    try:
        body = response.json()
    except ValueError:
        return None, message
    if not isinstance(body, dict):
        return None, message

    raw_code = body.get("error")
    code = raw_code if isinstance(raw_code, str) else None
    detail = body.get("detail") or body.get("message")
    if isinstance(detail, str) and detail:
        message = detail
    elif code:
        message = code.replace("_", " ")

    issues = body.get("issues")
    if isinstance(issues, list) and issues:
        parts: list[str] = []
        for issue in issues:
            if isinstance(issue, dict):
                path = issue.get("path") or issue.get("field") or ""
                text = issue.get("message") or issue.get("detail") or ""
                parts.append(f"{path}: {text}" if path else str(text))
            elif issue:
                parts.append(str(issue))
        if parts:
            message = f"{message} ({'; '.join(parts)})"
    return code, message


class OpenEmailClient:
    """Thin async wrapper around OpenEmail's v1 REST API."""

    def __init__(
        self,
        api_key: str,
        mailbox_id: str = "",
        base_url: str = BASE_URL,
        timeout: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.mailbox_id = (mailbox_id or "").strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._mailbox_address: str | None = None
        self._http_client: httpx.AsyncClient | None = None

    async def _http(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                },
                timeout=self.timeout,
            )
        return self._http_client

    async def close(self) -> None:
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    async def _request(
        self,
        method: str,
        path: str,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        client = await self._http()
        try:
            response = await client.request(
                method, path, json=json, params=params, headers=headers or None
            )
        except httpx.TimeoutException as exc:
            raise OpenEmailError(504, "timeout", f"OpenEmail request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise OpenEmailError(502, "unavailable", f"OpenEmail request failed: {exc}") from exc

        if response.status_code >= 400:
            code, message = _error_from_response(response)
            raise OpenEmailError(response.status_code, code, message)

        if response.status_code in (204, 205) or not response.content:
            return {}
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------ credentials
    async def whoami(self) -> Whoami:
        data = await self._request("GET", "/auth/whoami")
        return Whoami(
            type=str(data.get("type") or ""),
            account_id=data.get("accountId"),
            mailbox_id=data.get("mailboxId"),
            credential_id=data.get("credentialId"),
            key_id=data.get("keyId"),
            scope=data.get("scope"),
            kind=data.get("kind"),
            idle_expires_at=data.get("idleExpiresAt"),
            permitted_recipients=data.get("permittedRecipients"),
        )

    async def resolve_mailbox_id(self) -> str:
        if self.mailbox_id:
            return self.mailbox_id
        who = await self.whoami()
        if who.mailbox_id:
            self.mailbox_id = who.mailbox_id
            return who.mailbox_id
        raise OpenEmailError(
            400,
            "mailbox_required",
            "This credential is not bound to a mailbox; set a mailbox id.",
        )

    # --------------------------------------------------------------- mailboxes
    async def get_mailbox(self, mailbox_id: str | None = None) -> Mailbox:
        target = (mailbox_id or self.mailbox_id).strip()
        if not target:
            who = await self.whoami()
            target = (who.mailbox_id or "").strip()
        if not target:
            raise OpenEmailError(
                400,
                "mailbox_required",
                "This credential is not bound to a mailbox; set a mailbox id.",
            )
        data = await self._request("GET", f"/mailboxes/{target}")
        mailbox = Mailbox(
            id=str(data.get("id") or target),
            address=str(data.get("primaryAddress") or ""),
            account_id=data.get("accountId"),
            message_count=int(data.get("messageCount") or 0),
            quota_bytes=data.get("quotaBytes"),
        )
        self.mailbox_id = mailbox.id
        self._mailbox_address = mailbox.address
        return mailbox

    async def own_address(self) -> str:
        if self._mailbox_address is None:
            await self.get_mailbox()
        return self._mailbox_address or ""

    # ----------------------------------------------------------------- threads
    async def list_threads(
        self, folder: str = "inbox", unread_only: bool = False, limit: int = 20
    ) -> list[EmailThread]:
        mailbox_id = await self.resolve_mailbox_id()
        params: dict[str, Any] = {
            "label": FOLDER_LABELS.get(folder, "INBOX"),
            "limit": min(max(limit, 1), 100),
        }
        if unread_only:
            params["notFlags"] = "seen"
        data = await self._request("GET", f"/mailboxes/{mailbox_id}/threads", params=params)
        return [
            _thread_from_list_item(row)
            for row in data.get("threads") or []
            if isinstance(row, dict)
        ]

    async def get_thread(
        self, thread_id: str, message_limit: int = 20, folder: str | None = None
    ) -> EmailThread:
        mailbox_id = await self.resolve_mailbox_id()
        own_address = await self.own_address()
        params: dict[str, Any] = {"limit": 200}
        if folder:
            params["label"] = FOLDER_LABELS.get(folder, "INBOX")
        data = await self._request(
            "GET", f"/mailboxes/{mailbox_id}/threads/{thread_id}", params=params
        )
        return _thread_from_payload(
            data, own_address=own_address, message_limit=max(message_limit, 1)
        )

    # ---------------------------------------------------------------- messages
    async def get_message_content(self, message_id: str) -> EmailContent:
        mailbox_id = await self.resolve_mailbox_id()
        data = await self._request(
            "GET", f"/mailboxes/{mailbox_id}/messages/{message_id}/content"
        )
        return _content_from_payload(data)

    # ------------------------------------------------------------------- reply
    async def reply(
        self,
        thread_id: str,
        text: str,
        idempotency_key: str | None = None,
        save: bool = True,
    ) -> EmailReplyResult:
        mailbox_id = await self.resolve_mailbox_id()
        headers: dict[str, str] = {}
        if idempotency_key:
            headers["X-Delivery-Id"] = idempotency_key
        data = await self._request(
            "POST",
            f"/mailboxes/{mailbox_id}/threads/{thread_id}/reply",
            json={"text": text},
            params={"save": "true" if save else "false"},
            headers=headers,
        )
        recipients = [
            EmailRecipient(
                address=str(row.get("address") or ""),
                status=str(row.get("status") or ""),
                delivery_id=row.get("deliveryId"),
                error=row.get("error"),
                source=row.get("source"),
            )
            for row in data.get("recipients") or []
            if isinstance(row, dict)
        ]
        return EmailReplyResult(
            delivery_id=str(data.get("deliveryId") or ""),
            recipients=recipients,
            sent_copy=data.get("sentCopy"),
            sent_thread_id=data.get("sentThreadId"),
        )


def make_idempotency_key(chat_id: str, message_id: str, body: str) -> str:
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return f"nexus:{chat_id}:{message_id}:{digest}"
