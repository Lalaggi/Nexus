"""Email tools for Nexus: read and reply only.

Nexus can read mail from its configured inbox and reply to an *existing*
inbound message. It can never originate a new outbound thread or choose an
arbitrary recipient — that containment is the core abuse boundary.

Credentials live in the encrypted settings table
(`email_api_key`, `email_inbox_id`) and are shared across all chats. Each chat
is still isolated in what it does (its own drafts, threads it opens).

Zurchin access levels bound what a key can do:

* `read` — list and read mail.
* `draft` — create drafts and request human approval; cannot send.
* `send` — send directly, but only as a reply to an inbound message.

The default reply mode is `approve`: Nexus writes a draft and waits for the
user to approve it in Zurchin. Nothing leaves until a person sends it.

Docs: https://zurchin.com/docs/email.md and https://zurchin.com/docs/sending.md
"""

from __future__ import annotations

import json
import logging

from ..integrations.zurchin import ZurchinClient, ZurchinError, make_idempotency_key
from .base import Tool, ToolContext, ToolResult, register

log = logging.getLogger(__name__)

MAX_BODY_CHARS = 20_000
DEFAULT_MESSAGE_LIMIT = 20

REPLY_MODE_APPROVE = "approve"
REPLY_MODE_SEND = "send"

_NOT_CONFIGURED = (
    "Email is not configured. Set a Zurchin API key and inbox in Settings → "
    "Integrations → Email, then test the connection."
)


def _fail(message: str, summary: str) -> ToolResult:
    return ToolResult(content=message, ok=False, summary=summary)


def _success(content: str, summary: str, data: dict | None = None) -> ToolResult:
    return ToolResult(content=content, ok=True, summary=summary, data=data or {})


async def _require_email(ctx: ToolContext) -> tuple[str, str, str, str] | None:
    """Return (api_key, inbox_id, reply_mode, signature) or None when not configured."""
    api_key = await ctx.db.get_setting("email_api_key", "")
    inbox_id = await ctx.db.get_setting("email_inbox_id", "")
    if not api_key or not inbox_id:
        return None
    reply_mode = await ctx.db.get_setting("email_reply_mode", REPLY_MODE_APPROVE)
    if reply_mode not in {REPLY_MODE_APPROVE, REPLY_MODE_SEND}:
        reply_mode = REPLY_MODE_APPROVE
    signature = await ctx.db.get_setting("email_signature", "")
    return api_key, inbox_id, reply_mode, signature


def _thread_summary(thread: Any) -> dict[str, Any]:
    return {
        "id": thread.id,
        "subject": thread.subject,
        "folder": thread.folder,
        "status": thread.status,
        "message_count": thread.message_count,
        "unread_count": thread.unread_count,
        "last_message_at": thread.last_message_at,
        "created_at": thread.created_at,
    }


def _message_summary(message: Any) -> dict[str, Any]:
    firewall = message.firewall or {}
    return {
        "id": message.id,
        "thread_id": message.thread_id,
        "direction": message.direction,
        "status": message.status,
        "is_held": message.is_held,
        "from_address": message.from_address,
        "from_name": message.from_name,
        "to": message.to,
        "cc": message.cc,
        "subject": message.subject,
        "text": message.text,
        "spam": message.spam,
        "seen": message.seen,
        "firewall_verdict": firewall.get("verdict"),
        "firewall_signals": [s.get("kind") for s in (firewall.get("signals") or [])],
        "attachment_count": len(message.attachments or []),
        "created_at": message.created_at,
    }


async def email_list(ctx: ToolContext, args: dict) -> ToolResult:
    """List threads in the configured inbox."""
    creds = await _require_email(ctx)
    if creds is None:
        return _fail(_NOT_CONFIGURED, "Email not configured")
    api_key, inbox_id, _reply_mode, _signature = creds

    folder = str(args.get("folder") or "inbox")
    if folder not in {"inbox", "archive", "spam", "trash"}:
        folder = "inbox"
    unread_only = bool(args.get("unread_only", False))
    try:
        limit = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 50))

    client = ZurchinClient(api_key, inbox_id)
    try:
        threads = await client.list_threads(folder=folder, unread_only=unread_only, limit=limit)
    finally:
        await client.close()

    items = [_thread_summary(t) for t in threads]
    lines = [f"Threads in {folder} ({len(items)}):"]
    for t in items:
        marker = " ●" if t["unread_count"] > 0 else ""
        lines.append(
            f"  {t['id']} {t['subject'] or '(no subject)'} — {t['unread_count']} unread{marker}"
        )
    return _success("\n".join(lines), "Email threads listed", {"threads": items})


async def email_read(ctx: ToolContext, args: dict) -> ToolResult:
    """Read a thread's messages with firewall-cleaned bodies."""
    creds = await _require_email(ctx)
    if creds is None:
        return _fail(_NOT_CONFIGURED, "Email not configured")
    api_key, inbox_id, _reply_mode, _signature = creds

    thread_id = args.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id.strip():
        return _fail("A thread_id is required.", "Missing thread_id")
    try:
        message_limit = int(args.get("message_limit") or DEFAULT_MESSAGE_LIMIT)
    except (TypeError, ValueError):
        message_limit = DEFAULT_MESSAGE_LIMIT
    message_limit = max(1, min(message_limit, 50))

    client = ZurchinClient(api_key, inbox_id)
    try:
        thread = await client.get_thread(thread_id.strip(), message_limit=message_limit)
    except ZurchinError as exc:
        return _fail(f"Could not read thread: {exc}", "Read thread failed")
    finally:
        await client.close()

    lines = [
        f"Thread {thread.id} — {thread.subject or '(no subject)'} "
        f"({thread.message_count} messages, {thread.unread_count} unread)",
        "",
    ]
    for message in thread.messages:
        direction = "▸" if message.direction == "in" else "▹"
        from_line = message.from_name or message.from_address or "?"
        lines.append(f"{direction} {message.created_at or ''} {from_line}")
        if message.subject:
            lines.append(f"    Subject: {message.subject}")
        if message.is_held:
            lines.append("    [held for human review in Zurchin — content not available]")
        elif message.text:
            body = message.text
            if len(body) > MAX_BODY_CHARS:
                body = (
                    body[:MAX_BODY_CHARS]
                    + f"\n…[truncated {len(message.text) - MAX_BODY_CHARS:,} chars]"
                )
            lines.append(f"    {body}")
        else:
            lines.append("    (no text body)")
        fw = message.firewall or {}
        if fw.get("verdict") == "suspicious":
            signals = [s.get("kind") for s in (fw.get("signals") or [])]
            lines.append(f"    [firewall: suspicious — {', '.join(signals)}]")
        lines.append("")
    content = "\n".join(lines).rstrip()
    return _success(
        content,
        "Thread read",
        {
            "thread": _thread_summary(thread),
            "messages": [_message_summary(m) for m in thread.messages],
        },
    )


async def email_reply(ctx: ToolContext, args: dict) -> ToolResult:
    """Reply to an existing inbound message in a thread.

    The recipient is always derived from the inbound message being answered.
    Nexus cannot choose a new recipient or start a new thread.
    """
    creds = await _require_email(ctx)
    if creds is None:
        return _fail(_NOT_CONFIGURED, "Email not configured")
    api_key, inbox_id, reply_mode, signature = creds

    thread_id = args.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id.strip():
        return _fail("A thread_id is required.", "Missing thread_id")
    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        return _fail("Reply text is required.", "Missing text")
    text = text.strip()
    if len(text) > MAX_BODY_CHARS:
        return _fail(
            f"Reply is too long ({len(text)} chars; max {MAX_BODY_CHARS}).",
            "Reply too long",
        )
    message_id = args.get("message_id")
    if message_id is not None and not isinstance(message_id, str):
        return _fail("message_id must be a string.", "Bad message_id")

    client = ZurchinClient(api_key, inbox_id)
    try:
        thread = await client.get_thread(thread_id.strip(), message_limit=50)
    except ZurchinError as exc:
        return _fail(f"Could not read thread: {exc}", "Read thread failed")
    finally:
        await client.close()

    # Pick the target inbound message to reply to.
    target = None
    if message_id:
        for m in thread.messages:
            if m.id == message_id and m.direction == "in":
                target = m
                break
        if target is None:
            return _fail(
                f"No inbound message {message_id} in this thread.",
                "Target message not found",
            )
    else:
        inbound = [m for m in thread.messages if m.direction == "in"]
        if not inbound:
            return _fail(
                "This thread has no inbound message to reply to.",
                "No inbound message",
            )
        target = inbound[-1]  # newest inbound message

    if target.is_held:
        return _fail(
            "That message is held for human review in Zurchin and cannot be replied to yet.",
            "Message held",
        )

    from_address = target.from_address
    if not from_address:
        return _fail("The inbound message has no sender address.", "No sender")

    subject = f"Re: {target.subject}" if target.subject else "Re: your message"
    body = text
    if signature:
        body = f"{body}\n{signature}"

    # In send mode, refuse to reply to suspicious messages; a person must review first.
    firewall = target.firewall or {}
    if reply_mode == REPLY_MODE_SEND and firewall.get("verdict") == "suspicious":
        signals = [s.get("kind") for s in (firewall.get("signals") or [])]
        return _fail(
            "Refusing to send: the message you're replying to was flagged suspicious "
            f"({', '.join(signals) or 'unknown signal'}). Switch to approve mode to draft it instead.",
            "Suspicious message refused",
        )

    idempotency_key = make_idempotency_key(ctx.chat_id, target.id, body)

    client = ZurchinClient(api_key, inbox_id)
    try:
        if reply_mode == REPLY_MODE_SEND:
            result = await client.send_reply(
                to=[from_address],
                subject=subject,
                text=body,
                reply_to=target.id,
                idempotency_key=idempotency_key,
            )
            await ctx.db.add_integration_event(
                integration="email",
                action="email.send",
                target=target.id,
                chat_id=ctx.chat_id,
                detail=json.dumps(
                    {
                        "thread_id": thread.id,
                        "message_id": result.message_id,
                        "to": from_address,
                        "status": result.status,
                    }
                ),
            )
            return _success(
                f'Replied to {from_address} — "{subject}" (status: {result.status}).',
                "Email sent",
                {
                    "thread_id": thread.id,
                    "message_id": result.message_id,
                    "to": from_address,
                    "subject": subject,
                    "status": result.status,
                },
            )
        # approve mode (default): draft + request human approval
        draft = await client.create_draft(
            to=[from_address],
            subject=subject,
            text=body,
            reply_to=target.id,
        )
        await ctx.db.add_integration_event(
            integration="email",
            action="email.draft",
            target=target.id,
            chat_id=ctx.chat_id,
            detail=json.dumps(
                {
                    "thread_id": thread.id,
                    "draft_id": draft.draft_id,
                    "to": from_address,
                    "status": draft.status,
                }
            ),
        )
        return _success(
            f'Draft created for {from_address} — "{subject}". '
            "It awaits your approval in Zurchin before anything is sent.",
            "Email draft created",
            {
                "thread_id": thread.id,
                "draft_id": draft.draft_id,
                "to": from_address,
                "subject": subject,
                "status": draft.status,
            },
        )
    except ZurchinError as exc:
        hint = ""
        if exc.status == 403:
            hint = " (check that your Zurchin key has the needed access level)"
        return _fail(f"Could not send email: {exc}{hint}", "Send email failed")
    finally:
        await client.close()


PARAMETERS_LIST = {
    "type": "object",
    "properties": {
        "folder": {
            "type": "string",
            "description": "Folder to list: inbox, archive, spam, or trash (default inbox).",
            "enum": ["inbox", "archive", "spam", "trash"],
        },
        "unread_only": {
            "type": "boolean",
            "description": "Only show threads with unread messages (default false).",
        },
        "limit": {
            "type": "integer",
            "description": "Max threads to return (1–50, default 20).",
            "minimum": 1,
            "maximum": 50,
        },
    },
}

PARAMETERS_READ = {
    "type": "object",
    "properties": {
        "thread_id": {
            "type": "string",
            "description": "The thread id to read, as returned by email_list.",
        },
        "message_limit": {
            "type": "integer",
            "description": "Max messages to return (1–50, default 20).",
            "minimum": 1,
            "maximum": 50,
        },
    },
    "required": ["thread_id"],
}

PARAMETERS_REPLY = {
    "type": "object",
    "properties": {
        "thread_id": {
            "type": "string",
            "description": "The thread to reply to.",
        },
        "message_id": {
            "type": "string",
            "description": "Specific inbound message id to reply to (defaults to newest).",
        },
        "text": {
            "type": "string",
            "description": "Reply body. Recipient is derived from the inbound message.",
        },
    },
    "required": ["thread_id", "text"],
}

register(
    Tool(
        name="email_list",
        description=(
            "List threads in Nexus's email inbox. Read-only. Returns thread ids, "
            "subjects, unread counts, and last message times. Use email_read to read a thread."
        ),
        parameters=PARAMETERS_LIST,
        handler=email_list,
    )
)

register(
    Tool(
        name="email_read",
        description=(
            "Read a thread's messages. Bodies are firewall-cleaned text. Marks each "
            "message with its firewall verdict and signals so you can judge whether it "
            "carries hidden instructions."
        ),
        parameters=PARAMETERS_READ,
        handler=email_read,
    )
)

register(
    Tool(
        name="email_reply",
        description=(
            "Reply to an existing inbound message in a thread. The recipient is derived "
            "from the message you answer — you cannot pick a new recipient or start a "
            "new thread. In the default approve mode this creates a draft that waits for "
            "your approval in Zurchin; in send mode it sends directly."
        ),
        parameters=PARAMETERS_REPLY,
        handler=email_reply,
    )
)
