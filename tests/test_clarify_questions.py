"""Clarifying questions: ask_questions tool, pending state, answer routes."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from nexus import agent
from nexus.agent import build_context, run_turn
from nexus.crypto import get_cipher
from nexus.db import Database
from nexus.routes import chats
from nexus.runs import Run, RunRegistry
from nexus.tools.base import ToolContext, execute, load_builtin_tools
from nexus.tools.clarify import (
    format_answers_text,
    normalize_questions,
    validate_answers,
)

QUESTIONS = [
    {
        "id": "scope",
        "header": "Scope",
        "question": "How much should the first version include?",
        "options": [
            {"id": "mvp", "label": "MVP only", "description": "Just the core list."},
            {"id": "full", "label": "Full version"},
        ],
        "allow_multiple": False,
        "allow_free_text": True,
    },
    {
        "id": "extras",
        "question": "Anything else for v1?",
        "options": [
            {"id": "sync", "label": "Sync"},
            {"id": "export", "label": "Export"},
        ],
        "allow_multiple": True,
        "allow_free_text": False,
        "required": False,
    },
]


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    yield database
    await database.close()


def test_normalize_questions_accepts_and_normalizes():
    normalized, error = normalize_questions(QUESTIONS)
    assert error is None
    assert normalized is not None
    assert normalized[0]["header"] == "Scope"
    assert normalized[0]["options"][0]["description"] == "Just the core list."
    assert normalized[0]["required"] is True
    assert normalized[1]["required"] is False


def test_normalize_questions_accepts_opencode_aliases():
    normalized, error = normalize_questions(
        [
            {
                "id": "mode",
                "question": "Which mode?",
                "multiple": True,
                "custom": False,
                "options": [{"id": "a", "label": "A"}],
            }
        ]
    )
    assert error is None
    assert normalized is not None
    assert normalized[0]["allow_multiple"] is True
    assert normalized[0]["allow_free_text"] is False


@pytest.mark.parametrize(
    "raw",
    [
        [],
        "nope",
        [{"id": "scope"}],  # missing question text
        [{"id": "Bad Id!", "question": "Q?"}],
        [
            {"id": "dup", "question": "One?"},
            {"id": "dup", "question": "Two?"},
        ],
        [
            {
                "id": "q",
                "question": "Q?",
                "options": [
                    {"id": "a", "label": "A"},
                    {"id": "a", "label": "Again"},
                ],
            }
        ],
        [{"id": "q", "question": "Q?", "options": [{"id": "a", "label": ""}]}],
        [{"id": "q", "question": "Q?", "options": [], "allow_free_text": False}],
    ],
)
def test_normalize_questions_rejects_invalid(raw):
    normalized, error = normalize_questions(raw)
    assert normalized is None
    assert error


def test_normalize_questions_rejects_too_many():
    raw = [{"id": f"q{i}", "question": f"Question {i}?"} for i in range(7)]
    normalized, error = normalize_questions(raw)
    assert normalized is None
    assert error is not None and "at most 6" in error


def test_validate_answers_happy_path_and_formatting():
    questions, _ = normalize_questions(QUESTIONS)
    answers, error = validate_answers(
        questions,
        [
            {
                "question_id": "scope",
                "selected_option_ids": ["mvp"],
                "free_text": "Keep it tiny",
            },
            {"question_id": "extras", "selected_option_ids": ["sync", "export"]},
        ],
    )
    assert error is None
    assert answers is not None
    assert answers[0]["selected_labels"] == ["MVP only"]
    text = format_answers_text(questions, answers)
    assert "Q: How much should the first version include?" in text
    assert "A: MVP only; Keep it tiny" in text
    assert "A: Sync; Export" in text


@pytest.mark.parametrize(
    "answers",
    [
        [],  # required question unanswered
        [{"question_id": "scope", "selected_option_ids": ["mvp", "full"]}],  # single only
        [{"question_id": "scope", "selected_option_ids": ["nope"]}],
        [{"question_id": "scope", "free_text": "x"}, {"question_id": "ghost"}],
        [
            {"question_id": "scope", "selected_option_ids": ["mvp"]},
            {"question_id": "extras", "free_text": "not allowed here"},
        ],
    ],
)
def test_validate_answers_rejects_invalid(answers):
    questions, _ = normalize_questions(QUESTIONS)
    normalized, error = validate_answers(questions, answers)
    assert normalized is None
    assert error


async def test_tool_persists_pending_set_on_the_node(db):
    load_builtin_tools()
    chat = await db.create_chat("Pending")
    await db.add_message(chat["id"], "user", "Build me a thing")
    assistant = await db.add_message(chat["id"], "assistant", "", status="streaming")
    node_id = assistant["active_version_id"]

    result = await execute(
        "ask_questions",
        json.dumps({"questions": QUESTIONS}),
        ToolContext(
            chat_id=chat["id"],
            db=db,
            message_id=assistant["id"],
            node_id=node_id,
        ),
    )

    assert result.ok is True
    assert result.awaiting_user is True
    pending = await db.get_pending_questions(chat["id"])
    assert pending is not None
    assert pending["id"] == result.data["set_id"]
    assert pending["node_id"] == node_id
    assert [q["id"] for q in pending["questions"]] == ["scope", "extras"]

    stored = await db.get_message_version(node_id)
    assert stored["questions"]["status"] == "pending"

    # Invalid payloads fail as ordinary tool errors the model can retry from.
    bad = await execute(
        "ask_questions",
        json.dumps({"questions": []}),
        ToolContext(chat_id=chat["id"], db=db, node_id=node_id),
    )
    assert bad.ok is False
    assert bad.awaiting_user is False


class _AskClient:
    """First step asks questions; a second step (if ever reached) answers."""

    def __init__(self):
        self.calls = 0

    async def stream(self, messages, tools=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield {"choices": [{"delta": {"content": "Two quick things:"}, "finish_reason": None}]}
            yield {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_q",
                                    "function": {
                                        "name": "ask_questions",
                                        "arguments": json.dumps({"questions": QUESTIONS}),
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
        yield {"choices": [{"delta": {"content": "Should not reach here"}, "finish_reason": None}]}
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


async def test_run_turn_pauses_awaiting_user(db, monkeypatch):
    load_builtin_tools()
    chat = await db.create_chat("Pause")
    await db.add_message(chat["id"], "user", "Build me a thing")
    assistant = await db.add_message(chat["id"], "assistant", "", status="streaming")

    async def fake_resolve(*args, **kwargs):
        return _fake_resolved()

    monkeypatch.setattr(agent, "resolve_provider", fake_resolve)
    client = _AskClient()
    monkeypatch.setattr(agent, "StreamClient", lambda *args, **kwargs: client)

    events: list[dict] = []

    async def emit(event):
        events.append(event)

    await run_turn(
        db,
        chat["id"],
        assistant["id"],
        emit,
        Run(chat_id=chat["id"], message_id=assistant["id"], node_id=assistant["active_version_id"]),
    )

    assert client.calls == 1  # the loop did not continue to a second step
    question_events = [event for event in events if event["type"] == "question"]
    assert len(question_events) == 1
    assert [q["id"] for q in question_events[0]["questions"]] == ["scope", "extras"]

    done = next(event for event in events if event["type"] == "done")
    assert done["status"] == "awaiting_user"
    assert done["awaiting_user"] is True
    assert done["questions"]["status"] == "pending"
    assert done["content"] == "Two quick things:"

    stored = await db.get_message(assistant["id"])
    node = await db.get_message_version(assistant["active_version_id"])
    assert node["status"] == "awaiting_user"
    assert stored["questions"]["status"] == "pending"
    assert stored["tool_events"][0]["name"] == "ask_questions"
    assert stored["tool_events"][0]["data"]["questions"][0]["id"] == "scope"

    pending = await db.get_pending_questions(chat["id"])
    assert pending is not None and pending["id"] == done["questions"]["id"]


async def test_context_replays_answers_on_the_ask_call(db):
    questions, _ = normalize_questions(QUESTIONS)
    chat = await db.create_chat("Replay")
    await db.add_message(chat["id"], "user", "Build me a thing")
    assistant = await db.add_message(chat["id"], "assistant", "Two quick things:")
    answers = [
        {
            "question_id": "scope",
            "selected_option_ids": ["full"],
            "selected_labels": ["Full version"],
            "free_text": "",
        },
        {
            "question_id": "extras",
            "selected_option_ids": [],
            "selected_labels": [],
            "free_text": "",
        },
    ]
    await db.update_message(
        assistant["id"],
        "Two quick things:",
        "",
        [
            {
                "id": "call_q",
                "name": "ask_questions",
                "args": {"questions": QUESTIONS},
                "ok": True,
                "summary": "Asked 2 clarifying questions",
                "output": "Shown 2 clarifying questions to the user.",
                "data": {"set_id": "q1", "questions": questions, "awaiting_user": True},
            }
        ],
        questions={"id": "q1", "status": "answered", "questions": questions, "answers": answers},
        status="awaiting_user",
    )
    await db.add_message(
        chat["id"],
        "user",
        format_answers_text(questions, answers),
        answers=answers,
    )

    context = await build_context(db, chat["id"])
    tool_messages = [message for message in context if message["role"] == "tool"]
    assert tool_messages and "Full version" in tool_messages[0]["content"]
    assert "answered the clarifying questions" in tool_messages[0]["content"]


# --------------------------------------------------------------------- routes


@pytest.fixture
async def ctx(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(chats.router)
    database = Database(tmp_path / "nexus.db", cipher=get_cipher())
    await database.connect()
    app.state.db = database
    app.state.runs = RunRegistry()

    resolved = _fake_resolved()

    async def fake_resolve_selection(db_, provider, model, **kwargs):
        return ("nim", "fake/model")

    async def fake_resolve_provider(db_, provider, model):
        return resolved

    async def fake_run_turn(db_, chat_id, message_id, emit, state, **kwargs):
        await emit({"type": "delta", "text": "Working on it."})
        await emit(
            {
                "type": "done",
                "message_id": message_id,
                "content": "Working on it.",
                "reasoning": "",
                "tool_events": [],
                "duration_ms": 1,
                "status": "complete",
            }
        )

    monkeypatch.setattr(chats, "resolve_selection", fake_resolve_selection)
    monkeypatch.setattr(chats, "resolve_provider", fake_resolve_provider)
    monkeypatch.setattr(chats, "run_turn", fake_run_turn)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield SimpleNamespace(http=http, db=database, app=app)
    await database.close()


async def _seed_pending(ctx, title="Questions chat"):
    chat = await ctx.db.create_chat(title, model="fake/model", provider="nim")
    await ctx.db.add_message(chat["id"], "user", "Build me a thing")
    assistant = await ctx.db.add_message(
        chat["id"], "assistant", "Two quick things:", status="awaiting_user"
    )
    questions, _ = normalize_questions(QUESTIONS)
    payload = {"id": "qset1", "status": "pending", "questions": questions}
    await ctx.db.set_questions(assistant["active_version_id"], payload)
    return chat, assistant


async def test_chat_payload_exposes_pending_questions(ctx):
    chat, assistant = await _seed_pending(ctx)
    body = (await ctx.http.get(f"/api/chats/{chat['id']}")).json()
    assert body["pending_questions"]["id"] == "qset1"
    asking = body["messages"][-1]
    assert asking["id"] == assistant["id"]
    assert asking["questions"]["status"] == "pending"
    assert asking["status"] == "awaiting_user"


async def test_discard_questions_endpoint(ctx):
    chat, assistant = await _seed_pending(ctx)

    wrong = await ctx.http.post(f"/api/chats/{chat['id']}/questions/other/discard")
    assert wrong.status_code == 409

    response = await ctx.http.post(f"/api/chats/{chat['id']}/questions/qset1/discard")
    assert response.status_code == 200
    assert response.json()["pending_questions"] is None
    assert response.json()["questions"]["status"] == "discarded"

    assert await ctx.db.get_pending_questions(chat["id"]) is None
    node = await ctx.db.get_message_version(assistant["active_version_id"])
    assert node["questions"]["status"] == "discarded"

    again = await ctx.http.post(f"/api/chats/{chat['id']}/questions/qset1/discard")
    assert again.status_code == 409


async def test_answer_endpoint_validates_then_starts_turn(ctx):
    chat, assistant = await _seed_pending(ctx)

    incomplete = await ctx.http.post(
        f"/api/chats/{chat['id']}/questions/qset1/answer",
        json={"answers": []},
    )
    assert incomplete.status_code == 400
    assert await ctx.db.get_pending_questions(chat["id"]) is not None

    response = await ctx.http.post(
        f"/api/chats/{chat['id']}/questions/qset1/answer",
        json={
            "answers": [
                {"question_id": "scope", "selected_option_ids": ["mvp"], "free_text": ""}
            ]
        },
    )
    assert response.status_code == 200
    assert "Working on it." in response.text

    assert await ctx.db.get_pending_questions(chat["id"]) is None
    node = await ctx.db.get_message_version(assistant["active_version_id"])
    assert node["questions"]["status"] == "answered"
    assert node["questions"]["answers"][0]["selected_labels"] == ["MVP only"]

    path = await ctx.db.path_nodes(chat["id"])
    answer_user = path[-2]
    assert answer_user["role"] == "user"
    assert "A: MVP only" in answer_user["content"]
    assert answer_user["answers"][0]["selected_option_ids"] == ["mvp"]
    assert path[-1]["role"] == "assistant"


async def test_plain_send_supersedes_pending_questions(ctx):
    chat, assistant = await _seed_pending(ctx)
    response = await ctx.http.post(
        f"/api/chats/{chat['id']}/messages",
        json={"content": "Never mind, just do it"},
    )
    assert response.status_code == 200
    assert await ctx.db.get_pending_questions(chat["id"]) is None
    node = await ctx.db.get_message_version(assistant["active_version_id"])
    assert node["questions"]["status"] == "superseded"


async def test_edit_resend_discards_pending_questions(ctx):
    chat, assistant = await _seed_pending(ctx)
    user_node = (await ctx.db.path_nodes(chat["id"]))[0]
    response = await ctx.http.post(
        f"/api/chats/{chat['id']}/nodes/{user_node['id']}/edit-resend",
        json={"content": "Build me a different thing"},
    )
    assert response.status_code == 200
    assert await ctx.db.get_pending_questions(chat["id"]) is None
    node = await ctx.db.get_message_version(assistant["active_version_id"])
    assert node["questions"]["status"] == "discarded"
