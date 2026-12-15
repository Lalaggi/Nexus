"""Provider-native reasoning capture and replay (continuation).

Reasoning pass-on follows OpenCode's OpenAI Chat protocol handling (MIT):
structured ``reasoning_details`` are accumulated per step (consecutive
same-kind text/summary merge, encrypted never merges), stored verbatim, and
replayed unmodified on the assistant message that produced them — but only
to the provider/model that produced them. Other targets get DeepSeek
``reasoning_content`` reconstruction or the labelled plaintext digest.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from nexus.agent import build_context, run_turn
from nexus.crypto import get_cipher
from nexus.db import Database
from nexus.providers import (
    extract_delta,
    lower_reasoning_fields,
    merge_reasoning_details,
    sanitize_reasoning_details,
)
from nexus.runs import Run
from nexus.routes.chats import _public_message


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    yield database
    await database.close()


# --------------------------------------------------------------------------
# Capture: extract_delta + detail accumulation
# --------------------------------------------------------------------------


def test_extract_delta_prefers_reasoning_content_and_sanitizes_details():
    decoded = extract_delta(
        {
            "choices": [
                {
                    "delta": {
                        "content": "hi",
                        "reasoning": "scalar loses",
                        "reasoning_content": "scalar wins",
                        "reasoning_details": [
                            {"type": "reasoning.encrypted", "data": "blob", "index": 0},
                            {"type": "mystery", "text": "dropped"},
                            {"type": "reasoning.text", "text": 42},
                            "not-a-dict",
                        ],
                    },
                    "finish_reason": None,
                }
            ]
        }
    )
    assert decoded.text == "hi"
    assert decoded.reasoning == "scalar wins"
    assert decoded.reasoning_field == "reasoning_content"
    assert decoded.reasoning_details == [{"type": "reasoning.encrypted", "data": "blob", "index": 0}]


def test_merge_consecutive_text_and_late_signature():
    merged = merge_reasoning_details(
        [],
        [
            {"type": "reasoning.text", "text": "Let me ", "index": 0, "id": "r1"},
            {"type": "reasoning.text", "text": "think.", "index": 0, "id": "r1", "signature": "sig-1"},
        ],
    )
    assert merged == [
        {
            "type": "reasoning.text",
            "text": "Let me think.",
            "index": 0,
            "id": "r1",
            "signature": "sig-1",
        }
    ]


def test_merge_never_merges_encrypted_or_conflicting_deltas():
    merged = merge_reasoning_details(
        [],
        [
            {"type": "reasoning.encrypted", "data": "blob-", "index": 0},
            {"type": "reasoning.encrypted", "data": "blob-2", "index": 0},
            {"type": "reasoning.text", "text": "a", "index": 1},
            {"type": "reasoning.text", "text": "b", "index": 2},
        ],
    )
    assert [entry["type"] for entry in merged] == [
        "reasoning.encrypted",
        "reasoning.encrypted",
        "reasoning.text",
        "reasoning.text",
    ]
    assert sanitize_reasoning_details([{"type": "reasoning.encrypted"}]) == []


def test_lower_reasoning_fields_native_and_gated():
    record = {
        "reasoning": "plan",
        "reasoning_field": "reasoning",
        "reasoning_details": [
            {"type": "reasoning.text", "text": "plan", "signature": "sig", "index": 0},
            {"type": "summary", "summary": "bare", "index": 3},
        ],
    }
    native = lower_reasoning_fields(record, native=True)
    assert native["reasoning"] == "plan"
    # OpenRouter details replay unmodified (index kept); bare Kimi-dialect
    # entries lose their stream-only index.
    assert native["reasoning_details"][0]["index"] == 0
    assert "index" not in native["reasoning_details"][1]

    assert lower_reasoning_fields(record, native=False) == {}
    assert lower_reasoning_fields(record, native=False, deepseek_plain=True) == {
        "reasoning_content": "plan"
    }
    # Details-only native replay carries no scalar field.
    encrypted_only = lower_reasoning_fields(
        {"reasoning": "", "reasoning_field": None, "reasoning_details": record["reasoning_details"][:1]},
        native=True,
    )
    assert set(encrypted_only) == {"reasoning_details"}


# --------------------------------------------------------------------------
# Replay across turns
# --------------------------------------------------------------------------

_STEPS = [
    {
        "text": "",
        "reasoning": "first plan",
        "reasoning_field": "reasoning",
        "reasoning_details": [
            {"type": "reasoning.text", "text": "first plan", "signature": "sig-1", "index": 0}
        ],
        "tool_call_ids": ["call_1"],
    },
    {
        "text": "",
        "reasoning": "",
        "reasoning_field": None,
        "reasoning_details": [{"type": "reasoning.encrypted", "data": "opaque-blob", "index": 0}],
        "tool_call_ids": ["call_2"],
    },
]

_TOOLS = [
    {"id": "call_1", "name": "sandbox", "args": {"command": "ls"}, "ok": True, "summary": "ls", "output": "a.txt"},
    {"id": "call_2", "name": "sandbox", "args": {"command": "pwd"}, "ok": True, "summary": "pwd", "output": "/workspace"},
]


async def _seed(db):
    chat = await db.create_chat("Replay")
    await db.add_message(chat["id"], "user", "Do the thing")
    assistant = await db.add_message(chat["id"], "assistant", "")
    await db.update_message(
        assistant["id"],
        "Done.",
        "first plan",
        _TOOLS,
        model="anthropic/claude-sonnet-4.6",
        provider="openrouter",
        reasoning_steps=_STEPS,
    )
    return chat["id"]


async def test_build_context_native_replay_same_model(db):
    chat_id = await _seed(db)
    context = await build_context(
        db, chat_id, target_provider="openrouter", target_model_id="anthropic/claude-sonnet-4.6"
    )
    tool_groups = [m for m in context if m.get("tool_calls")]
    assert len(tool_groups) == 2
    # Original call ids preserved; reasoning on the producing message.
    assert tool_groups[0]["tool_calls"][0]["id"] == "call_1"
    assert tool_groups[0]["reasoning"] == "first plan"
    assert tool_groups[0]["reasoning_details"] == _STEPS[0]["reasoning_details"]
    assert tool_groups[1]["tool_calls"][0]["id"] == "call_2"
    assert tool_groups[1]["reasoning_details"] == _STEPS[1]["reasoning_details"]
    assert "reasoning_content" not in tool_groups[1]
    # Interleaving preserved: second reasoning comes after the first result.
    roles = [m["role"] for m in context]
    assert roles == ["user", "assistant", "tool", "assistant", "tool", "assistant"]
    final = context[-1]
    assert final["content"] == "Done."
    assert "Previous turn reasoning" not in final["content"]


async def test_build_context_cross_model_drops_native_fields(db):
    chat_id = await _seed(db)
    context = await build_context(
        db, chat_id, target_provider="nim", target_model_id="nvidia/nemotron-3.5-super-vl-120b-a12b"
    )
    for message in context:
        assert "reasoning_details" not in message
        assert "reasoning_content" not in message
    final = context[-1]
    assert "first plan" in final["content"]
    assert "Done." in final["content"]


async def test_build_context_deepseek_target_reconstructs_reasoning_content(db):
    chat_id = await _seed(db)
    context = await build_context(
        db, chat_id, target_provider="openrouter", target_model_id="deepseek/deepseek-v4-flash"
    )
    tool_groups = [m for m in context if m.get("tool_calls")]
    assert tool_groups[0]["reasoning_content"] == "first plan"
    assert "reasoning_details" not in tool_groups[0]
    assert context[-1]["content"] == "Done."


def test_public_message_strips_reasoning_steps():
    public = _public_message(
        {
            "id": "m1",
            "reasoning": "visible",
            "reasoning_steps": [{"reasoning_details": [{"type": "reasoning.encrypted", "data": "x"}]}],
            "versions": [{"id": "v1", "reasoning_steps": [{"text": "t"}]}],
        }
    )
    assert "reasoning_steps" not in public
    assert "reasoning_steps" not in public["versions"][0]
    assert public["reasoning"] == "visible"


async def test_reasoning_steps_encrypted_at_rest_and_round_trip(db, tmp_path):
    chat_id = await _seed(db)
    conn = sqlite3.connect(tmp_path / "nexus.db")
    raw = conn.execute("SELECT reasoning_steps FROM message_versions").fetchone()[0]
    conn.close()
    assert "opaque-blob" not in raw
    assert "sig-1" not in raw

    nodes = await db.path_nodes(chat_id)
    assistant_node = next(node for node in nodes if node["role"] == "assistant")
    assert assistant_node["reasoning_steps"] == _STEPS


# --------------------------------------------------------------------------
# Intra-turn: reasoning rides back on the tool-call message verbatim
# --------------------------------------------------------------------------


class _CapturingClient:
    def __init__(self):
        self.calls = 0
        self.seen: list[list[dict]] = []

    async def stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        self.seen.append(list(messages))
        if self.calls == 1:
            yield {
                "choices": [
                    {
                        "delta": {
                            "reasoning_content": "thinking about the goal",
                            "reasoning_details": [
                                {"type": "reasoning.encrypted", "data": "blob-", "index": 0}
                            ],
                        },
                        "finish_reason": None,
                    }
                ]
            }
            yield {
                "choices": [
                    {
                        "delta": {
                            "reasoning_details": [
                                {"type": "reasoning.encrypted", "data": "blob-2", "index": 0}
                            ],
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_goal",
                                    "function": {
                                        "name": "set_goal",
                                        "arguments": json.dumps({"goal": "Ship it"}),
                                    },
                                }
                            ],
                        },
                        "finish_reason": None,
                    }
                ]
            }
            yield {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
            return
        yield {"choices": [{"delta": {"content": "Done."}, "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


async def test_run_turn_echoes_reasoning_on_tool_call_and_stores_steps(db, monkeypatch):
    from nexus import agent
    from nexus.tools.base import load_builtin_tools

    load_builtin_tools()
    chat = await db.create_chat("Steps")
    await db.add_message(chat["id"], "user", "Set the goal")
    assistant = await db.add_message(chat["id"], "assistant", "")
    client = _CapturingClient()

    resolved = SimpleNamespace(
        provider=SimpleNamespace(id="openrouter", label="OpenRouter"),
        name="DeepSeek V4 Flash",
        model_id="deepseek/deepseek-v4-flash",
        key="test",
        supports_tools=True,
        supports_vision=False,
        account_label="Test key",
        account_id="acc_1",
    )

    async def fake_resolve(*args, **kwargs):
        return resolved

    monkeypatch.setattr(agent, "resolve_provider", fake_resolve)
    monkeypatch.setattr(agent, "StreamClient", lambda *args, **kwargs: client)

    events: list[dict] = []

    async def emit(event):
        events.append(event)

    await run_turn(
        db,
        chat["id"],
        assistant["id"],
        emit,
        Run(chat_id=chat["id"], message_id=assistant["id"]),
    )

    # Second provider call must carry the first step's reasoning verbatim on
    # the assistant tool-call message (the DeepSeek/Claude hard requirement).
    second_call = client.seen[1]
    tool_message = next(m for m in second_call if m.get("tool_calls"))
    assert tool_message["reasoning_content"] == "thinking about the goal"
    assert tool_message["reasoning_details"] == [
        {"type": "reasoning.encrypted", "data": "blob-", "index": 0},
        {"type": "reasoning.encrypted", "data": "blob-2", "index": 0},
    ]
    assert tool_message["tool_calls"][0]["id"] == "call_goal"

    stored = await db.get_message(assistant["id"])
    assert stored["reasoning"] == "thinking about the goal"
    steps = stored["reasoning_steps"]
    assert steps[0]["tool_call_ids"] == ["call_goal"]
    assert steps[0]["reasoning_field"] == "reasoning_content"
    assert len(steps[0]["reasoning_details"]) == 2
    assert steps[-1]["text"] == "Done."
