"""Context rebuilding for turns that continue earlier tool work."""

from __future__ import annotations

import copy
import json
import logging
from types import SimpleNamespace

import pytest

from nexus import agent
from nexus.agent import build_context, run_turn
from nexus.crypto import get_cipher
from nexus.db import Database
from nexus.prompt import system_prompt
from nexus.providers import ProviderError
from nexus.runs import Run


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    yield database
    await database.close()


async def test_build_context_replays_tool_calls_results_and_reasoning(db):
    chat = await db.create_chat("Metrolist", goal="Fix the stutter")
    await db.add_message(chat["id"], "user", "Debug the word-timed lyrics stutter")
    assistant = await db.add_message(chat["id"], "assistant", "")
    await db.update_message(
        assistant["id"],
        "I found the animation path.",
        "The seek-back path looks like a cold-cache cost.",
        [
            {
                "id": "call_1",
                "name": "sandbox",
                "args": {"command": "git checkout v0.14.1"},
                "ok": True,
                "summary": "Ran git checkout",
                "output": "HEAD is now at v0.14.1",
            },
            {
                "id": "call_2",
                "name": "read_file",
                "args": {"path": "LyricsAnimation.kt"},
                "ok": True,
                "summary": "Read LyricsAnimation.kt",
                # Older rows have no ``output``: the summary/data fallback must
                # still prove the read already happened.
                "data": {"files": [{"name": "LyricsAnimation.kt", "path": "LyricsAnimation.kt"}]},
            },
        ],
    )

    context = await build_context(db, chat["id"], {"current-assistant"})

    assert context[0] == {"role": "user", "content": "Debug the word-timed lyrics stutter"}

    call_message = context[1]
    assert call_message["role"] == "assistant"
    assert call_message["content"] is None
    calls = call_message["tool_calls"]
    assert [call["function"]["name"] for call in calls] == ["sandbox", "read_file"]
    assert [call["function"]["arguments"] for call in calls] == [
        '{"command": "git checkout v0.14.1"}',
        '{"path": "LyricsAnimation.kt"}',
    ]

    tool_messages = context[2:4]
    assert [message["role"] for message in tool_messages] == ["tool", "tool"]
    assert [message["tool_call_id"] for message in tool_messages] == [call["id"] for call in calls]
    assert tool_messages[0]["content"] == "HEAD is now at v0.14.1"
    assert "Read LyricsAnimation.kt" in tool_messages[1]["content"]
    assert "LyricsAnimation.kt" in tool_messages[1]["content"]

    final = context[4]
    assert final["role"] == "assistant"
    assert "cold-cache cost" in final["content"]
    assert "I found the animation path." in final["content"]
    assert final["content"].index("cold-cache") < final["content"].index("I found")


async def test_build_context_skips_the_message_being_continued(db):
    chat = await db.create_chat("Continue", "")
    user = await db.add_message(chat["id"], "user", "Do the thing")
    assistant = await db.add_message(chat["id"], "assistant", "half done")
    await db.update_message(assistant["id"], "half done", "thinking")

    context = await build_context(db, chat["id"], {assistant["id"]})

    assert context == [{"role": "user", "content": "Do the thing"}]
    assert user["id"] != assistant["id"]


async def test_build_context_does_not_start_with_an_orphan_tool_result(db):
    chat = await db.create_chat("Window", "")
    for index in range(40):
        await db.add_message(chat["id"], "user", f"question {index}")
        await db.add_message(chat["id"], "assistant", f"answer {index}")
    assistant = await db.add_message(chat["id"], "assistant", "used tools")
    await db.update_message(
        assistant["id"],
        "used tools",
        "",
        [
            {"id": "call_a", "name": "sandbox", "args": {"command": "ls"}, "output": "a"},
            {"id": "call_b", "name": "sandbox", "args": {"command": "pwd"}, "output": "b"},
        ],
    )

    context = await build_context(db, chat["id"])

    assert context[0]["role"] != "tool"


def test_prompt_carries_live_goal_and_tasks_across_turns():
    prompt = system_prompt(
        goal="Fix the Metrolist stutter",
        tasks=[
            {"id": "t1", "title": "Locate the lyrics code", "detail": "", "status": "done"},
            {
                "id": "t2",
                "title": "Debug the stutter",
                "detail": "check cache",
                "status": "in_progress",
            },
        ],
    )

    assert "## Current goal and tasks" in prompt
    assert "Fix the Metrolist stutter" in prompt
    assert "[done] Locate the lyrics code" in prompt
    assert "[in_progress] Debug the stutter — check cache" in prompt
    assert "Do not restart the research" in prompt


class _FakeClient:
    def __init__(self):
        self.calls = 0

    async def stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_goal",
                                    "function": {
                                        "name": "set_goal",
                                        "arguments": json.dumps({"goal": "Ship the fix"}),
                                    },
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            }
            yield {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
            return
        yield {"choices": [{"delta": {"content": "Done."}, "finish_reason": None}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


async def test_run_turn_stops_emitting_after_the_run_is_cancelled(db, monkeypatch):
    chat = await db.create_chat("Stop")
    await db.add_message(chat["id"], "user", "Keep going")
    assistant = await db.add_message(chat["id"], "assistant", "")
    run = Run(chat_id=chat["id"], message_id=assistant["id"])

    class FakeClient:
        async def stream(self, *args, **kwargs):
            yield {"choices": [{"delta": {"content": "one "}, "finish_reason": None}]}
            # The stop endpoint sets this between provider chunks.
            run.cancel.set()
            yield {"choices": [{"delta": {"content": "two"}, "finish_reason": None}]}
            yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    resolved = SimpleNamespace(
        provider=SimpleNamespace(id="nim", label="NVIDIA NIM"),
        name="Fake model",
        model_id="fake/model",
        key="test",
        supports_tools=True,
        supports_vision=False,
        account_label="Test key",
        account_id="acc_1",
    )

    async def fake_resolve(*args, **kwargs):
        return resolved

    monkeypatch.setattr(agent, "resolve_provider", fake_resolve)
    monkeypatch.setattr(agent, "StreamClient", lambda *args, **kwargs: FakeClient())

    events: list[dict] = []

    async def emit(event):
        events.append(event)

    await run_turn(db, chat["id"], assistant["id"], emit, run)

    done = next(event for event in events if event["type"] == "done")
    assert done["cancelled"] is True
    assert done["content"] == "one"
    assert not any(
        event["type"] == "delta" and event.get("text") == "two" for event in events
    )


async def test_run_turn_persists_tool_output_for_the_next_turn(db, monkeypatch):
    from nexus.tools.base import load_builtin_tools

    load_builtin_tools()
    chat = await db.create_chat("Metrolist")
    await db.add_message(chat["id"], "user", "Set the goal")
    assistant = await db.add_message(chat["id"], "assistant", "")

    resolved = SimpleNamespace(
        provider=SimpleNamespace(id="nim", label="NVIDIA NIM"),
        name="Fake model",
        model_id="fake/model",
        key="test",
        supports_tools=True,
        supports_vision=False,
        account_label="Test key",
        account_id="acc_1",
    )

    async def fake_resolve(*args, **kwargs):
        return resolved

    monkeypatch.setattr(agent, "resolve_provider", fake_resolve)
    monkeypatch.setattr(agent, "StreamClient", lambda *args, **kwargs: _FakeClient())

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

    stored = await db.get_message(assistant["id"])
    tool_event = stored["tool_events"][0]
    assert tool_event["name"] == "set_goal"
    assert "Ship the fix" in tool_event["output"]

    done = next(event for event in events if event["type"] == "done")
    assert "output" not in done["tool_events"][0]
    assert done["content"] == "Done."


class _MalformedToolClient:
    """First step emits a truncated (invalid JSON) tool call."""

    def __init__(self):
        self.calls = 0
        self.seen: list[list[dict]] = []

    async def stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        self.seen.append(copy.deepcopy(list(messages)))
        if self.calls == 1:
            yield {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_bad",
                                    "function": {
                                        "name": "set_goal",
                                        "arguments": '{"goal": "Ship',
                                    },
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            }
            yield {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}
            return
        yield {
            "choices": [
                {"delta": {"content": "Retrying with a smaller call."}, "finish_reason": None}
            ]
        }
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


def _fake_resolved():
    return SimpleNamespace(
        provider=SimpleNamespace(id="nim", label="NVIDIA NIM"),
        name="Fake model",
        model_id="fake/model",
        key="test",
        supports_tools=True,
        supports_vision=False,
        account_label="Test key",
        account_id="acc_1",
    )


async def test_run_turn_never_replays_malformed_tool_arguments(db, monkeypatch):
    from nexus.tools.base import load_builtin_tools

    load_builtin_tools()
    chat = await db.create_chat("Truncated call")
    await db.add_message(chat["id"], "user", "Set the goal")
    assistant = await db.add_message(chat["id"], "assistant", "")
    client = _MalformedToolClient()

    async def fake_resolve(*args, **kwargs):
        return _fake_resolved()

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

    # The second provider request must not carry the truncated blob: strict
    # providers (Vertex via OpenRouter) reject it with a terminal 400.
    second_call = client.seen[1]
    tool_message = next(m for m in second_call if m.get("tool_calls"))
    arguments = tool_message["tool_calls"][0]["function"]["arguments"]
    assert arguments == "{}"
    assert json.loads(arguments) == {}
    # The model still gets the JSON error (with a snippet) to self-correct.
    tool_result = next(m for m in second_call if m.get("role") == "tool")
    assert "Invalid JSON arguments for set_goal" in tool_result["content"]
    assert '{"goal": "Ship' in tool_result["content"]

    stored = await db.get_message(assistant["id"])
    assert stored["tool_events"][0]["ok"] is False
    assert stored["status"] == "complete"


async def test_run_turn_logs_provider_error_with_upstream_raw(db, monkeypatch, caplog):
    chat = await db.create_chat("Provider blew up")
    await db.add_message(chat["id"], "user", "Hello")
    assistant = await db.add_message(chat["id"], "assistant", "")

    class FailingClient:
        async def stream(self, *args, **kwargs):
            raise ProviderError(
                "OpenRouter (ZDR) returned HTTP 400: Provider returned error: vertex rejected it",
                code="request",
                provider="openrouter",
                account="OpenRouter ZDR",
                status=400,
                detail="Provider returned error: vertex rejected it",
                upstream_raw="vertex rejected it",
            )
            yield  # pragma: no cover - makes this an async generator

    async def fake_resolve(*args, **kwargs):
        return _fake_resolved()

    monkeypatch.setattr(agent, "resolve_provider", fake_resolve)
    monkeypatch.setattr(agent, "StreamClient", lambda *args, **kwargs: FailingClient())

    events: list[dict] = []

    async def emit(event):
        events.append(event)

    with caplog.at_level(logging.WARNING, logger="nexus.agent"):
        await run_turn(
            db,
            chat["id"],
            assistant["id"],
            emit,
            Run(chat_id=chat["id"], message_id=assistant["id"]),
        )

    assert "Provider error for chat" in caplog.text
    assert chat["id"] in caplog.text
    assert "vertex rejected it" in caplog.text

    error = next(event for event in events if event["type"] == "error")
    assert error["status"] == 400
    assert error["code"] == "request"
    assert error["upstream_raw"] == "vertex rejected it"
    assert "vertex rejected it" in error["detail"]

