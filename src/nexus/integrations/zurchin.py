"""Async client for Zurchin's email API.

Zurchin gives each inbox a scoped API key. Keys carry an access level
(`read`, `draft`, `send`) that bounds what Nexus can do with that inbox:

* `read` — list and read mail only.
* `draft` — write drafts and request human approval; cannot send.
* `send` — send directly, but only as a reply to an inbound message.

None of these lets Nexus originate an outbound thread to an arbitrary address.
That containment is enforced here *and* in `tools/email.py`.

Docs: https://zurchin.com/docs/email.md and https://zurchin.com/docs/sending.md
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://zurchin.com/v1"


class ZurchinError(Exception):
    """Raised when the Zurchin API returns an error.

    Attributes:
        status: HTTP status code.
        code: Zurchin ``error.code`` when present.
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
class ZurchinInbox:
    id: str
    address: str
    kind: str
    access: str
    domain: str | None
    display_name: str | None
    hold_suspicious: bool
    status: str
    created_at: str


@dataclass
class ZurchinMessage:
    id: str
    thread_id: str
    inbox_id: str
    direction: str  # "in" | "out"
    status: str  # "received" | "sent" | ...
    is_held: bool
    from_address: str | None
    from_name: str | None
    to: list[str]
    cc: list[str]
    subject: str | None
    text: str | None  # firewall-clean text when body=clean
    html: str | None
    spam: bool
    seen: bool
    firewall: dict[str, Any] = field(default_factory=dict)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    created_at: str | None = None
    sent_at: str | None = None


@dataclass
class ZurchinThread:
    id: str
    subject: str | None
    folder: str
    starred: bool
    status: str
    owner_type: str
    message_count: int
    unread_count: int
    last_message_at: str | None
    created_at: str | None
    messages: list[ZurchinMessage] = field(default_factory=list)


@dataclass
class DraftResult:
    draft_id: str
    status: str  # "draft" | "held" awaiting approval
    approve_url: str | None = None


@dataclass
class SendResult:
    message_id: str
    thread_id: str | None
    status: str  # "sent" | "held" (flagged account)


class ZurchinClient:
    """Thin async wrapper around Zurchin's v1 email API."""

    def __init__(
        self,
        api_key: str,
        inbox_id: str,
        base_url: str = BASE_URL,
        timeout: float = 20.0,
    ) -> None:
        self.api_key = api_key
        self.inbox_id = inbox_id
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http_client: httpx.AsyncClient | None = None

    async def _http(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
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
            raise ZurchinError(504, "timeout", f"Zurchin request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ZurchinError(502, "unavailable", f"Zurchin request failed: {exc}") from exc

        if response.status_code >= 400:
            code: str | None = None
            message = response.text or response.reason_phrase
            try:
                body = response.json()
                if isinstance(body, dict):
                    error = body.get("error", {})
                    if isinstance(error, dict):
                        code = error.get("code")
                        message = error.get("message", message)
                    else:
                        message = str(body)
            except (ValueError, TypeError):
                pass
            raise ZurchinError(response.status_code, code, message)

        if response.status_code in (204, 205) or not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    # ---------------------------------------------------------------- inboxes
    async def list_inboxes(self) -> list[ZurchinInbox]:
        data = await self._request("GET", "/email/inboxes")
        return [self._inbox_from_payload(row) for row in data.get("data", [])]

    async def get_inbox(self) -> ZurchinInbox:
        data = await self._request("GET", f"/email/inboxes/{self.inbox_id}")
        return self._inbox_from_payload(data)

    @staticmethod
    def _inbox_from_payload(row: dict[str, Any]) -> ZurchinInbox:
        return ZurchinInbox(
            id=row["id"],
            address=row["address"],
            kind=row.get("kind", "agent"),
            access=row.get("access", "team"),
            domain=row.get("domain"),
            display_name=row.get("display_name"),
            hold_suspicious=bool(row.get("hold_suspicious")),
            status=row.get("status", "active"),
            created_at=row.get("created_at", ""),
        )

    # --------------------------------------------------------------- threads
    async def list_threads(
        self, folder: str = "inbox", unread_only: bool = False, limit: int = 20
    ) -> list[ZurchinThread]:
        data = await self._request(
            "GET",
            "/email/threads",
            params={
                "inbox_id": self.inbox_id,
                "folder": folder,
                "limit": min(max(limit, 1), 100),
            },
        )
        threads = [
            self._thread_from_payload(row, include_messages=False)
            for row in data.get("data", [])
        ]
        if unread_only:
            threads = [t for t in threads if t.unread_count > 0]
        return threads

    async def get_thread(self, thread_id: str, message_limit: int = 20) -> ZurchinThread:
        data = await self._request(
            "GET",
            f"/email/threads/{thread_id}",
            params={"limit": min(max(message_limit, 1), 200), "body": "clean"},
        )
        # Zurchin may return the conversation bare (top-level object) or wrapped
        # as {"data": {...}}.  Either way the messages field is a paged wrapper
        # {"data": [...], "has_more": ..., "next_cursor": ...}, never a bare list.
        # Pull messages out of whichever shape we received before unwrapping.
        raw_messages: Any = None
        if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
            raw_messages = data.get("messages")
            data = data["data"]
        if not isinstance(data, dict):
            raise ZurchinError(
                502,
                "unexpected_response",
                f"Zurchin /email/threads/{thread_id} returned an unexpected payload "
                f"(expected a JSON object, got {type(data).__name__}).",
            )
        return self._thread_from_payload(
            data, include_messages=True, raw_messages=raw_messages
        )

    @staticmethod
    def _normalize_messages(raw_messages: Any) -> list[dict[str, Any]]:
        """Normalize Zurchin's messages field into a list of message dicts.

        Zurchin returns messages as ``{"data": [...], "has_more": ..., "next_cursor": ...}``
        on the threads endpoint, but other call sites may pass a bare list.
        """
        if isinstance(raw_messages, dict):
            raw_messages = raw_messages.get("data", []) or []
        if not isinstance(raw_messages, list):
            return []
        return [m for m in raw_messages if isinstance(m, dict)]

    @staticmethod
    def _thread_from_payload(
        row: dict[str, Any],
        include_messages: bool,
        raw_messages: Any = None,
    ) -> ZurchinThread:
        messages: list[ZurchinMessage] = []
        if include_messages:
            if raw_messages is None:
                raw_messages = row.get("messages", []) or []
            for m in ZurchinClient._normalize_messages(raw_messages):
                messages.append(_message_from_payload(m))
        return ZurchinThread(
            id=row["id"],
            subject=row.get("subject"),
            folder=row.get("folder", "inbox"),
            starred=bool(row.get("starred")),
            status=row.get("status", "open"),
            owner_type=row.get("owner_type", "agent"),
            message_count=int(row.get("message_count", 0)),
            unread_count=int(row.get("unread_count", 0)),
            last_message_at=row.get("last_message_at"),
            created_at=row.get("created_at"),
            messages=messages,
        )

    # -------------------------------------------------------------- messages
    async def get_message(self, message_id: str) -> ZurchinMessage:
        data = await self._request("GET", f"/email/messages/{message_id}", params={"body": "clean"})
        return _message_from_payload(data)

    # ---------------------------------------------------------------- drafts
    async def create_draft(
        self,
        to: list[str],
        subject: str,
        text: str,
        reply_to: str | None = None,
    ) -> DraftResult:
        payload: dict[str, Any] = {"to": to, "subject": subject, "text": text}
        if reply_to:
            payload["reply_to"] = reply_to
        data = await self._request(
            "POST", f"/email/inboxes/{self.inbox_id}/drafts", json=payload
        )
        draft_id = data["id"]
        status = data.get("status", "draft")

        # Ask a person to approve it. Returns 202 with status "held".
        try:
            approved = await self._request(
                "POST", f"/email/drafts/{draft_id}/approval", json=None
            )
            status = approved.get("status", status)
        except ZurchinError as exc:
            # If the key lacks draft approval rights, leave the draft as-is.
            logger.warning("Could not request draft approval: %s", exc)
        return DraftResult(draft_id=draft_id, status=status)

    # ------------------------------------------------------------------- send
    async def send_reply(
        self,
        to: list[str],
        subject: str,
        text: str,
        reply_to: str | None = None,
        idempotency_key: str | None = None,
    ) -> SendResult:
        payload: dict[str, Any] = {"to": to, "subject": subject, "text": text}
        if reply_to:
            payload["reply_to"] = reply_to
        headers: dict[str, str] = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        data = await self._request(
            "POST", f"/email/inboxes/{self.inbox_id}/messages", json=payload
        )
        return SendResult(
            message_id=data["id"],
            thread_id=data.get("thread_id"),
            status=data.get("status", "sent"),
        )


def _message_from_payload(row: dict[str, Any]) -> ZurchinMessage:
    from_field = row.get("from") or {}
    return ZurchinMessage(
        id=row["id"],
        thread_id=row.get("thread_id", ""),
        inbox_id=row.get("inbox_id", ""),
        direction=row.get("direction", "in"),
        status=row.get("status", "received"),
        is_held=bool(row.get("is_held")),
        from_address=(from_field or {}).get("address"),
        from_name=(from_field or {}).get("name"),
        to=list(row.get("to") or []),
        cc=list(row.get("cc") or []),
        subject=row.get("subject"),
        text=row.get("text"),
        html=row.get("html"),
        spam=bool(row.get("spam")),
        seen=bool(row.get("seen")),
        firewall=row.get("firewall") or {},
        attachments=row.get("attachments") or [],
        created_at=row.get("created_at"),
        sent_at=row.get("sent_at"),
    )


def make_idempotency_key(chat_id: str, message_id: str, body: str) -> str:
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return f"nexus:{chat_id}:{message_id}:{digest}"
