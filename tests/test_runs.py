"""Backend-owned runs: sequencing, replay, cancellation, and recovery."""

from __future__ import annotations

import asyncio
from collections import deque

import pytest
from cryptography.fernet import Fernet

from nexus.crypto import Cipher
from nexus.db import Database
from nexus.runs import Run, RunConflict, RunRegistry


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "nexus.db", cipher=Cipher(Fernet.generate_key()))
    await database.connect()
    yield database
    await database.close()


async def test_events_get_monotonic_sequence_numbers():
    run = Run(chat_id="c", message_id="m")
    first = await run.emit({"type": "meta", "message_id": "m"})
    second = await run.emit({"type": "delta", "text": "Hel"})
    third = await run.emit({"type": "delta", "text": "lo"})
    assert [first["seq"], second["seq"], third["seq"]] == [1, 2, 3]
    assert run.content == "Hello"
    assert run.seq == 3


async def test_replay_returns_events_after_the_cursor():
    run = Run(chat_id="c", message_id="m")
    await run.emit({"type": "meta", "message_id": "m"})
    await run.emit({"type": "delta", "text": "one"})
    await run.emit({"type": "delta", "text": "two"})

    replay, queue = run.subscribe(after=1)
    run.unsubscribe(queue)
    assert [event["seq"] for event in replay] == [2, 3]
    assert "".join(event.get("text", "") for event in replay) == "onetwo"


async def test_zero_cursor_gets_a_snapshot_instead_of_every_delta():
    run = Run(chat_id="c", message_id="m")
    await run.emit({"type": "delta", "text": "partial "})
    await run.emit({"type": "delta", "text": "answer"})
    await run.emit({"type": "tool_call", "id": "t1", "name": "search", "args": {"q": "x"}})

    replay, queue = run.subscribe(after=0)
    run.unsubscribe(queue)
    assert len(replay) == 1
    snapshot = replay[0]
    assert snapshot["type"] == "snapshot"
    assert snapshot["content"] == "partial answer"
    assert snapshot["tool_events"][0]["name"] == "search"
    assert snapshot["seq"] == 3


async def test_cursor_outside_the_retained_window_falls_back_to_a_snapshot():
    run = Run(chat_id="c", message_id="m")
    run.events = deque(maxlen=2)
    await run.emit({"type": "delta", "text": "a"})
    await run.emit({"type": "delta", "text": "b"})
    await run.emit({"type": "delta", "text": "c"})

    replay, queue = run.subscribe(after=1)
    run.unsubscribe(queue)
    assert [event["type"] for event in replay] == ["snapshot"]
    assert replay[0]["content"] == "abc"


async def test_live_subscribers_receive_new_events():
    run = Run(chat_id="c", message_id="m")
    _, queue = run.subscribe(after=0)
    await run.emit({"type": "delta", "text": "live"})
    event = await asyncio.wait_for(queue.get(), timeout=1)
    run.unsubscribe(queue)
    assert event["type"] == "delta"
    assert event["text"] == "live"


async def test_terminal_run_replays_a_done_event_and_closes_subscribers():
    run = Run(chat_id="c", message_id="m")
    await run.emit({"type": "delta", "text": "finished"})
    await run.finish("done")

    replay, queue = run.subscribe(after=0)
    assert replay[0]["type"] == "snapshot"
    assert replay[-1]["type"] == "done"
    assert replay[-1]["status"] == "done"
    assert queue.get_nowait() is None


async def test_registry_rejects_a_second_run_for_the_same_chat():
    registry = RunRegistry()
    run = await registry.create(None, "chat", "message")
    assert registry.active_for_chat("chat") is run
    with pytest.raises(RunConflict):
        await registry.create(None, "chat", "other")
    await run.finish("done")
    assert registry.active_for_chat("chat") is None


async def test_registry_cancel_sets_the_run_event():
    registry = RunRegistry()
    run = await registry.create(None, "chat", "message")
    assert registry.cancel_chat("chat")
    assert run.cancel.is_set()
    assert not registry.cancel_chat("missing")


async def test_run_turn_style_done_event_sets_terminal_status():
    run = Run(chat_id="c", message_id="m")
    await run.emit(
        {
            "type": "done",
            "message_id": "m",
            "content": "final",
            "reasoning": "",
            "tool_events": [],
            "duration_ms": 12,
            "status": "complete",
        }
    )
    assert run.status == "complete"
    assert run.content == "final"
    assert run.done_emitted


async def test_progress_persistence_keeps_the_version_streaming(db):
    chat = await db.create_chat("Progress")
    message = await db.add_message(chat["id"], "assistant", "", status="streaming")
    await db.save_message_progress(
        message["id"],
        "partial text",
        "thinking",
        [{"id": "t1", "name": "search", "args": {}, "status": "done"}],
        duration_ms=1200,
    )
    stored = await db.get_message(message["id"])
    assert stored["content"] == "partial text"
    assert stored["status"] == "streaming"
    assert stored["versions"][0]["status"] == "streaming"
    assert stored["tool_events"][0]["name"] == "search"


async def test_connect_marks_orphaned_streaming_versions_interrupted(tmp_path):
    path = tmp_path / "nexus.db"
    cipher = Cipher(Fernet.generate_key())
    first = Database(path, cipher=cipher)
    await first.connect()
    chat = await first.create_chat("Restart")
    message = await first.add_message(chat["id"], "assistant", "half an answer", status="streaming")
    await first.close()

    second = Database(path, cipher=cipher)
    await second.connect()
    try:
        stored = await second.get_message(message["id"])
        assert stored["content"] == "half an answer"
        assert stored["status"] == "interrupted"
        assert stored["versions"][0]["status"] == "interrupted"
    finally:
        await second.close()


async def test_finish_preserves_the_status_from_an_emitted_done_event():
    run = Run(chat_id="c", message_id="m")
    await run.emit(
        {
            "type": "done",
            "message_id": "m",
            "content": "done",
            "reasoning": "",
            "tool_events": [],
            "duration_ms": 10,
            "status": "complete",
        }
    )
    await run.finish("done")
    assert run.status == "complete"
    replay, _ = run.subscribe(after=0)
    assert replay[0]["status"] == "complete"
    assert replay[-1]["status"] == "complete"


async def test_snapshot_reports_streaming_while_the_run_is_running():
    run = Run(chat_id="c", message_id="m")
    await run.emit({"type": "delta", "text": "partial"})
    replay, queue = run.subscribe(after=0)
    run.unsubscribe(queue)
    assert replay[0]["type"] == "snapshot"
    assert replay[0]["status"] == "streaming"
