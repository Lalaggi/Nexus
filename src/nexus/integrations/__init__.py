"""Zurchin email integration package."""

from .zurchin import (
    BASE_URL,
    DraftResult,
    SendResult,
    ZurchinClient,
    ZurchinError,
    ZurchinInbox,
    ZurchinMessage,
    ZurchinThread,
    make_idempotency_key,
)

__all__ = [
    "BASE_URL",
    "DraftResult",
    "SendResult",
    "ZurchinClient",
    "ZurchinError",
    "ZurchinInbox",
    "ZurchinMessage",
    "ZurchinThread",
    "make_idempotency_key",
]
