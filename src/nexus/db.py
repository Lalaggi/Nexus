"""SQLite persistence. Small, single-user, and deliberately boring."""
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

import json
import re
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from .crypto import PREFIX, Cipher, get_cipher

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA secure_delete=ON;

CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT 'nemotron-3.5-super-vl',
    provider TEXT NOT NULL DEFAULT 'auto',
    active_leaf_version_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    reasoning_steps TEXT NOT NULL DEFAULT '',
    tool_events TEXT NOT NULL DEFAULT '[]',
    attachments TEXT NOT NULL DEFAULT '[]',
    questions TEXT NOT NULL DEFAULT '',
    answers TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model_label TEXT NOT NULL DEFAULT '',
    finish_reason TEXT NOT NULL DEFAULT '',
    truncated INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    active_version_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, seq);

CREATE TABLE IF NOT EXISTS message_versions (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    reasoning_steps TEXT NOT NULL DEFAULT '',
    tool_events TEXT NOT NULL DEFAULT '[]',
    attachments TEXT NOT NULL DEFAULT '[]',
    questions TEXT NOT NULL DEFAULT '',
    answers TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model_label TEXT NOT NULL DEFAULT '',
    finish_reason TEXT NOT NULL DEFAULT '',
    truncated INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'complete',
    source TEXT NOT NULL DEFAULT 'original',
    reply_to_version_id TEXT NOT NULL DEFAULT '',
    parent_version_id TEXT NOT NULL DEFAULT '',
    last_active_child_id TEXT NOT NULL DEFAULT '',
    depth INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_message_versions_number
    ON message_versions(message_id, version);
CREATE INDEX IF NOT EXISTS idx_message_versions_message
    ON message_versions(message_id);
-- idx_message_versions_parent / _slot_parent are created in _migrate_schema
-- after the columns exist: this script also runs against legacy databases
-- whose message_versions table predates parent_version_id.

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_chat ON tasks(chat_id, position);

CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    chat_id TEXT,
    filename TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT 'application/octet-stream',
    size INTEGER NOT NULL DEFAULT 0,
    text_excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_notes (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    value TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_notes_key ON user_notes(key);

CREATE TABLE IF NOT EXISTS custom_models (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    model_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_custom_models_model_id ON custom_models(model_id);

CREATE TABLE IF NOT EXISTS model_catalog (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    model_id TEXT NOT NULL,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    is_default INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'discovered',
    -- Which provider account (API key/connection) this model is bound to.
    -- Empty means "use the provider's default account".
    account_id TEXT NOT NULL DEFAULT '',
    -- Provider-reported metadata (context length, modalities, supported
    -- parameters, pricing, ...). Kept as JSON so provider additions do not
    -- require a schema change.
    metadata_json TEXT NOT NULL DEFAULT '{}',
    context_length INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(provider, model_id)
);
CREATE INDEX IF NOT EXISTS idx_model_catalog_provider ON model_catalog(provider);
CREATE INDEX IF NOT EXISTS idx_model_catalog_enabled ON model_catalog(enabled);
-- idx_model_catalog_account is created by _migrate_schema after the account_id
-- column is added to older databases.

-- A provider can have several independent API keys ("accounts"): for example
-- one confidential OpenRouter workspace with ZDR enforced and another, non-ZDR
-- account used only for models that reject ZDR. Each model may be bound to a
-- specific account so narration never silently crosses a privacy boundary.
CREATE TABLE IF NOT EXISTS provider_accounts (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    label TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',
    base_url TEXT NOT NULL DEFAULT '',
    -- Provider-specific options (OpenRouter routing, ZDR, headers, ...).
    options_json TEXT NOT NULL DEFAULT '{}',
    is_default INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(provider, label)
);
-- idx_provider_accounts indexes are created by _migrate_schema after columns
-- are present on older databases.

CREATE TABLE IF NOT EXISTS integration_events (
    id TEXT PRIMARY KEY,
    integration TEXT NOT NULL,
    action TEXT NOT NULL,
    chat_id TEXT,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_integration_events_created ON integration_events(created_at);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str = "") -> str:
    return prefix + secrets.token_urlsafe(9).replace("-", "").replace("_", "")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


NOTE_KEY_MAX = 60
NOTE_VALUE_MAX = 1000
NOTE_KEY_PATTERN = re.compile(r"[a-z0-9_-]+")


class Database:
    def __init__(self, path: Path, cipher: Cipher | None = None):
        self.path = path
        self.cipher = cipher or get_cipher()
        self._conn: aiosqlite.Connection | None = None

    def _encrypt(self, value: str | None) -> str:
        return self.cipher.encrypt(value)

    def _decrypt(self, value: str | None) -> str:
        return self.cipher.decrypt(value)

    async def connect(self) -> None:
        if self._conn is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.path)
        conn.row_factory = aiosqlite.Row
        await conn.executescript(SCHEMA)
        # Forward-only migrations for databases created by older versions.
        # Column-dependent indexes must be created here, not in SCHEMA: the
        # table may already exist without the new column.
        await self._migrate_schema(conn)
        await conn.commit()
        self._conn = conn
        await self._migrate_message_versions()
        await self._backfill_tree_pointers()
        await self._migrate_message_provenance()
        await self._migrate_interrupted_runs()
        await self._encrypt_plaintext()
        await self._migrate_provider_accounts()
        await self._migrate_email_settings()
        await self._seed_model_catalog()

    async def _migrate_schema(self, conn: aiosqlite.Connection) -> None:
        """Bring an older database up to the current column layout.

        ``CREATE TABLE IF NOT EXISTS`` in :data:`SCHEMA` does not add columns to
        an existing table. Every field added after the first release is listed
        here; indexes that reference those fields are created only after the
        columns exist.
        """
        await self._ensure_columns(
            conn,
            "chats",
            {
                # The tip of the currently visible branch (a message_versions id).
                "active_leaf_version_id": "TEXT NOT NULL DEFAULT ''",
            },
        )
        await self._ensure_columns(
            conn,
            "messages",
            {
                # How long a turn took on the timeline.
                "duration_ms": "INTEGER NOT NULL DEFAULT 0",
                # Which version of an edited message is active.
                "active_version_id": "TEXT NOT NULL DEFAULT ''",
                # Per-step reasoning records (scalar field + verbatim provider
                # reasoning_details), encrypted like the other sensitive fields.
                "reasoning_steps": "TEXT NOT NULL DEFAULT ''",
                # Which model/provider produced the reply, and whether it was
                # cut off by the provider's output limit.
                "model": "TEXT NOT NULL DEFAULT ''",
                "provider": "TEXT NOT NULL DEFAULT ''",
                "model_label": "TEXT NOT NULL DEFAULT ''",
                "finish_reason": "TEXT NOT NULL DEFAULT ''",
                "truncated": "INTEGER NOT NULL DEFAULT 0",
                # Clarifying-question set asked by an assistant reply, and the
                # structured answers carried by the user reply that answered
                # it. Both are JSON, encrypted like the other sensitive fields.
                "questions": "TEXT NOT NULL DEFAULT ''",
                "answers": "TEXT NOT NULL DEFAULT ''",
            },
        )
        await self._ensure_columns(
            conn,
            "message_versions",
            {
                "reasoning_steps": "TEXT NOT NULL DEFAULT ''",
                "questions": "TEXT NOT NULL DEFAULT ''",
                "answers": "TEXT NOT NULL DEFAULT ''",
                "model": "TEXT NOT NULL DEFAULT ''",
                "provider": "TEXT NOT NULL DEFAULT ''",
                "model_label": "TEXT NOT NULL DEFAULT ''",
                "finish_reason": "TEXT NOT NULL DEFAULT ''",
                "truncated": "INTEGER NOT NULL DEFAULT 0",
                # Tree edges: the version this one follows, and the child
                # branch the user last visited below this version.
                "parent_version_id": "TEXT NOT NULL DEFAULT ''",
                "last_active_child_id": "TEXT NOT NULL DEFAULT ''",
                "depth": "INTEGER NOT NULL DEFAULT 0",
            },
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_message_versions_parent "
            "ON message_versions(parent_version_id, created_at)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_message_versions_slot_parent "
            "ON message_versions(message_id, parent_version_id)"
        )
        await self._ensure_columns(
            conn,
            "model_catalog",
            {
                "account_id": "TEXT NOT NULL DEFAULT ''",
                "metadata_json": "TEXT NOT NULL DEFAULT '{}'",
                "context_length": "INTEGER NOT NULL DEFAULT 0",
            },
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_model_catalog_account ON model_catalog(account_id)"
        )
        # provider_accounts was introduced with the multi-key feature. The
        # table is created by SCHEMA, but a development build may predate some
        # of its columns; add them before creating its indexes.
        await self._ensure_columns(
            conn,
            "provider_accounts",
            {
                "base_url": "TEXT NOT NULL DEFAULT ''",
                "options_json": "TEXT NOT NULL DEFAULT '{}'",
                "is_default": "INTEGER NOT NULL DEFAULT 0",
                "enabled": "INTEGER NOT NULL DEFAULT 1",
            },
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_provider_accounts_provider "
            "ON provider_accounts(provider)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_provider_accounts_default "
            "ON provider_accounts(provider, is_default)"
        )

    @staticmethod
    async def _ensure_columns(
        conn: aiosqlite.Connection, table: str, columns: dict[str, str]
    ) -> None:
        cursor = await conn.execute(f"PRAGMA table_info({table})")  # noqa: S608 - fixed table
        existing = {row[1] for row in await cursor.fetchall()}
        await cursor.close()
        for name, ddl in columns.items():
            if name not in existing:
                await conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"  # noqa: S608 - fixed identifiers
                )

    async def _migrate_message_provenance(self) -> None:
        """Fill model/provider on pre-provenance assistant messages.

        Older rows did not record which model answered. The chat's stored pair
        is the best available approximation, but only when the provider was
        explicit; ``auto`` rows stay blank rather than claiming a provider that
        may not have been used.
        """
        rows = await self._fetchall(
            """
            SELECT m.id AS id, c.model AS model, c.provider AS provider
            FROM messages m
            JOIN chats c ON c.id = m.chat_id
            WHERE m.role = 'assistant'
              AND c.provider IN ('nim', 'openrouter')
              AND (m.model = '' OR m.provider = '')
            """
        )
        for row in rows:
            await self.conn.execute(
                "UPDATE messages SET model = ?, provider = ?"
                " WHERE id = ? AND (model = '' OR provider = '')",
                (row["model"], row["provider"], row["id"]),
            )
        await self.conn.execute(
            """
            UPDATE message_versions
               SET model = (SELECT m.model FROM messages m WHERE m.id = message_versions.message_id),
                   provider = (SELECT m.provider FROM messages m WHERE m.id = message_versions.message_id)
             WHERE model = ''
               AND EXISTS (
                   SELECT 1 FROM messages m
                   WHERE m.id = message_versions.message_id AND m.model != ''
               )
            """
        )
        await self.conn.commit()

    async def _migrate_interrupted_runs(self) -> None:
        """Mark turns that were mid-stream when the process died.

        Runs are backend-owned but their event log lives in memory.  A restart
        cannot resume generation, so the partial reply becomes an explicit
        ``interrupted`` version that the UI can continue or regenerate.
        """
        await self.conn.execute(
            "UPDATE message_versions SET status = 'interrupted' WHERE status = 'streaming'"
        )
        await self.conn.commit()

    async def _seed_model_catalog(self) -> None:
        """Seed the model catalog with sensible defaults when empty.

        Nemotron 3.5 Super VL is enabled and set as default by default on both
        NIM and OpenRouter so a fresh instance has a working model out of the
        box without any sync step.
        """
        count = await self._fetchone("SELECT COUNT(*) AS n FROM model_catalog")
        if count and count["n"] > 0:
            return
        stamp = now()
        entries = [
            (
                new_id("mc"),
                "nim",
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "Nemotron 3.5 Super VL",
                1,
                1,
                "default",
                stamp,
                stamp,
            ),
            (
                new_id("mc"),
                "openrouter",
                "nvidia/nemotron-3.5-super-vl:free",
                "Nemotron 3.5 Super VL (free)",
                1,
                0,
                "default",
                stamp,
                stamp,
            ),
        ]
        await self.conn.executemany(
            """INSERT INTO model_catalog
               (id, provider, model_id, name, enabled, is_default, source, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            entries,
        )
        await self.conn.commit()

    async def _migrate_provider_accounts(self) -> None:
        """Move the old single-key settings into the account table.

        Older installs stored one ``nim_api_key``/``openrouter_api_key`` setting
        per provider. The account table is now the source of truth, so each
        provider's existing key becomes its first, default account. The legacy
        setting is removed after copying so deleting all accounts cannot
        silently resurrect an old key. Environment keys are left as a fallback
        and are not copied, so they stay visible as read-only accounts until a
        stored account exists.
        """
        from .config import CONFIG

        legacy = (
            ("nim", "nim_api_key", "NVIDIA NIM", CONFIG.nim_base_url),
            (
                "openrouter",
                "openrouter_api_key",
                "OpenRouter",
                CONFIG.openrouter_base_url,
            ),
        )
        for provider, setting_key, label, base_url in legacy:
            count = await self._fetchone(
                "SELECT COUNT(*) AS n FROM provider_accounts WHERE provider = ?",
                (provider,),
            )
            if count and count["n"] > 0:
                continue
            stored = await self.get_setting(setting_key, "")
            key = (stored or "").strip()
            if not key:
                continue
            stamp = now()
            await self.conn.execute(
                """INSERT INTO provider_accounts
                   (id, provider, label, api_key, base_url, options_json,
                    is_default, enabled, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    new_id("pa"),
                    provider,
                    label,
                    self._encrypt(key),
                    (base_url or "").strip().rstrip("/"),
                    self._encrypt("{}"),
                    1,
                    1,
                    stamp,
                    stamp,
                ),
            )
            # The account is now authoritative; keep the old setting from
            # reappearing as a synthetic account after a user deletes it.
            await self.conn.execute("DELETE FROM settings WHERE key = ?", (setting_key,))
        await self.conn.commit()

    async def _migrate_email_settings(self) -> None:
        """Drop legacy Zurchin-only settings now that email uses OpenEmail.

        ``email_api_key`` is shared (it is now the OpenEmail app password) and
        ``email_address``/``email_signature`` are still used, so they are left
        untouched. Only Zurchin-specific fields are removed, and a stale
        ``email_provider = zurchin`` is dropped since the snapshot hardcodes
        ``openemail``.
        """
        for key in ("email_inbox_id", "email_reply_mode"):
            await self.delete_setting(key)
        row = await self._fetchone(
            "SELECT value FROM settings WHERE key = ?", ("email_provider",)
        )
        if row and self._decrypt(row["value"]) == "zurchin":
            await self.delete_setting("email_provider")

    async def _migrate_message_versions(self) -> None:
        """Give every pre-versioning message a first version and reply links.

        This is idempotent: messages that already point at an active version are
        skipped, and empty reply links are only filled once a preceding user
        version exists.
        """
        rows = await self._fetchall(
            "SELECT * FROM messages WHERE active_version_id IS NULL OR active_version_id = ''"
            " ORDER BY chat_id ASC, seq ASC"
        )
        for row in rows:
            version_id = new_id("v")
            await self.conn.execute(
                """INSERT INTO message_versions
                   (id,message_id,version,content,reasoning,reasoning_steps,tool_events,attachments,
                    duration_ms,status,source,reply_to_version_id,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    version_id,
                    row["id"],
                    1,
                    row.get("content") or "",
                    row.get("reasoning") or "",
                    row.get("reasoning_steps") or "",
                    row.get("tool_events") or "[]",
                    row.get("attachments") or "[]",
                    row.get("duration_ms") or 0,
                    "complete",
                    "original",
                    "",
                    row.get("created_at") or now(),
                ),
            )
            await self.conn.execute(
                "UPDATE messages SET active_version_id = ? WHERE id = ?",
                (version_id, row["id"]),
            )

        # Link an assistant's original version to the user version it answered
        # so switching either side of an edited turn moves both sides together.
        messages = await self._fetchall(
            "SELECT id, chat_id, role, seq, active_version_id FROM messages"
            " ORDER BY chat_id ASC, seq ASC"
        )
        previous_user: dict[str, dict] = {}
        for row in messages:
            if row["role"] == "user":
                previous_user[row["chat_id"]] = row
                continue
            if row["role"] != "assistant":
                continue
            user_row = previous_user.get(row["chat_id"])
            if not user_row or not user_row.get("active_version_id"):
                continue
            await self.conn.execute(
                """UPDATE message_versions SET reply_to_version_id = ?
                   WHERE message_id = ? AND reply_to_version_id = ''""",
                (user_row["active_version_id"], row["id"]),
            )
        await self.conn.commit()

    async def _backfill_tree_pointers(self) -> None:
        """Populate parent/depth/leaf pointers from the linear transcript.

        Runs once (guarded by a setting). The *spine* of each chat is the set
        of versions its slots currently point at, in ``seq`` order; spine
        parents chain slot-to-slot. Inactive versions attach as siblings of
        the spine node in their slot: assistant versions keep their recorded
        ``reply_to_version_id`` parent, user versions take the preceding
        slot's assistant version that most plausibly preceded them. Inactive
        branches therefore keep sharing the spine downstream, exactly as the
        old linear model behaved; branches created after this migration get
        exact parents.
        """
        # Presence of the row is enough (its value is encrypted); reading it
        # through get_setting() would make a wrong-key connect fail here
        # instead of at the first real decrypt, as before.
        flag = await self._fetchone(
            "SELECT value FROM settings WHERE key = 'tree_backfill_v1'"
        )
        if flag is not None:
            return
        slots = await self._fetchall(
            "SELECT id, chat_id, role, seq, active_version_id FROM messages"
            " ORDER BY chat_id ASC, seq ASC, id ASC"
        )
        if slots:
            version_rows = await self._fetchall(
                "SELECT id, message_id, version, reply_to_version_id, created_at"
                " FROM message_versions"
            )
        else:
            version_rows = []
        versions_by_slot: dict[str, list[dict]] = {}
        version_by_id: dict[str, dict] = {}
        for row in version_rows:
            versions_by_slot.setdefault(row["message_id"], []).append(row)
            version_by_id[row["id"]] = row
        slots_by_chat: dict[str, list[dict]] = {}
        for slot in slots:
            slots_by_chat.setdefault(slot["chat_id"], []).append(slot)

        parent_of: dict[str, str] = {}
        for chat_id, chat_slots in slots_by_chat.items():
            spine: list[dict] = []
            for slot in chat_slots:
                slot_versions = sorted(
                    versions_by_slot.get(slot["id"], []),
                    key=lambda v: (v["created_at"] or "", v["version"] or 0),
                )
                if not slot_versions:
                    continue
                active = next(
                    (v for v in slot_versions if v["id"] == (slot.get("active_version_id") or "")),
                    slot_versions[-1],
                )
                spine.append(active)
            spine_ids = {node["id"] for node in spine}
            for index, node in enumerate(spine):
                parent_of[node["id"]] = spine[index - 1]["id"] if index else ""
            for slot_index, slot in enumerate(chat_slots):
                slot_versions = versions_by_slot.get(slot["id"], [])
                for node in slot_versions:
                    if node["id"] in spine_ids:
                        continue
                    if slot["role"] == "assistant":
                        reply_to = node.get("reply_to_version_id") or ""
                        if reply_to in version_by_id:
                            parent_of[node["id"]] = reply_to
                        elif slot_index:
                            prev_spine = spine[slot_index - 1] if slot_index - 1 < len(spine) else None
                            parent_of[node["id"]] = prev_spine["id"] if prev_spine else ""
                        else:
                            parent_of[node["id"]] = ""
                    elif slot_index == 0:
                        parent_of[node["id"]] = ""
                    else:
                        prev_slot = chat_slots[slot_index - 1]
                        candidates = sorted(
                            versions_by_slot.get(prev_slot["id"], []),
                            key=lambda v: (v["created_at"] or "", v["version"] or 0),
                        )
                        chosen = None
                        for candidate in candidates:
                            if (candidate["created_at"] or "") <= (node["created_at"] or ""):
                                chosen = candidate
                        if chosen is None and candidates:
                            chosen = candidates[-1]
                        parent_of[node["id"]] = chosen["id"] if chosen else ""

        depth_cache: dict[str, int] = {}

        def depth_of(node_id: str, seen: frozenset[str] = frozenset()) -> int:
            if node_id in depth_cache:
                return depth_cache[node_id]
            if node_id in seen or node_id not in parent_of:
                return 0
            parent = parent_of.get(node_id, "")
            depth = depth_of(parent, seen | {node_id}) + 1 if parent else 0
            depth_cache[node_id] = depth
            return depth

        for node_id, parent in parent_of.items():
            await self.conn.execute(
                "UPDATE message_versions SET parent_version_id = ?, depth = ? WHERE id = ?",
                (parent, depth_of(node_id), node_id),
            )
        for chat_id, chat_slots in slots_by_chat.items():
            slot_versions_all = [
                v for slot in chat_slots for v in versions_by_slot.get(slot["id"], [])
            ]
            if not slot_versions_all:
                continue
            spine_leaf = None
            for slot in reversed(chat_slots):
                active_id = slot.get("active_version_id") or ""
                if active_id in version_by_id:
                    spine_leaf = active_id
                    break
            if spine_leaf is None:
                spine_leaf = max(
                    slot_versions_all,
                    key=lambda v: (v["created_at"] or "", v["version"] or 0),
                )["id"]
            await self.conn.execute(
                "UPDATE chats SET active_leaf_version_id = ? WHERE id = ?",
                (spine_leaf, chat_id),
            )
            # Seed last-active-child along the spine so branch switching has
            # somewhere to land at every level from the start.
            chain: list[str] = []
            cursor = spine_leaf
            seen_chain: set[str] = set()
            while cursor and cursor not in seen_chain:
                seen_chain.add(cursor)
                chain.append(cursor)
                cursor = parent_of.get(cursor, "")
            for index in range(len(chain) - 1, 0, -1):
                await self.conn.execute(
                    "UPDATE message_versions SET last_active_child_id = ? WHERE id = ?",
                    (chain[index - 1], chain[index]),
                )
        await self.set_setting("tree_backfill_v1", "done")

    async def _encrypt_plaintext(self) -> None:
        """Encrypt values written by versions that predate at-rest encryption.

        This is intentionally idempotent: already-encrypted values carry a
        prefix and are left alone, so it is safe to run on every startup.
        """
        targets = {
            "chats": ("title", "goal"),
            "messages": (
                "content",
                "reasoning",
                "reasoning_steps",
                "tool_events",
                "attachments",
                "questions",
                "answers",
            ),
            "message_versions": (
                "content",
                "reasoning",
                "reasoning_steps",
                "tool_events",
                "attachments",
                "questions",
                "answers",
            ),
            "tasks": ("title", "detail"),
            "uploads": ("filename", "text_excerpt"),
            "settings": ("value",),
            "user_notes": ("value",),
            "provider_accounts": ("api_key", "options_json"),
        }
        marker = f"{PREFIX}%"
        changed = 0
        for table, columns in targets.items():
            for column in columns:
                rows = await self._fetchall(
                    f"SELECT rowid, {column} AS value FROM {table} "  # noqa: S608 - fixed identifiers
                    f"WHERE {column} IS NOT NULL AND {column} != '' AND {column} NOT LIKE ?",
                    (marker,),
                )
                for row in rows:
                    await self.conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE rowid = ?",  # noqa: S608
                        (self._encrypt(row["value"]), row["rowid"]),
                    )
                    changed += 1
        await self.conn.commit()
        if changed:
            # Updating a row does not necessarily erase the old plaintext from
            # SQLite's free pages or WAL. Rebuild the file so a copied database
            # cannot still contain the pre-encryption values.
            await self._checkpoint()
            cursor = await self.conn.execute("VACUUM")
            await cursor.close()
            await self._checkpoint()

    async def _checkpoint(self) -> None:
        cursor = await self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        await cursor.fetchall()
        await cursor.close()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("database is not connected")
        return self._conn

    async def _fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        cursor = await self.conn.execute(sql, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return [dict(r) for r in rows]

    async def _fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        cursor = await self.conn.execute(sql, params)
        row = await cursor.fetchone()
        await cursor.close()
        return dict(row) if row else None

    # ------------------------------------------------------------------ chats
    async def list_chats(self) -> list[dict]:
        rows = await self._fetchall(
            """
            SELECT c.*,
                   (SELECT COUNT(*) FROM messages m WHERE m.chat_id = c.id) AS message_count
            FROM chats c
            ORDER BY c.updated_at DESC
            """
        )
        # Sidebar previews follow the active branch: walk each chat's leaf
        # pointer up to its newest user node on that path.
        node_rows = await self._fetchall(
            "SELECT v.id, v.parent_version_id, v.content, m.chat_id, m.role"
            " FROM message_versions v JOIN messages m ON m.id = v.message_id"
        )
        nodes_by_id = {row["id"]: row for row in node_rows}
        for row in rows:
            preview = ""
            path_len = 0
            cursor = row.get("active_leaf_version_id") or ""
            seen: set[str] = set()
            while cursor and cursor in nodes_by_id and cursor not in seen:
                seen.add(cursor)
                path_len += 1
                node = nodes_by_id[cursor]
                if node["role"] == "user" and not preview:
                    preview = self._decrypt(node.get("content"))
                cursor = node.get("parent_version_id") or ""
            if path_len:
                row["message_count"] = path_len
            row["preview"] = preview.strip().replace("\n", " ")[:120]
            row["title"] = self._decrypt(row.get("title"))
            row["goal"] = self._decrypt(row.get("goal"))
        return rows

    async def create_chat(
        self,
        title: str,
        goal: str = "",
        model: str = "nemotron-3.5-super-vl",
        provider: str = "auto",
    ) -> dict:
        chat_id = new_id("c")
        stamp = now()
        await self.conn.execute(
            "INSERT INTO chats (id,title,goal,model,provider,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
            (chat_id, self._encrypt(title), self._encrypt(goal), model, provider, stamp, stamp),
        )
        await self.conn.commit()
        return await self.get_chat(chat_id)  # type: ignore[return-value]

    async def get_chat(self, chat_id: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM chats WHERE id = ?", (chat_id,))
        if row is not None:
            row["title"] = self._decrypt(row.get("title"))
            row["goal"] = self._decrypt(row.get("goal"))
        return row

    async def update_chat(self, chat_id: str, **fields: Any) -> None:
        allowed = {"title", "goal", "model", "provider"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return
        for key in ("title", "goal"):
            if key in updates:
                updates[key] = self._encrypt(updates[key])
        updates["updated_at"] = now()
        clause = ", ".join(f"{k} = ?" for k in updates)
        await self.conn.execute(
            f"UPDATE chats SET {clause} WHERE id = ?",  # noqa: S608 - keys are whitelisted
            (*updates.values(), chat_id),
        )
        await self.conn.commit()

    async def touch_chat(self, chat_id: str) -> None:
        await self.conn.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (now(), chat_id))
        await self.conn.commit()

    async def delete_chat(self, chat_id: str) -> None:
        # Explicitly remove child rows instead of relying solely on ON DELETE
        # CASCADE, so the chat is fully removed even if FK enforcement is off.
        await self.conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        await self.conn.execute("DELETE FROM tasks WHERE chat_id = ?", (chat_id,))
        await self.conn.execute("DELETE FROM uploads WHERE chat_id = ?", (chat_id,))
        await self.conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        await self.conn.commit()

    # --------------------------------------------------------------- messages
    def _decrypt_message(self, row: dict | None) -> dict | None:
        if row is not None:
            row["content"] = self._decrypt(row.get("content"))
            row["reasoning"] = self._decrypt(row.get("reasoning"))
            if "reasoning_steps" in row:
                row["reasoning_steps"] = _loads(self._decrypt(row.get("reasoning_steps")), [])
            row["tool_events"] = _loads(self._decrypt(row.get("tool_events")), [])
            row["attachments"] = _loads(self._decrypt(row.get("attachments")), [])
            row["questions"] = _loads(self._decrypt(row.get("questions")), None)
            row["answers"] = _loads(self._decrypt(row.get("answers")), None)
            row["truncated"] = bool(row.get("truncated") or 0)
            row.setdefault("versions", [])
            row.setdefault("active_version_id", "")
        return row

    def _decrypt_version(self, row: dict | None) -> dict | None:
        if row is not None:
            row["content"] = self._decrypt(row.get("content"))
            row["reasoning"] = self._decrypt(row.get("reasoning"))
            if "reasoning_steps" in row:
                row["reasoning_steps"] = _loads(self._decrypt(row.get("reasoning_steps")), [])
            row["tool_events"] = _loads(self._decrypt(row.get("tool_events")), [])
            row["attachments"] = _loads(self._decrypt(row.get("attachments")), [])
            row["questions"] = _loads(self._decrypt(row.get("questions")), None)
            row["answers"] = _loads(self._decrypt(row.get("answers")), None)
            row["truncated"] = bool(row.get("truncated") or 0)
        return row

    async def _versions_for(self, message_ids: list[str]) -> dict[str, list[dict]]:
        if not message_ids:
            return {}
        placeholders = ",".join("?" for _ in message_ids)
        rows = await self._fetchall(
            f"SELECT * FROM message_versions WHERE message_id IN ({placeholders})"
            " ORDER BY message_id ASC, version ASC",  # noqa: S608 - placeholders only
            tuple(message_ids),
        )
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            version = self._decrypt_version(row)
            if version is not None:
                grouped.setdefault(version["message_id"], []).append(version)
        return grouped

    async def list_messages(self, chat_id: str) -> list[dict]:
        rows = await self._fetchall(
            "SELECT * FROM messages WHERE chat_id = ? ORDER BY seq ASC", (chat_id,)
        )
        return await self._hydrate_messages(rows)

    async def list_message_page(
        self, chat_id: str, limit: int, before: tuple[int, str] | None = None
    ) -> tuple[list[dict], bool]:
        """Read one page in chronological order, plus whether older rows exist."""
        # Use the message ID to break ties: seq isn't unique when two writers
        # read the same MAX(seq). A cursor also works if that row is later deleted.
        if before is None:
            rows = await self._fetchall(
                "SELECT * FROM messages WHERE chat_id = ? ORDER BY seq DESC, id DESC LIMIT ?",
                (chat_id, limit + 1),
            )
        else:
            rows = await self._fetchall(
                "SELECT * FROM messages WHERE chat_id = ? AND (seq, id) < (?, ?)"
                " ORDER BY seq DESC, id DESC LIMIT ?",
                (chat_id, *before, limit + 1),
            )
        return await self._hydrate_messages(rows[:limit][::-1]), len(rows) > limit

    async def _hydrate_messages(self, rows: list[dict]) -> list[dict]:
        for row in rows:
            self._decrypt_message(row)
        versions = await self._versions_for([row["id"] for row in rows])
        for row in rows:
            self._attach_versions(row, versions.get(row["id"], []))
        return rows

    @staticmethod
    def _attach_versions(row: dict, versions: list[dict]) -> None:
        """Attach versions and expose the active version's status on the message."""
        row["versions"] = versions
        active_id = row.get("active_version_id") or ""
        active = next((version for version in versions if version.get("id") == active_id), None)
        row["status"] = (active or {}).get("status") or "complete"

    async def get_message(self, message_id: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM messages WHERE id = ?", (message_id,))
        if row is None:
            return None
        self._decrypt_message(row)
        versions = await self._versions_for([message_id])
        self._attach_versions(row, versions.get(message_id, []))
        return row

    async def add_message(
        self,
        chat_id: str,
        role: str,
        content: str = "",
        reasoning: str = "",
        reasoning_steps: list[dict] | None = None,
        tool_events: list[dict] | None = None,
        attachments: list[dict] | None = None,
        source: str = "original",
        reply_to_version_id: str = "",
        status: str = "complete",
        model: str = "",
        provider: str = "",
        model_label: str = "",
        parent_version_id: str | None = None,
        questions: dict | None = None,
        answers: list | None = None,
    ) -> dict:
        # Tree parent: explicit > the user version this replies to > the
        # chat's current leaf > root. New nodes become the leaf (callers add
        # turns in order; branch creation uses the dedicated helpers below).
        if parent_version_id is None:
            if reply_to_version_id:
                parent_version_id = reply_to_version_id
            else:
                chat_row = await self._fetchone(
                    "SELECT active_leaf_version_id FROM chats WHERE id = ?", (chat_id,)
                )
                parent_version_id = (chat_row or {}).get("active_leaf_version_id") or ""
        depth = 0
        if parent_version_id:
            parent_row = await self._fetchone(
                "SELECT depth FROM message_versions WHERE id = ?", (parent_version_id,)
            )
            depth = int((parent_row or {}).get("depth") or 0) + 1
        row = await self._fetchone(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM messages WHERE chat_id = ?", (chat_id,)
        )
        seq = int(row["next"] if row else 1)
        message_id = new_id("m")
        version_id = new_id("v")
        stamp = now()
        if source not in {"original", "edit", "regenerate", "draft"}:
            source = "original"
        if status not in {"complete", "streaming", "error", "interrupted", "awaiting_user"}:
            status = "complete"
        encrypted_questions = self._encrypt(_json(questions) if questions else "")
        encrypted_answers = self._encrypt(_json(answers) if answers else "")
        await self.conn.execute(
            """INSERT INTO messages
               (id,chat_id,role,content,reasoning,reasoning_steps,tool_events,attachments,
                questions,answers,duration_ms,model,provider,model_label,seq,created_at,
                active_version_id)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                message_id,
                chat_id,
                role,
                self._encrypt(content),
                self._encrypt(reasoning),
                self._encrypt(_json(reasoning_steps or [])),
                self._encrypt(_json(tool_events or [])),
                self._encrypt(_json(attachments or [])),
                encrypted_questions,
                encrypted_answers,
                0,
                model,
                provider,
                model_label,
                seq,
                stamp,
                version_id,
            ),
        )
        await self.conn.execute(
            """INSERT INTO message_versions
               (id,message_id,version,content,reasoning,reasoning_steps,tool_events,attachments,
                questions,answers,duration_ms,model,provider,model_label,status,source,
                reply_to_version_id,parent_version_id,depth,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                version_id,
                message_id,
                1,
                self._encrypt(content),
                self._encrypt(reasoning),
                self._encrypt(_json(reasoning_steps or [])),
                self._encrypt(_json(tool_events or [])),
                self._encrypt(_json(attachments or [])),
                encrypted_questions,
                encrypted_answers,
                0,
                model,
                provider,
                model_label,
                status,
                source,
                reply_to_version_id,
                parent_version_id,
                depth,
                stamp,
            ),
        )
        await self.conn.commit()
        await self._move_leaf(chat_id, version_id)
        await self.touch_chat(chat_id)
        return await self.get_message(message_id)  # type: ignore[return-value]

    async def update_message(
        self,
        message_id: str,
        content: str,
        reasoning: str = "",
        tool_events: list[dict] | None = None,
        duration_ms: int = 0,
        *,
        model: str | None = None,
        provider: str | None = None,
        model_label: str | None = None,
        finish_reason: str | None = None,
        truncated: bool | None = None,
        status: str = "complete",
        version_id: str | None = None,
        reasoning_steps: list[dict] | None = None,
        questions: dict | None = None,
    ) -> None:
        """Write the finished turn into the message's active version.

        ``reasoning_steps=None`` and ``questions=None`` leave the stored
        values untouched; pass a value to replace them.
        """
        if status not in {"complete", "streaming", "error", "interrupted", "awaiting_user"}:
            status = "complete"
        if version_id is None:
            row = await self._fetchone(
                "SELECT active_version_id FROM messages WHERE id = ?", (message_id,)
            )
            version_id = (row or {}).get("active_version_id") or ""
        encrypted_content = self._encrypt(content)
        encrypted_reasoning = self._encrypt(reasoning)
        encrypted_tools = self._encrypt(_json(tool_events or []))

        extra: list[str] = []
        extra_values: list[Any] = []
        if model is not None:
            extra.append("model = ?")
            extra_values.append(model)
        if provider is not None:
            extra.append("provider = ?")
            extra_values.append(provider)
        if model_label is not None:
            extra.append("model_label = ?")
            extra_values.append(model_label)
        if finish_reason is not None:
            extra.append("finish_reason = ?")
            extra_values.append(finish_reason)
        if truncated is not None:
            extra.append("truncated = ?")
            extra_values.append(1 if truncated else 0)
        if reasoning_steps is not None:
            extra.append("reasoning_steps = ?")
            extra_values.append(self._encrypt(_json(reasoning_steps)))
        if questions is not None:
            extra.append("questions = ?")
            extra_values.append(self._encrypt(_json(questions)))
        extra_sql = (", " + ", ".join(extra)) if extra else ""

        if version_id:
            await self.conn.execute(
                f"""UPDATE message_versions
                   SET content = ?, reasoning = ?, tool_events = ?, duration_ms = ?,
                       status = ?{extra_sql}
                   WHERE id = ?""",  # noqa: S608 - fixed fragments only
                (
                    encrypted_content,
                    encrypted_reasoning,
                    encrypted_tools,
                    duration_ms,
                    status,
                    *extra_values,
                    version_id,
                ),
            )
        await self.conn.execute(
            f"""UPDATE messages
               SET content = ?, reasoning = ?, tool_events = ?, duration_ms = ?{extra_sql}
               WHERE id = ?""",  # noqa: S608 - fixed fragments only
            (
                encrypted_content,
                encrypted_reasoning,
                encrypted_tools,
                duration_ms,
                *extra_values,
                message_id,
            ),
        )
        await self.conn.commit()

    async def save_message_progress(
        self,
        message_id: str,
        content: str,
        reasoning: str = "",
        tool_events: list[dict] | None = None,
        *,
        duration_ms: int = 0,
        version_id: str | None = None,
        reasoning_steps: list[dict] | None = None,
    ) -> None:
        """Persist a streaming turn without marking it complete.

        The active version stays ``streaming`` so a backend restart can turn it
        into an ``interrupted`` reply instead of leaving a blank message.
        ``reasoning_steps=None`` leaves the stored steps untouched.
        """
        if version_id is None:
            row = await self._fetchone(
                "SELECT active_version_id FROM messages WHERE id = ?", (message_id,)
            )
            version_id = (row or {}).get("active_version_id") or ""
        encrypted_content = self._encrypt(content)
        encrypted_reasoning = self._encrypt(reasoning)
        encrypted_tools = self._encrypt(_json(tool_events or []))
        steps_sql = ", reasoning_steps = ?" if reasoning_steps is not None else ""
        steps_value = (self._encrypt(_json(reasoning_steps)),) if reasoning_steps is not None else ()
        await self.conn.execute(
            f"""UPDATE messages
               SET content = ?, reasoning = ?, tool_events = ?, duration_ms = ?{steps_sql}
               WHERE id = ?""",  # noqa: S608 - fixed fragment only
            (
                encrypted_content,
                encrypted_reasoning,
                encrypted_tools,
                duration_ms,
                *steps_value,
                message_id,
            ),
        )
        if version_id:
            await self.conn.execute(
                f"""UPDATE message_versions
                   SET content = ?, reasoning = ?, tool_events = ?, duration_ms = ?,
                       status = 'streaming'{steps_sql}
                   WHERE id = ?""",  # noqa: S608 - fixed fragment only
                (
                    encrypted_content,
                    encrypted_reasoning,
                    encrypted_tools,
                    duration_ms,
                    *steps_value,
                    version_id,
                ),
            )
        await self.conn.commit()

    async def set_message_status(
        self, message_id: str, status: str, version_id: str | None = None
    ) -> None:
        """Update only the active version's status."""
        if status not in {"complete", "streaming", "error", "interrupted", "awaiting_user"}:
            return
        if version_id is None:
            row = await self._fetchone(
                "SELECT active_version_id FROM messages WHERE id = ?", (message_id,)
            )
            version_id = (row or {}).get("active_version_id") or ""
        if version_id:
            await self.conn.execute(
                "UPDATE message_versions SET status = ? WHERE id = ?",
                (status, version_id),
            )
            await self.conn.commit()

    async def set_node_status(self, version_id: str, status: str) -> None:
        """Update one tree node's status (used when a run fails to start)."""
        if status not in {"complete", "streaming", "error", "interrupted", "awaiting_user"}:
            return
        await self.conn.execute(
            "UPDATE message_versions SET status = ? WHERE id = ?", (status, version_id)
        )
        await self.conn.commit()

    # ------------------------------------------------------- clarifying questions
    async def set_questions(self, version_id: str, questions: dict) -> None:
        """Store a pending question set on one version node (and its slot mirror)."""
        encrypted = self._encrypt(_json(questions))
        await self.conn.execute(
            "UPDATE message_versions SET questions = ? WHERE id = ?", (encrypted, version_id)
        )
        await self.conn.execute(
            "UPDATE messages SET questions = ? WHERE id = ? AND active_version_id = ?",
            (encrypted, version_id, version_id),
        )
        await self.conn.commit()

    async def set_questions_status(
        self, version_id: str, status: str, answers: list | None = None
    ) -> dict | None:
        """Move a stored question set to answered/discarded/superseded/pending.

        Returns the updated set, or ``None`` when the node has no questions.
        Mirroring only happens when the node is still its slot's active
        version, so updating a superseded branch never clobbers the mirror
        of the branch now in view.
        """
        if status not in {"pending", "answered", "discarded", "superseded"}:
            return None
        node = await self.get_message_version(version_id)
        if node is None:
            return None
        current = node.get("questions")
        if not isinstance(current, dict) or not current.get("questions"):
            return None
        updated = {**current, "status": status}
        if status == "answered" and answers is not None:
            updated["answers"] = answers
        elif status == "pending":
            updated.pop("answers", None)
        encrypted = self._encrypt(_json(updated))
        await self.conn.execute(
            "UPDATE message_versions SET questions = ? WHERE id = ?", (encrypted, version_id)
        )
        await self.conn.execute(
            "UPDATE messages SET questions = ? WHERE id = ? AND active_version_id = ?",
            (encrypted, node.get("message_id") or "", version_id),
        )
        await self.conn.commit()
        return updated

    async def get_pending_questions(self, chat_id: str) -> dict | None:
        """The active branch's pending question set, if any (newest wins)."""
        for node in reversed(await self.path_nodes(chat_id)):
            if node.get("role") != "assistant":
                continue
            questions = node.get("questions")
            if isinstance(questions, dict) and questions.get("status") == "pending":
                return {
                    "id": questions.get("id") or "",
                    "set_id": questions.get("id") or "",
                    "message_id": node.get("message_id") or "",
                    "node_id": node.get("id") or "",
                    "status": "pending",
                    "questions": questions.get("questions") or [],
                }
        return None

    async def discard_pending_questions(self, chat_id: str, status: str = "discarded") -> bool:
        """End the active branch's pending set without answers (no-op if none)."""
        pending = await self.get_pending_questions(chat_id)
        if pending is None:
            return False
        return (
            await self.set_questions_status(pending["node_id"], status) is not None
        )

    async def set_message_content(self, message_id: str, content: str) -> None:
        row = await self._fetchone(
            "SELECT active_version_id FROM messages WHERE id = ?", (message_id,)
        )
        version_id = (row or {}).get("active_version_id") or ""
        encrypted = self._encrypt(content)
        await self.conn.execute(
            "UPDATE messages SET content = ? WHERE id = ?", (encrypted, message_id)
        )
        if version_id:
            await self.conn.execute(
                "UPDATE message_versions SET content = ? WHERE id = ?",
                (encrypted, version_id),
            )
        await self.conn.commit()

    async def _append_version(
        self,
        message_id: str,
        *,
        content: str = "",
        reasoning: str = "",
        reasoning_steps: list[dict] | None = None,
        tool_events: list[dict] | None = None,
        attachments: list[dict] | None = None,
        duration_ms: int = 0,
        model: str = "",
        provider: str = "",
        model_label: str = "",
        finish_reason: str = "",
        truncated: bool = False,
        status: str = "complete",
        source: str = "edit",
        reply_to_version_id: str = "",
        parent_version_id: str = "",
        depth: int = 0,
        questions: dict | None = None,
        answers: list | None = None,
    ) -> str:
        """Insert the next version row for a slot and return its id (no commit)."""
        version_id = new_id("v")
        # Allocate the next version number inside the same INSERT so concurrent
        # edits to one message cannot race on MAX(version) and collide on the
        # (message_id, version) uniqueness constraint. SQLite serializes writers,
        # so the second concurrent insert sees the first's row and bumps the
        # version instead of duplicating it.
        await self.conn.execute(
            """INSERT INTO message_versions
               (id,message_id,version,content,reasoning,reasoning_steps,tool_events,attachments,
                questions,answers,duration_ms,model,provider,model_label,finish_reason,truncated,
                status,source,reply_to_version_id,parent_version_id,depth,created_at)
               SELECT ?, ?,
                      COALESCE((SELECT MAX(version) FROM message_versions
                                WHERE message_id = ?), 0) + 1,
                      ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?""",
            (
                version_id,
                message_id,
                message_id,
                self._encrypt(content),
                self._encrypt(reasoning),
                self._encrypt(_json(reasoning_steps or [])),
                self._encrypt(_json(tool_events or [])),
                self._encrypt(_json(attachments or [])),
                self._encrypt(_json(questions) if questions else ""),
                self._encrypt(_json(answers) if answers else ""),
                duration_ms,
                model,
                provider,
                model_label,
                finish_reason,
                1 if truncated else 0,
                status,
                source,
                reply_to_version_id,
                parent_version_id,
                depth,
                now(),
            ),
        )
        return version_id

    async def _mirror_slot(
        self,
        message_id: str,
        version_id: str,
        *,
        content: str = "",
        reasoning: str = "",
        reasoning_steps: list[dict] | None = None,
        tool_events: list[dict] | None = None,
        attachments: list[dict] | None = None,
        duration_ms: int = 0,
        model: str = "",
        provider: str = "",
        model_label: str = "",
        finish_reason: str = "",
        truncated: bool = False,
        questions: dict | None = None,
        answers: list | None = None,
    ) -> None:
        """Point a slot's legacy mirror columns at one of its versions (no commit)."""
        await self.conn.execute(
            """UPDATE messages SET content = ?, reasoning = ?, reasoning_steps = ?,
                   tool_events = ?,
                   attachments = ?, questions = ?, answers = ?, duration_ms = ?,
                   model = ?, provider = ?, model_label = ?, finish_reason = ?,
                   truncated = ?, active_version_id = ?
               WHERE id = ?""",
            (
                self._encrypt(content),
                self._encrypt(reasoning),
                self._encrypt(_json(reasoning_steps or [])),
                self._encrypt(_json(tool_events or [])),
                self._encrypt(_json(attachments or [])),
                self._encrypt(_json(questions) if questions else ""),
                self._encrypt(_json(answers) if answers else ""),
                duration_ms,
                model,
                provider,
                model_label,
                finish_reason,
                1 if truncated else 0,
                version_id,
                message_id,
            ),
        )

    async def create_message_version(
        self,
        message_id: str,
        content: str = "",
        reasoning: str | None = None,
        reasoning_steps: list[dict] | None = None,
        tool_events: list[dict] | None = None,
        attachments: list[dict] | None = None,
        duration_ms: int = 0,
        source: str = "edit",
        reply_to_version_id: str = "",
        status: str = "complete",
        activate: bool = True,
        model: str | None = None,
        provider: str | None = None,
        model_label: str | None = None,
        finish_reason: str | None = None,
        truncated: bool | None = None,
        questions: dict | None = None,
        answers: list | None = None,
    ) -> dict | None:
        """Append a new version to a message and optionally make it active.

        Legacy slot-level helper kept for internal/test seeding. The tree
        operations (edit-resend / regenerate / switch) have dedicated
        methods below. Unspecified reasoning/tool events inherit the slot's
        current active version instead of being wiped.
        """
        message = await self.get_message(message_id)
        if message is None:
            return None
        if attachments is None:
            attachments = message.get("attachments") or []
        if reasoning is None:
            reasoning = message.get("reasoning") or ""
        if reasoning_steps is None:
            reasoning_steps = message.get("reasoning_steps") or []
        if tool_events is None:
            tool_events = message.get("tool_events") or []
        questions = message.get("questions") if questions is None else questions
        answers = message.get("answers") if answers is None else answers
        if source not in {"original", "edit", "regenerate", "draft"}:
            source = "edit"
        if status not in {"complete", "streaming", "error", "interrupted", "awaiting_user"}:
            status = "complete"
        # An edit keeps the provenance of the message it edits; a regenerate
        # can pass the model that actually produced the new version.
        if model is None:
            model = message.get("model") or ""
        if provider is None:
            provider = message.get("provider") or ""
        if model_label is None:
            model_label = message.get("model_label") or ""
        if finish_reason is None:
            finish_reason = ""
        truncated_flag = bool(truncated)
        # Tree parent: an explicit reply target wins; otherwise follow the
        # current active version's parent so the new node stays a sibling.
        parent_version_id = reply_to_version_id
        if not parent_version_id:
            active_node = await self.get_message_version(message.get("active_version_id") or "")
            parent_version_id = (active_node or {}).get("parent_version_id") or ""
        depth = 0
        if parent_version_id:
            parent_row = await self._fetchone(
                "SELECT depth FROM message_versions WHERE id = ?", (parent_version_id,)
            )
            depth = int((parent_row or {}).get("depth") or 0) + 1
        version_id = await self._append_version(
            message_id,
            content=content,
            reasoning=reasoning,
            reasoning_steps=reasoning_steps,
            tool_events=tool_events,
            attachments=attachments,
            duration_ms=duration_ms,
            model=model,
            provider=provider,
            model_label=model_label,
            finish_reason=finish_reason,
            truncated=truncated_flag,
            status=status,
            source=source,
            reply_to_version_id=reply_to_version_id,
            parent_version_id=parent_version_id,
            depth=depth,
            questions=questions,
            answers=answers,
        )
        if activate:
            await self._mirror_slot(
                message_id,
                version_id,
                content=content,
                reasoning=reasoning,
                reasoning_steps=reasoning_steps,
                tool_events=tool_events,
                attachments=attachments,
                duration_ms=duration_ms,
                model=model,
                provider=provider,
                model_label=model_label,
                finish_reason=finish_reason,
                truncated=truncated_flag,
                questions=questions,
                answers=answers,
            )
        await self.conn.commit()
        if activate:
            await self._move_leaf(message["chat_id"], version_id)
        await self.touch_chat(message["chat_id"])
        return await self.get_message(message_id)

    async def activate_message_version(self, message_id: str, version_id: str) -> dict | None:
        """Make one stored version the message's active content."""
        version = await self.get_message_version(version_id)
        if version is None or version["message_id"] != message_id:
            return None
        await self.conn.execute(
            """UPDATE messages SET content = ?, reasoning = ?, reasoning_steps = ?,
                   tool_events = ?,
                   attachments = ?, questions = ?, answers = ?, duration_ms = ?,
                   model = ?, provider = ?, model_label = ?, finish_reason = ?,
                   truncated = ?, active_version_id = ?
               WHERE id = ?""",
            (
                self._encrypt(version.get("content") or ""),
                self._encrypt(version.get("reasoning") or ""),
                self._encrypt(_json(version.get("reasoning_steps") or [])),
                self._encrypt(_json(version.get("tool_events") or [])),
                self._encrypt(_json(version.get("attachments") or [])),
                self._encrypt(_json(version.get("questions")) if version.get("questions") else ""),
                self._encrypt(_json(version.get("answers")) if version.get("answers") else ""),
                version.get("duration_ms") or 0,
                version.get("model") or "",
                version.get("provider") or "",
                version.get("model_label") or "",
                version.get("finish_reason") or "",
                1 if version.get("truncated") else 0,
                version_id,
                message_id,
            ),
        )
        await self.conn.commit()
        return await self.get_message(message_id)

    # ------------------------------------------------------------ tree reads
    async def _joined_node(self, version_id: str) -> dict | None:
        """One version row plus its slot's role/chat, decrypted."""
        row = await self._fetchone(
            "SELECT v.*, m.role AS role, m.chat_id AS slot_chat_id"
            " FROM message_versions v JOIN messages m ON m.id = v.message_id"
            " WHERE v.id = ?",
            (version_id,),
        )
        return self._decrypt_version(row)

    async def _move_leaf(self, chat_id: str, node_id: str) -> None:
        """Point the chat at a new branch tip and remember the way down.

        Every ancestor's ``last_active_child_id`` is updated to the child on
        the path to the new leaf, so switching back into a subtree later
        lands where the user left it instead of its newest branch.
        """
        chain: list[str] = []
        cursor = node_id
        seen: set[str] = set()
        while cursor and cursor not in seen:
            seen.add(cursor)
            row = await self._fetchone(
                "SELECT parent_version_id FROM message_versions WHERE id = ?", (cursor,)
            )
            if row is None:
                break
            chain.append(cursor)
            cursor = row.get("parent_version_id") or ""
        await self.conn.execute(
            "UPDATE chats SET active_leaf_version_id = ? WHERE id = ?", (node_id, chat_id)
        )
        for index in range(len(chain) - 1, 0, -1):
            await self.conn.execute(
                "UPDATE message_versions SET last_active_child_id = ? WHERE id = ?",
                (chain[index - 1], chain[index]),
            )
        await self.conn.commit()

    async def set_active_leaf(self, chat_id: str, node_id: str) -> None:
        await self._move_leaf(chat_id, node_id)

    async def siblings_for(self, node: dict) -> list[dict]:
        """Versions sharing this node's slot *and* parent (its branch rivals)."""
        rows = await self._fetchall(
            "SELECT * FROM message_versions WHERE message_id = ? AND parent_version_id = ?"
            " ORDER BY created_at ASC, version ASC, rowid ASC",
            (node.get("message_id") or "", node.get("parent_version_id") or ""),
        )
        return [self._decrypt_version(row) for row in rows]  # type: ignore[misc]

    @staticmethod
    def _sibling_preview(node: dict) -> str:
        if isinstance(node.get("questions"), dict) and node["questions"].get("questions"):
            return "Asked clarifying questions"
        for text in (node.get("content") or "", node.get("reasoning") or ""):
            collapsed = " ".join(str(text).split())
            if collapsed:
                return collapsed[:200]
        tools = [
            str(event.get("name"))
            for event in (node.get("tool_events") or [])
            if isinstance(event, dict) and event.get("name")
        ]
        if tools:
            return f"Used {', '.join(tools)}"[:200]
        return "Empty version"

    def _sibling_entry(self, node: dict, index: int) -> dict:
        preview = self._sibling_preview(node)
        return {
            "id": node.get("id") or "",
            "index": index,
            "version": node.get("version") or index,
            "content": preview,
            "reasoning": "",
            "tool_events": [],
            "attachments": [],
            "preview": preview,
            "source": node.get("source") or "original",
            "status": node.get("status") or "complete",
            "created_at": node.get("created_at") or "",
            "model": node.get("model") or "",
            "provider": node.get("provider") or "",
            "model_label": node.get("model_label") or "",
            "parent_version_id": node.get("parent_version_id") or "",
        }

    async def sibling_entries(self, node: dict) -> list[dict]:
        siblings = await self.siblings_for(node)
        return [self._sibling_entry(row, index + 1) for index, row in enumerate(siblings)]

    async def _nodes_to_messages(self, nodes: list[dict], chat_id: str) -> list[dict]:
        messages: list[dict] = []
        for node in nodes:
            siblings = await self.siblings_for(node)
            index = next(
                (i for i, row in enumerate(siblings) if row.get("id") == node.get("id")),
                len(siblings),
            )
            entries = [
                self._sibling_entry(row, position + 1)
                for position, row in enumerate(siblings)
            ]
            messages.append(
                {
                    "id": node.get("message_id") or "",
                    "node_id": node.get("id") or "",
                    "chat_id": chat_id,
                    "role": node.get("role") or "",
                    "content": node.get("content") or "",
                    "reasoning": node.get("reasoning") or "",
                    "tool_events": node.get("tool_events") or [],
                    "attachments": node.get("attachments") or [],
                    "questions": node.get("questions"),
                    "answers": node.get("answers"),
                    "duration_ms": node.get("duration_ms") or 0,
                    "model": node.get("model") or "",
                    "provider": node.get("provider") or "",
                    "model_label": node.get("model_label") or "",
                    "finish_reason": node.get("finish_reason") or "",
                    "truncated": bool(node.get("truncated") or 0),
                    "status": node.get("status") or "complete",
                    "source": node.get("source") or "original",
                    "version": node.get("version") or 1,
                    "active_version_id": node.get("id") or "",
                    "version_id": node.get("id") or "",
                    "parent_version_id": node.get("parent_version_id") or "",
                    "reply_to_version_id": node.get("reply_to_version_id")
                    or (node.get("parent_version_id") or ""),
                    "seq": int(node.get("depth") or 0) + 1,
                    "created_at": node.get("created_at") or "",
                    "sibling_index": index + 1,
                    "sibling_count": len(siblings),
                    "siblings": entries,
                    "versions": entries,
                }
            )
        return messages

    async def get_node_message(self, node_id: str) -> dict | None:
        node = await self._joined_node(node_id)
        if node is None:
            return None
        messages = await self._nodes_to_messages([node], node.get("slot_chat_id") or "")
        return messages[0] if messages else None

    async def path_nodes(
        self, chat_id: str, leaf_id: str | None = None, max_nodes: int | None = None
    ) -> list[dict]:
        """Root-to-leaf version rows (joined with role), oldest first."""
        if leaf_id is None:
            chat = await self.get_chat(chat_id)
            leaf_id = (chat or {}).get("active_leaf_version_id") or ""
        nodes: list[dict] = []
        cursor = leaf_id or ""
        seen: set[str] = set()
        while cursor and cursor not in seen:
            if max_nodes is not None and len(nodes) >= max_nodes:
                break
            seen.add(cursor)
            node = await self._joined_node(cursor)
            if node is None:
                break
            nodes.append(node)
            cursor = node.get("parent_version_id") or ""
        nodes.reverse()
        return nodes

    async def get_path_messages(self, chat_id: str) -> list[dict]:
        return await self._nodes_to_messages(await self.path_nodes(chat_id), chat_id)

    async def list_path_page(
        self, chat_id: str, limit: int, before_node_id: str | None = None
    ) -> tuple[list[dict], bool, str | None]:
        """One page ending at the leaf (or above ``before_node_id``)."""
        start = ""
        if before_node_id:
            anchor = await self._fetchone(
                "SELECT parent_version_id FROM message_versions WHERE id = ?",
                (before_node_id,),
            )
            if anchor is None:
                return [], False, None
            start = anchor.get("parent_version_id") or ""
        else:
            chat = await self.get_chat(chat_id)
            start = (chat or {}).get("active_leaf_version_id") or ""
        collected: list[dict] = []
        cursor = start
        seen: set[str] = set()
        while cursor and cursor not in seen and len(collected) <= limit:
            seen.add(cursor)
            node = await self._joined_node(cursor)
            if node is None:
                break
            collected.append(node)
            cursor = node.get("parent_version_id") or ""
        has_older = len(collected) > limit
        page = list(reversed(collected[:limit]))
        messages = await self._nodes_to_messages(page, chat_id)
        token = None
        if has_older and page:
            token = f"{int(page[0].get('depth') or 0)}:{page[0].get('id') or ''}"
        return messages, has_older, token

    async def get_leaf_node(self, chat_id: str) -> dict | None:
        chat = await self.get_chat(chat_id)
        leaf_id = (chat or {}).get("active_leaf_version_id") or ""
        if not leaf_id:
            return None
        return await self._joined_node(leaf_id)

    async def node_on_path(self, chat_id: str, node_id: str) -> bool:
        chat = await self.get_chat(chat_id)
        cursor = (chat or {}).get("active_leaf_version_id") or ""
        seen: set[str] = set()
        while cursor and cursor not in seen:
            if cursor == node_id:
                return True
            seen.add(cursor)
            row = await self._fetchone(
                "SELECT parent_version_id FROM message_versions WHERE id = ?", (cursor,)
            )
            if row is None:
                return False
            cursor = row.get("parent_version_id") or ""
        return False

    async def descend_from(self, node_id: str) -> str:
        """Deepest node below this one, following last-active-child links.

        Falls back to the newest child at any level with no recorded link
        (e.g. branches created before last-active tracking on a node).
        """
        cursor = node_id
        seen: set[str] = {cursor}
        while True:
            row = await self._fetchone(
                "SELECT parent_version_id, last_active_child_id"
                " FROM message_versions WHERE id = ?",
                (cursor,),
            )
            if row is None:
                return cursor
            nxt = row.get("last_active_child_id") or ""
            if nxt and nxt not in seen:
                child = await self._fetchone(
                    "SELECT parent_version_id FROM message_versions WHERE id = ?", (nxt,)
                )
                if child and (child.get("parent_version_id") or "") == cursor:
                    seen.add(nxt)
                    cursor = nxt
                    continue
            child_row = await self._fetchone(
                "SELECT id FROM message_versions WHERE parent_version_id = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (cursor,),
            )
            if child_row is None or child_row["id"] in seen:
                return cursor
            seen.add(child_row["id"])
            cursor = child_row["id"]

    async def switch_branch(self, chat_id: str, target_node_id: str) -> str | None:
        """Move the leaf into the target sibling's subtree; return the new leaf."""
        node = await self._joined_node(target_node_id)
        if node is None:
            return None
        slot = await self.get_message(node.get("message_id") or "")
        if slot is None or slot.get("chat_id") != chat_id:
            return None
        path = await self.path_nodes(chat_id)
        current = next(
            (row for row in path if row.get("message_id") == node.get("message_id")), None
        )
        if current is None:
            raise ValueError("That message is not on the current branch.")
        if (node.get("parent_version_id") or "") != (current.get("parent_version_id") or ""):
            raise ValueError("That version belongs to a different branch point.")
        new_leaf = await self.descend_from(target_node_id)
        await self._move_leaf(chat_id, new_leaf)
        await self.touch_chat(chat_id)
        return new_leaf

    async def create_regenerate_node(
        self, chat_id: str, *, model: str = "", provider: str = "", model_label: str = ""
    ) -> dict | None:
        """New sibling reply at the leaf (the only regeneration entry point)."""
        leaf = await self.get_leaf_node(chat_id)
        if leaf is None:
            return None
        if leaf.get("role") == "user":
            created = await self.add_message(
                chat_id,
                "assistant",
                "",
                source="regenerate",
                reply_to_version_id=leaf.get("id") or "",
                status="streaming",
                model=model,
                provider=provider,
                model_label=model_label,
            )
            return await self._joined_node(created.get("active_version_id") or "")
        if leaf.get("role") != "assistant":
            return None
        parent = leaf.get("parent_version_id") or ""
        version_id = await self._append_version(
            leaf.get("message_id") or "",
            content="",
            source="regenerate",
            status="streaming",
            reply_to_version_id=parent,
            parent_version_id=parent,
            depth=int(leaf.get("depth") or 0),
            model=model,
            provider=provider,
            model_label=model_label,
        )
        await self._mirror_slot(
            leaf.get("message_id") or "",
            version_id,
            content="",
            model=model,
            provider=provider,
            model_label=model_label,
        )
        await self.conn.commit()
        await self._move_leaf(chat_id, version_id)
        await self.touch_chat(chat_id)
        return await self._joined_node(version_id)

    async def create_edit_resend(
        self,
        chat_id: str,
        user_node_id: str,
        content: str,
        attachments: list[dict],
        *,
        model: str = "",
        provider: str = "",
        model_label: str = "",
    ) -> tuple[dict, dict]:
        """Sibling user node + fresh reply, rewinding the leaf to the reply.

        The old node and everything after it stay untouched on their branch.
        The reply reuses the following assistant slot when the edited prompt
        had one on the current path, so slot identity (and therefore the
        streaming target) survives the rewind.
        """
        original = await self._joined_node(user_node_id)
        assert original is not None  # validated by the route
        parent = original.get("parent_version_id") or ""
        user_version_id = await self._append_version(
            original.get("message_id") or "",
            content=content,
            attachments=attachments,
            source="edit",
            status="complete",
            parent_version_id=parent,
            depth=int(original.get("depth") or 0),
            model=original.get("model") or "",
            provider=original.get("provider") or "",
            model_label=original.get("model_label") or "",
        )
        await self._mirror_slot(
            original.get("message_id") or "",
            user_version_id,
            content=content,
            attachments=attachments,
            model=original.get("model") or "",
            provider=original.get("provider") or "",
            model_label=original.get("model_label") or "",
        )
        path = await self.path_nodes(chat_id)
        index = next(
            (i for i, row in enumerate(path) if row.get("id") == user_node_id), -1
        )
        old_reply = None
        if 0 <= index < len(path) - 1:
            candidate = path[index + 1]
            if (candidate.get("parent_version_id") or "") == user_node_id:
                old_reply = candidate
        if old_reply is not None:
            assistant_version_id = await self._append_version(
                old_reply.get("message_id") or "",
                content="",
                source="regenerate",
                status="streaming",
                reply_to_version_id=user_version_id,
                parent_version_id=user_version_id,
                depth=int(original.get("depth") or 0) + 1,
                model=model,
                provider=provider,
                model_label=model_label,
            )
            await self._mirror_slot(
                old_reply.get("message_id") or "",
                assistant_version_id,
                content="",
                model=model,
                provider=provider,
                model_label=model_label,
            )
            await self.conn.commit()
            await self._move_leaf(chat_id, assistant_version_id)
            await self.touch_chat(chat_id)
        else:
            await self.conn.commit()
            created = await self.add_message(
                chat_id,
                "assistant",
                "",
                source="regenerate",
                reply_to_version_id=user_version_id,
                status="streaming",
                model=model,
                provider=provider,
                model_label=model_label,
            )
            assistant_version_id = created.get("active_version_id") or ""
        user_node = await self._joined_node(user_version_id)
        assistant_node = await self._joined_node(assistant_version_id)
        assert user_node is not None and assistant_node is not None
        return user_node, assistant_node

    async def list_message_versions(self, message_id: str) -> list[dict]:
        versions = await self._versions_for([message_id])
        return versions.get(message_id, [])

    async def get_message_version(self, version_id: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM message_versions WHERE id = ?", (version_id,))
        return self._decrypt_version(row)

    async def latest_version_for_reply(
        self, message_id: str, reply_to_version_id: str
    ) -> dict | None:
        row = await self._fetchone(
            """SELECT * FROM message_versions
               WHERE message_id = ? AND reply_to_version_id = ?
               ORDER BY version DESC LIMIT 1""",
            (message_id, reply_to_version_id),
        )
        return self._decrypt_version(row)

    async def next_message(self, chat_id: str, seq: int) -> dict | None:
        row = await self._fetchone(
            "SELECT * FROM messages WHERE chat_id = ? AND seq > ? ORDER BY seq ASC LIMIT 1",
            (chat_id, seq),
        )
        if row is None:
            return None
        self._decrypt_message(row)
        versions = await self._versions_for([row["id"]])
        row["versions"] = versions.get(row["id"], [])
        return row

    async def delete_messages_after(self, chat_id: str, seq: int) -> None:
        await self.conn.execute(
            "DELETE FROM messages WHERE chat_id = ? AND seq > ?", (chat_id, seq)
        )
        await self.conn.commit()

    async def last_assistant(self, chat_id: str) -> dict | None:
        row = await self._fetchone(
            "SELECT * FROM messages WHERE chat_id = ? AND role = 'assistant' ORDER BY seq DESC LIMIT 1",
            (chat_id,),
        )
        if row is None:
            return None
        self._decrypt_message(row)
        versions = await self._versions_for([row["id"]])
        row["versions"] = versions.get(row["id"], [])
        return row

    async def delete_message(self, message_id: str) -> None:
        await self.conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        await self.conn.commit()

    # ------------------------------------------------------------------ tasks
    async def list_tasks(self, chat_id: str) -> list[dict]:
        rows = await self._fetchall(
            "SELECT * FROM tasks WHERE chat_id = ? ORDER BY position ASC, created_at ASC",
            (chat_id,),
        )
        for row in rows:
            row["title"] = self._decrypt(row.get("title"))
            row["detail"] = self._decrypt(row.get("detail"))
        return rows

    async def create_task(
        self, chat_id: str, title: str, detail: str = "", status: str = "pending"
    ) -> dict:
        if status not in {"pending", "in_progress", "done", "blocked"}:
            status = "pending"
        row = await self._fetchone(
            "SELECT COALESCE(MAX(position), 0) + 1 AS next FROM tasks WHERE chat_id = ?",
            (chat_id,),
        )
        position = int(row["next"] if row else 1)
        task_id = new_id("t")
        stamp = now()
        await self.conn.execute(
            """INSERT INTO tasks (id,chat_id,title,detail,status,position,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                task_id,
                chat_id,
                self._encrypt(title.strip()[:300]),
                self._encrypt(detail.strip()[:2000]),
                status,
                position,
                stamp,
                stamp,
            ),
        )
        await self.conn.commit()
        return await self.get_task(task_id)  # type: ignore[return-value]

    async def get_task(self, task_id: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if row is not None:
            row["title"] = self._decrypt(row.get("title"))
            row["detail"] = self._decrypt(row.get("detail"))
        return row

    async def update_task(self, task_id: str, **fields: Any) -> dict | None:
        allowed = {"title", "detail", "status"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if "status" in updates and updates["status"] not in {
            "pending",
            "in_progress",
            "done",
            "blocked",
        }:
            updates.pop("status")
        if not updates:
            return await self.get_task(task_id)
        for key in ("title", "detail"):
            if key in updates:
                updates[key] = self._encrypt(str(updates[key]))
        updates["updated_at"] = now()
        clause = ", ".join(f"{k} = ?" for k in updates)
        await self.conn.execute(
            f"UPDATE tasks SET {clause} WHERE id = ?",  # noqa: S608 - keys are whitelisted
            (*updates.values(), task_id),
        )
        await self.conn.commit()
        return await self.get_task(task_id)

    # ---------------------------------------------------------------- uploads
    async def add_upload(
        self,
        filename: str,
        mime: str,
        size: int,
        text_excerpt: str,
        chat_id: str | None = None,
    ) -> dict:
        upload_id = new_id("u")
        stamp = now()
        await self.conn.execute(
            """INSERT INTO uploads (id,chat_id,filename,mime,size,text_excerpt,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                upload_id,
                chat_id,
                self._encrypt(filename),
                mime,
                size,
                self._encrypt(text_excerpt[:100_000]),
                stamp,
            ),
        )
        await self.conn.commit()
        return {
            "id": upload_id,
            "name": filename,
            "mime": mime,
            "size": size,
            "created_at": stamp,
        }

    async def attach_upload(self, upload_id: str, chat_id: str, filename: str) -> None:
        """Move an upload into a chat, recording its final on-disk filename."""
        await self.conn.execute(
            "UPDATE uploads SET chat_id = ?, filename = ? WHERE id = ?",
            (chat_id, self._encrypt(filename), upload_id),
        )
        await self.conn.commit()

    def _decrypt_upload(self, row: dict | None) -> dict | None:
        if row is not None:
            row["filename"] = self._decrypt(row.get("filename"))
            row["text_excerpt"] = self._decrypt(row.get("text_excerpt"))
        return row

    async def get_upload(self, upload_id: str) -> dict | None:
        return self._decrypt_upload(
            await self._fetchone("SELECT * FROM uploads WHERE id = ?", (upload_id,))
        )

    async def get_upload_by_name(self, filename: str) -> dict | None:
        for row in await self.list_uploads():
            if row.get("filename") == filename:
                return row
        return None

    async def list_uploads(self) -> list[dict]:
        rows = await self._fetchall("SELECT * FROM uploads ORDER BY created_at DESC")
        return [self._decrypt_upload(row) for row in rows]  # type: ignore[misc]

    # --------------------------------------------------------------- settings
    async def get_setting(self, key: str, default: str = "") -> str:
        row = await self._fetchone("SELECT value FROM settings WHERE key = ?", (key,))
        return self._decrypt(row["value"]) if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, self._encrypt(value)),
        )
        await self.conn.commit()

    async def delete_setting(self, key: str) -> None:
        await self.conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        await self.conn.commit()

    async def all_settings(self) -> dict[str, str]:
        rows = await self._fetchall("SELECT key, value FROM settings")
        return {row["key"]: self._decrypt(row["value"]) for row in rows}

    # ------------------------------------------------------ provider accounts
    def _account_row(self, row: dict | None) -> dict | None:
        if row is None:
            return None
        row["api_key"] = self._decrypt(row.get("api_key"))
        try:
            row["options"] = json.loads(self._decrypt(row.get("options_json")) or "{}")
        except (TypeError, json.JSONDecodeError):
            row["options"] = {}
        row.pop("options_json", None)
        row["is_default"] = bool(row["is_default"])
        row["enabled"] = bool(row["enabled"])
        return row

    async def list_provider_accounts(self, provider: str | None = None) -> list[dict]:
        if provider:
            rows = await self._fetchall(
                "SELECT * FROM provider_accounts WHERE provider = ? "
                "ORDER BY is_default DESC, created_at ASC, label ASC",
                (provider,),
            )
        else:
            rows = await self._fetchall(
                "SELECT * FROM provider_accounts "
                "ORDER BY provider ASC, is_default DESC, created_at ASC, label ASC"
            )
        return [self._account_row(row) or {} for row in rows]

    async def get_provider_account(self, account_id: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM provider_accounts WHERE id = ?", (account_id,))
        return self._account_row(row)

    async def default_provider_account(self, provider: str) -> dict | None:
        row = await self._fetchone(
            "SELECT * FROM provider_accounts WHERE provider = ? AND enabled = 1 "
            "ORDER BY is_default DESC, created_at ASC LIMIT 1",
            (provider,),
        )
        return self._account_row(row)

    async def create_provider_account(
        self,
        provider: str,
        label: str,
        api_key: str,
        *,
        base_url: str = "",
        options: dict[str, Any] | None = None,
        is_default: bool | None = None,
        enabled: bool = True,
    ) -> dict:
        existing = await self._fetchone(
            "SELECT id FROM provider_accounts WHERE provider = ? AND label = ?",
            (provider, label),
        )
        if existing:
            raise ValueError(f"A {provider} account named '{label}' already exists.")
        count = await self._fetchone(
            "SELECT COUNT(*) AS n FROM provider_accounts WHERE provider = ?", (provider,)
        )
        has_stored = bool(count and count["n"])
        # The first stored account is always the default; later accounts honor
        # the caller's choice.
        make_default = bool(is_default) if has_stored else True
        stamp = now()
        account_id = new_id("pa")
        if make_default:
            await self.conn.execute(
                "UPDATE provider_accounts SET is_default = 0 WHERE provider = ?", (provider,)
            )
        await self.conn.execute(
            """INSERT INTO provider_accounts
               (id, provider, label, api_key, base_url, options_json,
                is_default, enabled, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                account_id,
                provider,
                label,
                self._encrypt(api_key.strip()),
                (base_url or "").strip().rstrip("/"),
                self._encrypt(json.dumps(options or {}, ensure_ascii=False)),
                1 if make_default else 0,
                1 if enabled else 0,
                stamp,
                stamp,
            ),
        )
        await self.conn.commit()
        return await self.get_provider_account(account_id)  # type: ignore[return-value]

    async def update_provider_account(
        self,
        account_id: str,
        *,
        label: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        options: dict[str, Any] | None = None,
        enabled: bool | None = None,
        is_default: bool | None = None,
    ) -> dict | None:
        row = await self.get_provider_account(account_id)
        if row is None:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if label is not None and label != row["label"]:
            duplicate = await self._fetchone(
                "SELECT id FROM provider_accounts WHERE provider = ? AND label = ? AND id != ?",
                (row["provider"], label, account_id),
            )
            if duplicate:
                raise ValueError(f"A {row['provider']} account named '{label}' already exists.")
            updates.append("label = ?")
            params.append(label)
        if api_key is not None and api_key.strip():
            updates.append("api_key = ?")
            params.append(self._encrypt(api_key.strip()))
        if base_url is not None:
            updates.append("base_url = ?")
            params.append(base_url.strip().rstrip("/"))
        if options is not None:
            updates.append("options_json = ?")
            params.append(self._encrypt(json.dumps(options, ensure_ascii=False)))
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)
        if is_default is not None:
            if is_default:
                await self.conn.execute(
                    "UPDATE provider_accounts SET is_default = 0 WHERE provider = ?",
                    (row["provider"],),
                )
            updates.append("is_default = ?")
            params.append(1 if is_default else 0)
        if not updates:
            return row
        updates.append("updated_at = ?")
        params.append(now())
        params.append(account_id)
        await self.conn.execute(
            f"UPDATE provider_accounts SET {', '.join(updates)} WHERE id = ?",  # noqa: S608
            tuple(params),
        )
        # A provider always keeps a default when at least one account exists.
        if enabled is False or is_default is False:
            remaining = await self._fetchone(
                "SELECT id FROM provider_accounts WHERE provider = ? AND enabled = 1 "
                "AND is_default = 1 LIMIT 1",
                (row["provider"],),
            )
            if remaining is None:
                candidate = await self._fetchone(
                    "SELECT id FROM provider_accounts WHERE provider = ? AND enabled = 1 "
                    "ORDER BY created_at ASC LIMIT 1",
                    (row["provider"],),
                )
                if candidate:
                    await self.conn.execute(
                        "UPDATE provider_accounts SET is_default = 1 WHERE id = ?",
                        (candidate["id"],),
                    )
        await self.conn.commit()
        return await self.get_provider_account(account_id)

    async def delete_provider_account(self, account_id: str) -> bool:
        row = await self.get_provider_account(account_id)
        if row is None:
            return False
        await self.conn.execute("DELETE FROM provider_accounts WHERE id = ?", (account_id,))
        # Deliberately do NOT unbind models here. Falling back to another key
        # could move confidential traffic from a ZDR account to a non-ZDR one.
        # A dangling binding produces a clear error until the user rebinds it.
        if row.get("is_default"):
            candidate = await self._fetchone(
                "SELECT id FROM provider_accounts WHERE provider = ? AND enabled = 1 "
                "ORDER BY created_at ASC LIMIT 1",
                (row["provider"],),
            )
            if candidate:
                await self.conn.execute(
                    "UPDATE provider_accounts SET is_default = 1 WHERE id = ?",
                    (candidate["id"],),
                )
        await self.conn.commit()
        return True

    async def set_default_provider_account(self, account_id: str) -> bool:
        row = await self.get_provider_account(account_id)
        if row is None:
            return False
        await self.conn.execute(
            "UPDATE provider_accounts SET is_default = 0 WHERE provider = ?", (row["provider"],)
        )
        await self.conn.execute(
            "UPDATE provider_accounts SET is_default = 1, updated_at = ? WHERE id = ?",
            (now(), account_id),
        )
        await self.conn.commit()
        return True

    # ---------------------------------------------------------- integration audit
    async def add_integration_event(
        self,
        integration: str,
        action: str,
        target: str = "",
        detail: str = "",
        chat_id: str | None = None,
    ) -> None:
        await self.conn.execute(
            """INSERT INTO integration_events
               (id, integration, action, chat_id, target, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                uuid.uuid4().hex,
                integration,
                action,
                chat_id,
                target,
                self._encrypt(detail),
                now(),
            ),
        )
        await self.conn.commit()

    async def list_integration_events(
        self, integration: str | None = None, limit: int = 50
    ) -> list[dict]:
        if integration is not None:
            rows = await self._fetchall(
                """SELECT * FROM integration_events
                   WHERE integration = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (integration, limit),
            )
        else:
            rows = await self._fetchall(
                """SELECT * FROM integration_events
                   ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            )
        for row in rows:
            row["detail"] = self._decrypt(row.get("detail", ""))
        return rows

    # ---------------------------------------------------------------- user notes
    async def list_notes(self) -> list[dict]:
        rows = await self._fetchall("SELECT * FROM user_notes ORDER BY key ASC")
        for row in rows:
            row["value"] = self._decrypt(row.get("value"))
        return rows

    async def get_note(self, key: str) -> dict | None:
        row = await self._fetchone("SELECT * FROM user_notes WHERE key = ?", (key.strip().lower(),))
        if row is not None:
            row["value"] = self._decrypt(row.get("value"))
        return row

    async def set_note(self, key: str, value: str) -> dict:
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            raise ValueError("Key and value are required.")
        if len(key) > NOTE_KEY_MAX:
            raise ValueError(f"Key is too long (max {NOTE_KEY_MAX} characters).")
        if len(value) > NOTE_VALUE_MAX:
            raise ValueError(f"Value is too long (max {NOTE_VALUE_MAX} characters).")
        if not NOTE_KEY_PATTERN.fullmatch(key):
            raise ValueError(
                "Keys must be lowercase with only letters, numbers, dashes, and underscores."
            )
        stamp = now()
        existing = await self.get_note(key)
        if existing:
            await self.conn.execute(
                "UPDATE user_notes SET value = ?, updated_at = ? WHERE key = ?",
                (self._encrypt(value), stamp, key),
            )
        else:
            note_id = new_id("n")
            await self.conn.execute(
                """INSERT INTO user_notes (id,key,value,created_at,updated_at)
                   VALUES (?,?,?,?,?)""",
                (note_id, key, self._encrypt(value), stamp, stamp),
            )
        await self.conn.commit()
        return await self.get_note(key)  # type: ignore[return-value]

    async def delete_note(self, key: str) -> None:
        await self.conn.execute("DELETE FROM user_notes WHERE key = ?", (key.strip().lower(),))
        await self.conn.commit()

    # ---------------------------------------------------------------- custom models
    async def list_custom_models(self) -> list[dict]:
        return await self._fetchall("SELECT * FROM custom_models ORDER BY name ASC")

    async def get_custom_model(self, model_id: str) -> dict | None:
        return await self._fetchone("SELECT * FROM custom_models WHERE model_id = ?", (model_id,))

    async def add_custom_model(self, name: str, model_id: str) -> dict | None:
        existing = await self.get_custom_model(model_id)
        if existing:
            return None
        model_id_clean = model_id.strip()
        name_clean = name.strip()
        if not model_id_clean or not name_clean:
            return None
        stamp = now()
        model_record_id = new_id("cm")
        await self.conn.execute(
            """INSERT INTO custom_models (id,name,model_id,created_at)
               VALUES (?,?,?,?)""",
            (model_record_id, name_clean, model_id_clean, stamp),
        )
        await self.conn.commit()
        return await self.get_custom_model(model_id_clean)

    async def delete_custom_model(self, model_id: str) -> None:
        await self.conn.execute("DELETE FROM custom_models WHERE model_id = ?", (model_id,))
        await self.conn.commit()

    # ---------------------------------------------------------------- model catalog
    async def list_model_catalog(self, enabled_only: bool = False) -> list[dict]:
        if enabled_only:
            return await self._fetchall(
                "SELECT * FROM model_catalog WHERE enabled = 1 "
                "ORDER BY is_default DESC, provider ASC, name ASC"
            )
        return await self._fetchall(
            "SELECT * FROM model_catalog "
            "ORDER BY is_default DESC, enabled DESC, provider ASC, name ASC"
        )

    async def get_model_catalog_entry(self, catalog_id: str) -> dict | None:
        return await self._fetchone("SELECT * FROM model_catalog WHERE id = ?", (catalog_id,))

    async def get_default_model_catalog_entry(self) -> dict | None:
        return await self._fetchone(
            "SELECT * FROM model_catalog WHERE enabled = 1 AND is_default = 1 "
            "ORDER BY provider ASC LIMIT 1"
        )

    async def get_enabled_model_id_for_provider(self, provider: str) -> str | None:
        row = await self._fetchone(
            "SELECT model_id FROM model_catalog WHERE provider = ? AND enabled = 1 "
            "ORDER BY is_default DESC LIMIT 1",
            (provider,),
        )
        return row["model_id"] if row else None

    async def get_model_catalog_entry_by_model(self, provider: str, model_id: str) -> dict | None:
        return await self._fetchone(
            "SELECT * FROM model_catalog WHERE provider = ? AND model_id = ?",
            (provider, model_id),
        )

    async def get_stale_discovered_catalog_entries(
        self, provider: str, current_model_ids: set[str]
    ) -> list[dict]:
        """Return discovered catalog entries for ``provider`` no longer reported by the provider API.

        Only ``source = 'discovered'`` entries are considered. Seeded defaults
        (``source = 'default'``) and manually added custom models
        (``source = 'custom'``) are never removed by sync, since they may be
        unavailable from the public list yet still valid or intentionally kept.
        """
        rows = await self._fetchall(
            "SELECT * FROM model_catalog WHERE provider = ? AND source = 'discovered'",
            (provider,),
        )
        return [row for row in rows if row["model_id"] not in current_model_ids]

    async def upsert_model_catalog_entry(
        self,
        provider: str,
        model_id: str,
        name: str,
        *,
        enabled: int | None = None,
        is_default: int | None = None,
        source: str = "discovered",
        account_id: str | None = None,
        metadata_json: str | None = None,
        context_length: int | None = None,
        set_account_if_empty: bool = False,
        metadata_if_empty: bool = False,
    ) -> dict:
        stamp = now()
        existing = await self.get_model_catalog_entry_by_model(provider, model_id)
        if existing:
            updates = []
            params: list[Any] = []
            if name is not None:
                updates.append("name = ?")
                params.append(name)
            if enabled is not None:
                updates.append("enabled = ?")
                params.append(enabled)
            if is_default is not None:
                updates.append("is_default = ?")
                params.append(is_default)
            if account_id is not None and (
                not existing.get("account_id") or not set_account_if_empty
            ):
                updates.append("account_id = ?")
                params.append(account_id)
            if metadata_json is not None and (
                not metadata_if_empty
                or not existing.get("metadata_json")
                or existing.get("metadata_json") == "{}"
            ):
                updates.append("metadata_json = ?")
                params.append(metadata_json)
            if context_length is not None:
                updates.append("context_length = ?")
                params.append(context_length)
            updates.append("updated_at = ?")
            params.append(stamp)
            params.append(existing["id"])
            await self.conn.execute(
                f"UPDATE model_catalog SET {', '.join(updates)} WHERE id = ?",  # noqa: S608
                tuple(params),
            )
            await self.conn.commit()
            return await self.get_model_catalog_entry(existing["id"])  # type: ignore[return-value]
        await self.conn.execute(
            """INSERT INTO model_catalog
               (id, provider, model_id, name, enabled, is_default, source,
                account_id, metadata_json, context_length, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                new_id("mc"),
                provider,
                model_id,
                name,
                0 if enabled is None else enabled,
                0 if is_default is None else is_default,
                source,
                account_id or "",
                metadata_json or "{}",
                context_length or 0,
                stamp,
                stamp,
            ),
        )
        await self.conn.commit()
        entry = await self.get_model_catalog_entry_by_model(provider, model_id)
        return entry  # type: ignore[return-value]

    async def set_model_catalog_account(self, catalog_id: str, account_id: str) -> None:
        await self.conn.execute(
            "UPDATE model_catalog SET account_id = ?, updated_at = ? WHERE id = ?",
            (account_id, now(), catalog_id),
        )
        await self.conn.commit()

    async def set_model_catalog_enabled(self, catalog_id: str, enabled: bool) -> None:
        await self.conn.execute(
            "UPDATE model_catalog SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if enabled else 0, now(), catalog_id),
        )
        await self.conn.commit()

    async def set_model_catalog_default(self, catalog_id: str) -> None:
        """Make one entry the default and clear the default flag on all others."""
        await self.conn.execute("UPDATE model_catalog SET is_default = 0")
        await self.conn.execute(
            "UPDATE model_catalog SET is_default = 1, updated_at = ? WHERE id = ?",
            (now(), catalog_id),
        )
        await self.conn.commit()

    async def delete_model_catalog_entry(self, catalog_id: str) -> None:
        await self.conn.execute("DELETE FROM model_catalog WHERE id = ?", (catalog_id,))
        await self.conn.commit()
