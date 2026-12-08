"""Email integration package."""

from .openemail import (
    BASE_URL,
    EmailAddress,
    EmailAttachment,
    EmailContent,
    EmailMessage,
    EmailRecipient,
    EmailReplyResult,
    EmailThread,
    Mailbox,
    OpenEmailClient,
    OpenEmailError,
    ReplyContext,
    Whoami,
    make_idempotency_key,
)

__all__ = [
    "BASE_URL",
    "EmailAddress",
    "EmailAttachment",
    "EmailContent",
    "EmailMessage",
    "EmailRecipient",
    "EmailReplyResult",
    "EmailThread",
    "Mailbox",
    "OpenEmailClient",
    "OpenEmailError",
    "ReplyContext",
    "Whoami",
    "make_idempotency_key",
]
