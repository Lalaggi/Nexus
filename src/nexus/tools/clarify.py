"""Clarifying questions: pause the turn and ask the user structured questions.

Modeled on OpenCode's `question` tool (MIT): each question has a short
header, a prompt, and choices; multiple allows more than one choice; a
free-form answer is available unless the model opts out; dismissing the
questions cancels them. Nexus adaptations: questions persist on the asking
assistant node (branch-aware), answers are stored as structured metadata on
the answering user message, and the turn ends in an `awaiting_user` state
instead of blocking on a reply.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..db import new_id
from .base import Tool, ToolContext, ToolResult, register

log = logging.getLogger(__name__)

MAX_QUESTIONS = 6
MAX_OPTIONS = 8
MAX_HEADER_CHARS = 40
MAX_QUESTION_CHARS = 500
MAX_LABEL_CHARS = 120
MAX_DESCRIPTION_CHARS = 200
MAX_FREE_TEXT_CHARS = 2000

_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def normalize_questions(raw: Any) -> tuple[list[dict] | None, str | None]:
    """Validate and normalize an ``ask_questions`` payload.

    Returns ``(questions, None)`` or ``(None, error)``. Accepts OpenCode's
    ``multiple``/``custom`` aliases alongside the documented field names so
    a model emitting either dialect gets a usable question set.
    """
    if not isinstance(raw, list) or not raw:
        return None, "questions must be a non-empty array of questions."
    if len(raw) > MAX_QUESTIONS:
        return None, f"Ask at most {MAX_QUESTIONS} questions in one call; batch the most important ones."

    questions: list[dict] = []
    seen_ids: set[str] = set()
    for position, item in enumerate(raw):
        where = f"questions[{position}]"
        if not isinstance(item, dict):
            return None, f"{where} must be an object."
        qid = str(item.get("id") or "").strip().lower()
        if not qid or not _ID_PATTERN.fullmatch(qid):
            return None, f"{where}.id must be a short slug like \"scope\" or \"timeline\"."
        if qid in seen_ids:
            return None, f"Duplicate question id \"{qid}\"; question ids must be unique."
        seen_ids.add(qid)

        text = str(item.get("question") or "").strip()
        if not text:
            return None, f"{where} (\"{qid}\") needs a non-empty \"question\"."
        if len(text) > MAX_QUESTION_CHARS:
            return None, f"{where} (\"{qid}\") question is too long (max {MAX_QUESTION_CHARS} characters)."

        raw_options = item.get("options") or []
        if not isinstance(raw_options, list):
            return None, f"{where} (\"{qid}\") options must be an array."
        if len(raw_options) > MAX_OPTIONS:
            return None, f"{where} (\"{qid}\") has too many options (max {MAX_OPTIONS})."
        options: list[dict] = []
        seen_option_ids: set[str] = set()
        for opt_position, option in enumerate(raw_options):
            opt_where = f"{where}.options[{opt_position}]"
            if not isinstance(option, dict):
                return None, f"{opt_where} must be an object."
            oid = str(option.get("id") or "").strip().lower()
            if not oid or not _ID_PATTERN.fullmatch(oid):
                return None, f"{opt_where}.id must be a short slug like \"mvp\" or \"full\"."
            if oid in seen_option_ids:
                return None, f"Duplicate option id \"{oid}\" in question \"{qid}\"."
            seen_option_ids.add(oid)
            label = str(option.get("label") or "").strip()
            if not label:
                return None, f"{opt_where} (\"{oid}\") needs a non-empty \"label\"."
            if len(label) > MAX_LABEL_CHARS:
                return None, f"{opt_where} (\"{oid}\") label is too long (max {MAX_LABEL_CHARS} characters)."
            normalized_option: dict[str, Any] = {"id": oid, "label": label[:MAX_LABEL_CHARS]}
            description = str(option.get("description") or "").strip()
            if description:
                normalized_option["description"] = description[:MAX_DESCRIPTION_CHARS]
            options.append(normalized_option)

        allow_multiple = item.get("allow_multiple", item.get("multiple", False))
        allow_free_text = item.get("allow_free_text", item.get("custom", True))
        required = item.get("required", True)
        if not options and not allow_free_text:
            return None, f"{where} (\"{qid}\") needs options or free text."
        questions.append(
            {
                "id": qid,
                "header": str(item.get("header") or "").strip()[:MAX_HEADER_CHARS],
                "question": text[:MAX_QUESTION_CHARS],
                "options": options,
                "allow_multiple": bool(allow_multiple),
                "allow_free_text": bool(allow_free_text),
                "required": bool(required),
            }
        )
    return questions, None


def validate_answers(
    questions: list[dict], raw_answers: Any
) -> tuple[list[dict] | None, str | None]:
    """Validate submitted answers against the stored question set.

    Returns normalized answers in question order (each carrying the option
    labels snapshot, so later rendering/replay never depends on the asking
    turn still being around), or an error message for the API to return.
    """
    if not isinstance(raw_answers, list):
        return None, "answers must be an array."
    by_id = {str(q.get("id")): q for q in questions}
    submitted: dict[str, dict] = {}
    for entry in raw_answers:
        if not isinstance(entry, dict):
            return None, "Each answer must be an object."
        qid = str(entry.get("question_id") or entry.get("id") or "").strip()
        if qid not in by_id:
            return None, f"Unknown question \"{qid}\"."
        if qid in submitted:
            return None, f"Duplicate answer for \"{qid}\"."
        submitted[qid] = entry

    normalized: list[dict] = []
    for question in questions:
        qid = str(question["id"])
        entry = submitted.get(qid) or {}
        selected_raw = entry.get("selected_option_ids", entry.get("selected") or [])
        if selected_raw is None:
            selected_raw = []
        if isinstance(selected_raw, str):
            selected_raw = [selected_raw]
        if not isinstance(selected_raw, list):
            return None, f"Answer for \"{qid}\" must list selected option ids."
        option_labels = {str(o["id"]): str(o["label"]) for o in question.get("options") or []}
        selected: list[str] = []
        for oid in selected_raw:
            oid = str(oid).strip()
            if not oid or oid in selected:
                continue
            if oid not in option_labels:
                return None, f"Unknown option \"{oid}\" for question \"{qid}\"."
            selected.append(oid)
        if selected and not question.get("allow_multiple") and len(selected) > 1:
            return None, f"Question \"{qid}\" allows a single choice."

        free_text = str(entry.get("free_text") or "").strip()[:MAX_FREE_TEXT_CHARS]
        if free_text and not question.get("allow_free_text", True):
            return None, f"Question \"{qid}\" does not accept free text."

        if question.get("required", True) and not selected and not free_text:
            title = question.get("header") or question.get("question") or qid
            return None, f"An answer is required for \"{title}\"."

        normalized.append(
            {
                "question_id": qid,
                "selected_option_ids": selected,
                "selected_labels": [option_labels[oid] for oid in selected],
                "free_text": free_text,
            }
        )
    return normalized, None


def format_answers_text(questions: list[dict], answers: list[dict]) -> str:
    """Render answers as the answering user message's readable content."""
    by_id = {str(a.get("question_id")): a for a in answers}
    blocks: list[str] = []
    for question in questions:
        answer = by_id.get(str(question.get("id"))) or {}
        labels = [str(label) for label in (answer.get("selected_labels") or [])]
        free_text = str(answer.get("free_text") or "").strip()
        parts = list(labels)
        if free_text:
            parts.append(free_text)
        rendered = "; ".join(parts) if parts else "(no answer)"
        blocks.append(f"Q: {question.get('question', '')}\nA: {rendered}")
    return "\n\n".join(blocks)


async def ask_questions(ctx: ToolContext, args: dict) -> ToolResult:
    questions, error = normalize_questions(args.get("questions"))
    if error:
        return ToolResult(content=f"ask_questions rejected: {error}", ok=False, summary="Invalid questions")
    assert questions is not None
    set_id = new_id("q")
    payload = {"id": set_id, "status": "pending", "questions": questions}
    # Persist immediately on the node being streamed into, so the questions
    # survive even if this process dies before the turn's final save (the
    # agent's final update writes the same payload again).
    if ctx.node_id:
        try:
            await ctx.db.set_questions(ctx.node_id, payload)
        except Exception:
            log.exception("Failed to persist pending questions for chat %s", ctx.chat_id)
    count = len(questions)
    return ToolResult(
        content=(
            f"Shown {count} clarifying question{'s' if count != 1 else ''} to the user "
            f"(set {set_id}). The turn ends now; the user's answers will arrive as the "
            "next user message. Do not repeat the questions in prose."
        ),
        summary=f"Asked {count} clarifying question{'s' if count != 1 else ''}",
        data={"set_id": set_id, "questions": questions, "awaiting_user": True},
        awaiting_user=True,
    )


register(
    Tool(
        name="ask_questions",
        description=(
            "Ask the user one or more clarifying questions in an interactive card and pause "
            "this turn until they answer. Use only when a wrong guess would be costly and "
            "the answer cannot be found with your tools or the conversation so far. Batch "
            "related questions into a single call (at most 4 recommended), then stop: the "
            "answers arrive as the next user message. Call this on its own as the last "
            "action of your turn, after a brief sentence saying why you need the answers."
        ),
        parameters={
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "description": "1-6 questions to ask together.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Short slug identifying this question, e.g. \"scope\".",
                            },
                            "header": {
                                "type": "string",
                                "description": "Short label for the question (max 40 characters), e.g. \"Scope\".",
                            },
                            "question": {
                                "type": "string",
                                "description": "The full question shown to the user.",
                            },
                            "options": {
                                "type": "array",
                                "description": "Choices to offer; may be empty for a free-text-only question.",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "id": {"type": "string", "description": "Short slug, e.g. \"mvp\"."},
                                        "label": {"type": "string", "description": "Choice text shown to the user."},
                                        "description": {
                                            "type": "string",
                                            "description": "Optional one-line explanation of the choice.",
                                        },
                                    },
                                    "required": ["id", "label"],
                                },
                            },
                            "allow_multiple": {
                                "type": "boolean",
                                "description": "True to let the user pick several options (default false: single choice).",
                            },
                            "allow_free_text": {
                                "type": "boolean",
                                "description": "True to offer a free-text field for other/details (default true).",
                            },
                            "required": {
                                "type": "boolean",
                                "description": "True when the user must answer this question (default true).",
                            },
                        },
                        "required": ["id", "question"],
                    },
                }
            },
            "required": ["questions"],
        },
        handler=ask_questions,
    )
)
