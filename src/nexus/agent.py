"""The streaming tool-use loop."""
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

import asyncio
import base64
import json
import logging
import re
import time

logger = logging.getLogger(__name__)
from pathlib import Path
from typing import Any, Awaitable, Callable

from .config import CONFIG
from .db import Database
from .prompt import system_prompt
from .providers import (
    DEFAULT_MODEL,
    ProviderError,
    StreamClient,
    extract_delta,
    is_deepseek_model,
    is_opaque_detail,
    is_valid_tool_call_arguments,
    lower_reasoning_fields,
    merge_reasoning_details,
    model_family,
    normalize_upstream_provider,
    pinned_upstream_base,
    reasoning_detail_text,
    resolve_provider,
    sanitize_tool_call_arguments,
)
from .runs import Run
from .tools.base import ToolContext, execute, schemas

Emit = Callable[[dict], Awaitable[None]]

# Ported from OpenCode: when a provider stops at its output cap, the partial
# answer is kept and the model is told to continue without repeating itself.
CONTINUE_AFTER_OUTPUT_LIMIT = (
    "Your last response hit the output token limit (stop reason: length). "
    "Do not apologize, recap, or repeat yourself. Continue exactly where you "
    "stopped, using the tool calls and results already in this conversation. "
    "Break the remaining work into smaller pieces."
)

# Used when the user presses Continue on a truncated message. Slightly softer
# than the automatic nudge because the user explicitly asked for a resumption.
CONTINUE_MANUALLY = (
    "Continue exactly where you stopped. Do not apologize, recap, or repeat "
    "text you already wrote, and do not repeat tool calls or research whose "
    "results are already in this conversation. Break the remaining work into "
    "smaller pieces."
)


_URL_RE = re.compile(r"https?://[^\s<>\"]+")
_FN_DEF_RE = re.compile(r"^\[\^(\d+)\]:\s*(.+?)\s*$", re.MULTILINE)
_FN_REF_RE = re.compile(r"\[\^(\d+)\]")


def normalize_citations(content: str) -> str:
    """Convert footnote-style citations ([^N] with [^N]: URL definitions)
    into the inline [!N](url) format the frontend sources-bubble expects.

    Already-correct [!N](url) citations are left untouched. Footnote references
    that have no resolvable URL definition are left as-is.
    """
    defs: dict[str, str] = {}
    kept_lines: list[str] = []
    for line in content.split("\n"):
        m = _FN_DEF_RE.match(line)
        if m:
            num, rest = m.group(1), m.group(2)
            url_match = _URL_RE.search(rest)
            if url_match:
                defs[num] = url_match.group(0)
            # Drop the definition line either way.
        else:
            kept_lines.append(line)

    content = "\n".join(kept_lines)

    def repl(match: re.Match[str]) -> str:
        num = match.group(1)
        url = defs.get(num)
        if url:
            return f"[!{num}]({url})"
        return match.group(0)

    content = _FN_REF_RE.sub(repl, content)
    content = re.sub(r"\n{3,}", "\n\n", content)
    return content.strip()


def _extract_user_text(history: list[dict]) -> str:
    """Get the latest user message text from history."""
    for message in reversed(history):
        if message.get("role") == "user":
            content = message.get("content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(
                    p.get("text", "")
                    for p in content
                    if isinstance(p, dict) and p.get("type") == "text"
                )
    return ""


async def _generate_title(
    client: StreamClient,
    user_content: str,
    assistant_content: str,
    cancel: asyncio.Event | None = None,
) -> str:
    """Generate a short, descriptive chat title (3-6 words) from the conversation."""
    prompt = (
        "Generate a short, descriptive chat title for this conversation. "
        "Rules: 3-6 words, no quotes, no punctuation at the end, no labels like "
        "'Title:', just the title text. Use sentence case.\n\n"
        f"User: {user_content[:400]}\n"
        f"Nexus: {assistant_content[:400]}"
    )
    chunks: list[str] = []
    try:
        async for chunk in client.stream(
            [{"role": "user", "content": prompt}],
            None,
            tool_choice=None,
            cancel=cancel,
            # A title is cosmetic; a rate-limited title request must not hold
            # the user's completed answer hostage.
            max_attempts=1,
        ):
            text = extract_delta(chunk).text
            if text:
                chunks.append(text)
    except Exception:
        return "New chat"
    title = "".join(chunks).strip()
    title = title.strip('"').strip("'").strip()
    title = title.split("\n")[0].strip()
    if len(title) > 80:
        title = title[:80].strip()
    return title or "New chat"


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _strip_tool_outputs(events: list[dict] | None) -> list[dict]:
    """Drop the context-replay output before sending events to the UI."""
    return [
        {key: value for key, value in event.items() if key != "output"}
        for event in (events or [])
        if isinstance(event, dict)
    ]


def _strip_version_outputs(versions: list[dict] | None) -> list[dict]:
    return [
        {**version, "tool_events": _strip_tool_outputs(version.get("tool_events"))}
        for version in (versions or [])
        if isinstance(version, dict)
    ]


def _clip_history_text(text: str, limit: int, marker: str) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit] + f"\n...[{marker} truncated to {limit:,} characters]"


# Tool arguments are replayed so the model remembers the exact command/path it
# used. Large string values (a write_file body, for example) are clipped to
# keep the replayed transcript bounded; the file itself is still on disk.
_HISTORY_ARGUMENT_CHARS = 4_000


def _history_arguments(args: Any) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"raw": args[:_HISTORY_ARGUMENT_CHARS]}
    if not isinstance(args, dict):
        args = {"raw": str(args)[:_HISTORY_ARGUMENT_CHARS]}
    compact: dict[str, Any] = {}
    for key, value in args.items():
        if isinstance(value, str) and len(value) > _HISTORY_ARGUMENT_CHARS:
            value = (
                value[:_HISTORY_ARGUMENT_CHARS]
                + f"\n...[argument truncated from {len(value):,} characters]"
            )
        compact[key] = value
    try:
        return json.dumps(compact, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps({"raw": str(args)[:_HISTORY_ARGUMENT_CHARS]}, ensure_ascii=False)


def _assistant_history_text(content: str, reasoning: str) -> str:
    """Combine a past assistant turn's reasoning and final answer.

    Providers differ on whether they accept ``reasoning`` fields on input
    messages, so the reasoning is embedded in the assistant text instead of
    relying on a provider-specific field. It is clearly labelled so the model
    reads it as its own earlier thinking rather than as a user instruction.
    """
    content = (content or "").strip()
    reasoning = _clip_history_text(
        (reasoning or "").strip(),
        CONFIG.history_reasoning_chars,
        "reasoning",
    )
    if not reasoning:
        return content
    block = (
        "[Previous turn reasoning — kept for continuity, not part of the visible reply]\n"
        f"{reasoning}\n"
        "[End of previous reasoning]"
    )
    return f"{block}\n\n{content}" if content else block


def _tool_output_from_event(event: dict, row: dict | None = None) -> str:
    """Rebuild the tool result the model saw, from a persisted tool event.

    New events carry the exact output under ``output``. Older rows only have
    the UI summary/data, so fall back to a readable JSON record rather than
    dropping the evidence that the call already happened. An answered
    ``ask_questions`` call replays the answers it received: the live result
    only said the questions were shown, so without this the next turn would
    see a question with no reply attached to it.
    """
    if str(event.get("name") or "") == "ask_questions" and isinstance(row, dict):
        questions = row.get("questions") if isinstance(row.get("questions"), dict) else None
        answers = (questions or {}).get("answers") or []
        if questions and questions.get("status") == "answered" and answers:
            from .tools.clarify import format_answers_text

            rendered = format_answers_text(questions.get("questions") or [], answers)
            return _clip_history_text(
                f"The user answered the clarifying questions:\n{rendered}",
                CONFIG.history_tool_output_chars,
                "tool output",
            )
    output = event.get("output")
    text = output if isinstance(output, str) and output.strip() else ""
    if not text:
        name = str(event.get("name") or "tool")
        summary = str(event.get("summary") or "").strip()
        status = "failed" if event.get("ok") is False else "ok"
        header = f"{name} ({status})"
        if summary:
            header += f": {summary}"
        data = event.get("data")
        if isinstance(data, dict) and data:
            try:
                payload = json.dumps(data, ensure_ascii=False)
            except (TypeError, ValueError):
                payload = str(data)
            text = f"{header}\n{payload}"
        else:
            text = header
    text = _clip_history_text(text, CONFIG.history_tool_output_chars, "tool output")
    return text or "(tool returned no output)"


def _assistant_tool_history(row: dict) -> list[dict]:
    """Replay a stored assistant turn as its original tool-call sequence."""
    events = [event for event in (row.get("tool_events") or []) if isinstance(event, dict)]
    pairs: list[tuple[dict, dict]] = []
    for index, event in enumerate(events):
        name = str(event.get("name") or "").strip()
        if not name:
            continue
        call_id = f"hist_{row['id']}_{index}"
        call = {
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": _history_arguments(event.get("args"))},
        }
        pairs.append((call, event))
    if not pairs:
        return []

    messages: list[dict] = [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [call for call, _event in pairs],
        }
    ]
    for call, event in pairs:
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["function"]["name"],
                "content": _tool_output_from_event(event, row),
            }
        )
    return messages


def _native_replayable(row: dict, target_provider: str, target_model_id: str) -> bool:
    """Whether stored native reasoning may be replayed to this target.

    OpenCode gates native replay on the producing provider + model (and
    credential, where known): encrypted reasoning and signatures belong to
    the model/account that produced them, and other endpoints drop or reject
    them. Nexus records provider/model per version, so require both to match
    exactly; unknown provenance never replays natively.
    """
    origin_provider = (row.get("provider") or "").strip().lower()
    origin_model = (row.get("model") or "").strip()
    target_provider = (target_provider or "").strip().lower()
    target_model_id = (target_model_id or "").strip()
    return bool(
        origin_provider
        and origin_model
        and target_provider == origin_provider
        and target_model_id == origin_model
    )


def _step_replay_mode(
    row: dict,
    step: dict | None,
    target_provider: str,
    target_model_id: str,
    upstream_pin: str = "",
) -> str:
    """How one stored step's reasoning may replay: native|portable|deepseek|digest.

    Opaque (encrypted/signed) details are host-scoped: on OpenRouter they
    replay natively only when routing pins exactly the upstream host that
    produced them (or, for direct providers, on an exact provider+model
    match). Portable reasoning (scalar text, unsigned details) replays on
    the same slug or same model family via OpenRouter — it translates the
    dialects itself. Everything else falls back to the digest, except
    DeepSeek targets which reconstruct ``reasoning_content``.
    """
    if _native_replayable(row, target_provider, target_model_id):
        if (target_provider or "").strip().lower() == "openrouter":
            origin_base = normalize_upstream_provider(
                str((step or {}).get("upstream_provider") or "")
            )
            if origin_base and upstream_pin and origin_base == upstream_pin:
                return "native"
            return "portable"
        return "native"
    origin_provider = (row.get("provider") or "").strip().lower()
    origin_model = (row.get("model") or "").strip()
    if (
        origin_provider == "openrouter"
        and (target_provider or "").strip().lower() == "openrouter"
        and origin_model
        and model_family(origin_model) == model_family(target_model_id)
    ):
        origin_base = normalize_upstream_provider(
            str((step or {}).get("upstream_provider") or "")
        )
        if origin_base and upstream_pin and origin_base == upstream_pin:
            return "native"
        return "portable"
    if is_deepseek_model(target_model_id):
        return "deepseek"
    return "digest"


def _target_uses_opaque_reasoning(
    rows: list[dict],
    target_provider: str,
    target_model_id: str,
    skip_ids: set[str] | None = None,
) -> bool:
    """Whether this chat's history shows host-scoped reasoning for the target.

    OpenRouter's catalog/endpoints metadata has no "encrypted reasoning"
    flag, so detection is empirical: any stored step for this provider and
    model family carrying an encrypted or signature-bearing detail. Used to
    decide OpenRouter sticky routing (`session_id`) — sent only for such
    models, so open-reasoning models keep price/speed provider mixing.
    """
    skip_ids = skip_ids or set()
    family = model_family(target_model_id)
    if not family:
        return False
    for row in rows:
        if row.get("role") != "assistant":
            continue
        if row.get("id") in skip_ids or row.get("message_id") in skip_ids:
            continue
        if (row.get("provider") or "").strip().lower() != (target_provider or "").strip().lower():
            continue
        if model_family(str(row.get("model") or "")) != family:
            continue
        for step in row.get("reasoning_steps") or []:
            if not isinstance(step, dict):
                continue
            for detail in step.get("reasoning_details") or []:
                if is_opaque_detail(detail):
                    return True
    return False


def _assistant_legacy_history(row: dict) -> list[dict]:
    """Pre-steps replay: flattened tool history plus labelled reasoning text."""
    messages = _assistant_tool_history(row)
    text = _assistant_history_text(row.get("content") or "", row.get("reasoning") or "")
    if text:
        messages.append({"role": "assistant", "content": text})
    return messages


def _assistant_history_messages(
    row: dict, target_provider: str = "", target_model_id: str = "", upstream_pin: str = ""
) -> list[dict]:
    """Replay one stored assistant turn for ``target_provider``/``target_model_id``.

    Rows recorded with per-step reasoning are rebuilt faithfully — each
    step's reasoning fields on the same assistant message as its tool calls,
    original call ids, tool results in between — instead of flattening the
    whole turn. Native fields are included only when the target is the
    model/provider that produced them; a DeepSeek target reconstructs
    ``reasoning_content`` from the readable text (LibreChat's DeepSeek
    replay); any other target gets the legacy labelled-text digest on the
    final answer and no reasoning fields. Rows whose steps cannot be matched
    to their tool events fall back to the legacy replay wholesale.
    """
    steps = [step for step in (row.get("reasoning_steps") or []) if isinstance(step, dict)]
    if not steps:
        return _assistant_legacy_history(row)
    events = [event for event in (row.get("tool_events") or []) if isinstance(event, dict)]
    by_id = {str(event.get("id")): event for event in events if event.get("id")}
    step_ids: list[str] = []
    for step in steps:
        step_ids.extend(str(call_id) for call_id in (step.get("tool_call_ids") or []))
    if set(step_ids) != set(by_id):
        return _assistant_legacy_history(row)

    messages: list[dict] = []
    final_step: dict | None = None
    for step in steps:
        ids = [str(call_id) for call_id in (step.get("tool_call_ids") or [])]
        if not ids:
            final_step = step
            continue
        calls: list[dict[str, Any]] = [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": str(by_id[call_id].get("name") or ""),
                    "arguments": _history_arguments(by_id[call_id].get("args")),
                },
            }
            for call_id in ids
        ]
        message: dict[str, Any] = {
            "role": "assistant",
            "content": (step.get("text") or "").strip() or None,
            "tool_calls": calls,
        }
        mode = _step_replay_mode(row, step, target_provider, target_model_id, upstream_pin)
        message.update(
            lower_reasoning_fields(
                step,
                native=mode in {"native", "portable"},
                deepseek_plain=mode == "deepseek",
                include_opaque=mode == "native",
            )
        )
        messages.append(message)
        for call in calls:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "name": call["function"]["name"],
                    "content": _tool_output_from_event(by_id[call["id"]], row),
                }
            )

    content = (row.get("content") or "").strip()
    final_mode = _step_replay_mode(
        row, final_step, target_provider, target_model_id, upstream_pin
    )
    if final_mode in {"native", "portable", "deepseek"}:
        fields = lower_reasoning_fields(
            final_step,
            native=final_mode in {"native", "portable"},
            deepseek_plain=final_mode == "deepseek",
            include_opaque=final_mode == "native",
        )
        if content or fields:
            messages.append({"role": "assistant", "content": content, **fields})
    elif content or not messages:
        text = _assistant_history_text(content, row.get("reasoning") or "")
        if text:
            messages.append({"role": "assistant", "content": text})
    return messages


def _media_part(item: dict) -> dict | None:
    """Build one OpenRouter-global Chat Completions content part from a media item.

    Items are ``{"kind", "mime", "data" (raw base64), "label", ...}`` as
    produced by ``media.encode_native_media``/rendering. Returns ``None``
    for unknown/empty items so callers can simply skip them.
    """
    if not isinstance(item, dict):
        return None
    data = item.get("data") or ""
    if not data:
        return None
    kind = str(item.get("kind") or item.get("modality") or "")
    mime = str(item.get("mime") or "")
    if not kind:
        if mime.startswith("image/"):
            kind = "image"
        elif mime.startswith("audio/"):
            kind = "audio"
        elif mime.startswith("video/"):
            kind = "video"
        elif mime == "application/pdf":
            kind = "file"
    if kind == "image":
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime or 'image/jpeg'};base64,{data}"},
        }
    if kind == "audio":
        return {
            "type": "input_audio",
            "input_audio": {"data": data, "format": str(item.get("format") or "mp3")},
        }
    if kind == "video":
        return {
            "type": "video_url",
            "video_url": {"url": f"data:{mime or 'video/mp4'};base64,{data}"},
        }
    if kind == "file":
        return {
            "type": "file",
            "file": {
                "filename": str(item.get("filename") or item.get("label") or "file"),
                "file_data": f"data:{mime or 'application/pdf'};base64,{data}",
            },
        }
    return None


_AUDIO_FORMATS = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
    "audio/aac": "aac",
    "audio/aiff": "aiff",
    "audio/x-aiff": "aiff",
}


def _audio_format_for(mime: str, name: str) -> str:
    return (
        _AUDIO_FORMATS.get(mime)
        or Path(name).suffix.lstrip(".").lower()
        or "mp3"
    )


def _media_kind_supported(
    kind: str,
    input_modalities: frozenset[str] | None,
    provider_id: str,
) -> bool:
    """Whether native parts of this kind may go to the target model.

    Images keep the legacy rule (unknown metadata counts as capable);
    audio/video require an explicitly listed modality on OpenRouter; PDF
    ``file`` parts work on any OpenRouter model (it parses them itself).
    """
    if kind == "image":
        return input_modalities is None or "image" in input_modalities
    if kind == "file":
        return provider_id == "openrouter"
    if kind in {"audio", "video"}:
        return provider_id == "openrouter" and input_modalities is not None and kind in input_modalities
    return False


async def build_context(
    db: Database,
    chat_id: str,
    skip_ids: set[str] | None = None,
    target_provider: str = "",
    target_model_id: str = "",
    upstream_pin: str = "",
    input_modalities: frozenset[str] | None = None,
    provider_id: str = "",
) -> list[dict]:
    skip_ids = skip_ids or set()
    effective_provider = provider_id or target_provider
    # Only the active branch (root→leaf) is context. Superseded branches are
    # never sent, so an edited prompt cannot leak its old wording (or the
    # replies it produced) into later turns.
    rows = await db.path_nodes(chat_id)
    messages: list[dict] = []
    images_left = 6

    for row in rows:
        if (
            row["id"] in skip_ids
            or row.get("message_id") in skip_ids
            or row["role"] not in {"user", "assistant"}
        ):
            continue
        if row["role"] == "assistant":
            # Restore the tool calls and results before the final answer, so
            # the model can see what it already did. Dropping these made the
            # next turn look like a blank slate: it re-ran the same searches
            # and commands after a tool-budget handoff or a manual continue.
            # Per-step reasoning rides on the messages that produced it when
            # the target model can replay it natively; see
            # _assistant_history_messages for the gating rules.
            messages.extend(
                _assistant_history_messages(
                    row, target_provider, target_model_id, upstream_pin
                )
            )
            continue

        text = row["content"].strip()
        parts: list[dict] = []
        notes: list[str] = []
        for attachment in row.get("attachments") or []:
            upload = await db.get_upload(str(attachment.get("id", "")))
            if upload is None:
                continue
            mime = upload.get("mime") or "application/octet-stream"
            name = upload.get("filename") or "file"
            if mime.startswith("image/"):
                kind = "image"
            elif mime.startswith("audio/"):
                kind = "audio"
            elif mime.startswith("video/"):
                kind = "video"
            elif mime == "application/pdf":
                kind = "file"
            else:
                kind = ""
            supported = bool(kind) and _media_kind_supported(
                kind, input_modalities, effective_provider
            )
            if supported and (kind != "image" or images_left > 0):
                path = CONFIG.chat_uploads_dir(chat_id) / name
                if not path.is_file():
                    path = CONFIG.uploads_dir / name  # legacy attachment
                try:
                    raw = path.read_bytes()
                    limit = (
                        15_000_000
                        if kind == "image"
                        else int(CONFIG.media_max_file_mb * 1024 * 1024)
                    )
                    if len(raw) <= limit:
                        part = _media_part(
                            {
                                "kind": kind,
                                "mime": mime,
                                "data": base64.b64encode(raw).decode("ascii"),
                                "label": name,
                                "filename": name,
                                "format": _audio_format_for(mime, name),
                            }
                        )
                        if part is not None:
                            parts.append(part)
                            if kind == "image":
                                images_left -= 1
                    else:
                        notes.append(
                            f"[Attached {kind} {name} omitted to keep the request small.]"
                        )
                except OSError:
                    notes.append(f"[Attached {kind} {name} could not be read.]")
            elif kind == "image":
                notes.append(f"[Attached image {name} omitted to keep the request small.]")
            elif kind:
                notes.append(
                    f"[Attached {kind} {name} ({mime}) was not sent natively: the "
                    "selected model/provider does not accept that input. It is in the "
                    "uploads folder if you need to inspect it.]"
                )
            else:
                excerpt = (upload.get("text_excerpt") or "").strip()
                if excerpt:
                    notes.append(
                        f"[Attached file: {name} ({mime})]\n{excerpt[:20_000]}\n[End of file]"
                    )
                else:
                    notes.append(
                        f"[Attached file: {name} ({mime}); no text preview is available. "
                        "It is in the uploads folder if you need to inspect it.]"
                    )

        full_text = text
        if notes:
            full_text = (full_text + "\n\n" if full_text else "") + "\n\n".join(notes)
        if parts:
            parts.insert(
                0,
                {
                    "type": "text",
                    "text": full_text or "Please look at the attached media.",
                },
            )
            messages.append({"role": "user", "content": parts})
        elif full_text.strip():
            messages.append({"role": "user", "content": full_text})

    # Keep the recent window. 350k characters is well inside the model's 1M-token context
    # and avoids sending a whole novel on every turn.
    selected: list[dict] = []
    chars = 0
    for message in reversed(messages):
        size = len(_text_of(message.get("content")))
        # Native reasoning fields ride along invisibly; count them so a large
        # encrypted blob cannot slip past the window budget uncounted.
        for field in ("reasoning_content", "reasoning", "reasoning_text"):
            value = message.get(field)
            if isinstance(value, str):
                size += len(value)
        details = message.get("reasoning_details")
        if details:
            try:
                size += len(json.dumps(details))
            except (TypeError, ValueError):
                pass
        if len(selected) >= 70 or (chars + size > 350_000 and len(selected) >= 6):
            break
        selected.append(message)
        chars += size
    selected.reverse()

    # A tool result is only valid directly after the assistant message that
    # called it. If the window boundary fell inside a tool-call group, drop the
    # orphaned results at the start rather than sending an invalid transcript.
    while selected and selected[0].get("role") == "tool":
        selected.pop(0)

    # Media budgets, newest first: at most six images, and audio/video/file
    # payloads capped by total base64 size. Parts the target cannot accept
    # (model switch mid-chat) are dropped rather than risking a 400.
    _PART_KINDS = {
        "image_url": "image",
        "input_audio": "audio",
        "video_url": "video",
        "file": "file",
    }

    def _part_payload_len(part: dict) -> int:
        ptype = part.get("type")
        if ptype == "input_audio":
            return len(str((part.get("input_audio") or {}).get("data") or ""))
        if ptype == "video_url":
            return len(str((part.get("video_url") or {}).get("url") or ""))
        if ptype == "file":
            return len(str((part.get("file") or {}).get("file_data") or ""))
        return 0

    remaining_images = 6
    media_bytes_left = int(CONFIG.media_max_total_mb * 1_000_000)
    for message in reversed(selected):
        if isinstance(message.get("content"), list):
            rebuilt = []
            for part in message["content"]:
                kind = _PART_KINDS.get(str(part.get("type")))
                if kind is None:
                    rebuilt.append(part)
                elif not _media_kind_supported(kind, input_modalities, effective_provider):
                    continue
                elif kind == "image":
                    if remaining_images > 0:
                        rebuilt.append(part)
                        remaining_images -= 1
                else:
                    size = _part_payload_len(part)
                    if size <= media_bytes_left:
                        rebuilt.append(part)
                        media_bytes_left -= size
            message["content"] = rebuilt

    # Last defence for stored history: never replay a tool call whose
    # arguments are not valid JSON (a truncated model-generated blob would
    # make strict providers reject the whole request with a terminal 400).
    selected, malformed = sanitize_tool_call_arguments(selected)
    if malformed:
        logger.warning(
            "Sanitized %d malformed tool-call argument(s) from stored history "
            "for chat %s before replay",
            malformed,
            chat_id,
        )
    return selected


def _compact_data(name: str, data: dict) -> dict:
    if name == "web_search":
        return {"results": (data.get("results") or [])[:8], "query": data.get("query", "")}
    if name == "web_fetch":
        # Keep the pagination window so later turns can resume with
        # start_char=end_char instead of re-fetching from the top.
        return {
            "url": data.get("url", ""),
            "title": data.get("title", ""),
            "start_char": data.get("start_char"),
            "end_char": data.get("end_char"),
            "total_chars": data.get("total_chars"),
            "truncated": data.get("truncated"),
        }
    if name in {"sandbox", "run_python"}:
        return {
            "files": (data.get("files") or [])[:10],
            "exit_code": data.get("exit_code"),
            "stdout": data.get("stdout", "")[:6000],
            "stderr": data.get("stderr", "")[:6000],
        }
    if name == "write_file":
        file_info = {
            "name": data.get("name", ""),
            "path": data.get("path", ""),
            "url": data.get("url", ""),
        }
        compact: dict[str, Any] = {
            "content": data.get("content", "")[:12_000],
        }
        # Only advertise a file when the write actually produced one. Failed
        # writes have empty data, and defaulting to a "file" chip made the UI
        # look like a phantom file had been written.
        if file_info["path"] or file_info["url"]:
            compact["files"] = [file_info]
        return compact
    if name == "read_file":
        file_info = {
            "name": data.get("name", ""),
            "path": data.get("path", ""),
            "url": data.get("url", ""),
        }
        if not (file_info["path"] or file_info["url"]):
            return {}
        return {"files": [file_info]}
    if name == "list_files":
        return {
            "files": (data.get("files") or [])[:200],
            "content": (data.get("content") or "")[:8_000],
        }
    if name in {"task_create", "task_update"}:
        return {"task": data.get("task") or {}}
    if name == "task_list":
        return {"tasks": (data.get("tasks") or [])[:25]}
    if name == "set_goal":
        return {"goal": data.get("goal", "")}
    if name == "ask_questions":
        return {
            "set_id": data.get("set_id", ""),
            "questions": data.get("questions") or [],
            "awaiting_user": bool(data.get("awaiting_user")),
        }
    return {}


def _elide_tool_outputs(messages: list[dict], entries: list[dict]) -> None:
    """Keep tool output in the live prompt under a per-turn character budget.

    ``entries`` follows tool-call order and stores the index of the matching
    tool message. The newest ``tool_result_keep_recent`` results are kept
    whole because the model is working from them; older ones become a
    one-line stub that preserves the call name, summary, and size. The UI
    still shows the original call event; only the live prompt is trimmed.
    """
    budget = CONFIG.max_tool_output_chars
    total = sum(entry["chars"] for entry in entries if not entry["elided"])
    if total <= budget:
        return

    keep_recent = max(1, CONFIG.tool_result_keep_recent)
    for position, entry in enumerate(entries):
        if total <= budget:
            return
        if entry["elided"] or len(entries) - position <= keep_recent:
            continue
        summary = f" — {entry['summary']}" if entry["summary"] else ""
        messages[entry["index"]]["content"] = (
            f"[Earlier {entry['name']} output elided to save context{summary}; "
            f"{entry['chars']:,} characters.]"
        )
        total -= entry["chars"]
        entry["elided"] = True

    # The recent window alone can still exceed the budget. Trim those results
    # too, oldest first, but never the result the model just received.
    for position, entry in enumerate(entries):
        if total <= budget or position == len(entries) - 1:
            return
        if entry["elided"]:
            continue
        content = messages[entry["index"]]["content"]
        keep = max(4_000, len(content) - (total - budget))
        if keep >= len(content):
            continue
        clipped = (
            content[:keep] + f"\n...[clipped to stay within the {budget:,}-character turn budget]"
        )
        messages[entry["index"]]["content"] = clipped
        total -= len(content) - len(clipped)
        entry["chars"] = len(clipped)


async def run_turn(
    db: Database,
    chat_id: str,
    assistant_message_id: str,
    emit: Emit,
    state: Run,
    model_id: str | None = None,
    continuation: bool = False,
) -> None:
    all_content: list[str] = []
    all_reasoning: list[str] = []
    # Per-step reasoning records, persisted verbatim for native replay on
    # later turns (see providers.lower_reasoning_fields). The live Run holds
    # the same list object so progress saves persist in-progress steps.
    reasoning_steps: list[dict] = []
    state.reasoning_steps = reasoning_steps
    tool_events: list[dict] = []
    # Set when an ask_questions call pauses this turn for the user; the
    # outer loop breaks and the turn finishes as `awaiting_user` below.
    pending_questions: dict | None = None
    tool_outputs: list[dict] = []
    messages: list[dict] = []
    history: list[dict] = []
    usage: dict | None = None
    error_message: str | None = None
    cancelled = False
    interrupted = False
    images_sent = 0
    media_items_sent = 0
    media_bytes_sent = 0
    started = time.monotonic()
    resolved = None
    finish_reason: str | None = None
    truncated = False
    continuations = 0
    max_continuations = max(0, CONFIG.output_limit_continuations)

    try:
        chat = await db.get_chat(chat_id)
        if chat is None:
            raise ProviderError("This conversation no longer exists.")
        selected_provider = (chat.get("provider") or "").strip().lower()
        if selected_provider not in {"nim", "openrouter"}:
            default_entry = await db.get_default_model_catalog_entry()
            selected_provider = (default_entry or {}).get("provider") or "nim"
        resolved = await resolve_provider(
            db, selected_provider, model_id or chat.get("model") or DEFAULT_MODEL
        )
        upstream_pin = pinned_upstream_base(getattr(resolved.provider, "routing", None))
        # OpenRouter sticky routing (session_id) only when this chat/model
        # demonstrably uses host-scoped encrypted/signed reasoning; open
        # reasoning keeps default provider mixing by price/speed.
        sticky_session_id: str | None = None
        if resolved.provider.id == "openrouter":
            prior_rows = await db.path_nodes(chat_id)
            if _target_uses_opaque_reasoning(
                prior_rows,
                resolved.provider.id,
                resolved.model_id,
                {assistant_message_id},
            ):
                sticky_session_id = chat_id
        history = await build_context(
            db,
            chat_id,
            {assistant_message_id},
            target_provider=resolved.provider.id,
            target_model_id=resolved.model_id,
            upstream_pin=upstream_pin,
            input_modalities=getattr(resolved, "input_modalities", None),
            provider_id=resolved.provider.id,
        )
        continued_message = (
            await db.get_message(assistant_message_id) or {} if continuation else {}
        )
        if continuation:
            # Continue appends to the existing reply. Seed the accumulated text
            # with what is already there so progress saves and the final `done`
            # event do not replace the first half of the answer.
            prefix = (continued_message.get("content") or "").strip()
            if prefix and prefix not in {"_Stopped._", "_Interrupted._"}:
                all_content.append(prefix)
            # A continuation appends to the same reply, so its earlier steps
            # (and readable reasoning) are part of this turn's record too —
            # otherwise the final save would erase its native replay state.
            prior_steps = continued_message.get("reasoning_steps") or []
            if isinstance(prior_steps, list):
                reasoning_steps.extend(
                    dict(step) for step in prior_steps if isinstance(step, dict)
                )
            prior_reasoning = (continued_message.get("reasoning") or "").strip()
            if prior_reasoning and prefix not in {"_Stopped._", "_Interrupted._"}:
                all_reasoning.append(prior_reasoning)
        user_notes = await db.list_notes()
        custom_instructions = await db.get_setting("custom_instructions", "")
        email_api_key = await db.get_setting("email_api_key", "")
        email_configured = bool(email_api_key)
        email_address = await db.get_setting("email_address", "") or CONFIG.assistant_email
        tasks = await db.list_tasks(chat_id)
        messages: list[dict] = [
            {
                "role": "system",
                "content": system_prompt(
                    user_notes,
                    custom_instructions,
                    email_configured=email_configured,
                    assistant_email=email_address,
                    gitlab_account=CONFIG.gitlab_account,
                    github_account=CONFIG.github_account,
                    goal=chat.get("goal", ""),
                    tasks=tasks,
                    # Native audio/video reading only exists via OpenRouter;
                    # advertise it only when the resolved model lists the
                    # modality there (prompt.py gates on explicit listing).
                    input_modalities=(
                        getattr(resolved, "input_modalities", None)
                        if resolved.provider.id == "openrouter"
                        else None
                    ),
                ),
            },
            *history,
        ]
        if continuation:
            # The truncated reply is skipped from history above; re-attach its
            # tool work and stopped text so "continue where you stopped" has
            # something concrete to go on.
            continued = await db.get_message(assistant_message_id) or {}
            messages.extend(
                _assistant_history_messages(
                    continued, resolved.provider.id, resolved.model_id, upstream_pin
                )
            )
            messages.append({"role": "user", "content": CONTINUE_MANUALLY})
        tools = schemas() if resolved.supports_tools else []
        client = StreamClient(resolved.provider, resolved.key)
        ctx = ToolContext(
            chat_id=chat_id,
            db=db,
            emit=emit,
            cancel=state.cancel,
            message_id=assistant_message_id,
            node_id=getattr(state, "node_id", "") or "",
            supports_vision=CONFIG.vision_enabled and resolved.supports_vision,
            input_modalities=getattr(resolved, "input_modalities", None),
            provider_id=resolved.provider.id,
        )

        active_message = await db.get_message(assistant_message_id) or {}
        active_version_id = (
            getattr(state, "node_id", "") or active_message.get("active_version_id", "")
        )
        active_version = (await db.get_message_version(active_version_id)) or {}
        siblings = (
            await db.sibling_entries(active_version) if active_version.get("id") else []
        )
        await emit(
            {
                "type": "meta",
                "message_id": assistant_message_id,
                "provider": resolved.provider.id,
                "provider_label": resolved.provider.label,
                "account": resolved.account_label,
                "account_id": resolved.account_id,
                "model": resolved.name,
                "model_id": resolved.model_id,
                "version_id": active_version_id,
                "node_id": active_version_id,
                "parent_version_id": active_version.get("parent_version_id", ""),
                "version": active_version.get("version", 1),
                "version_source": active_version.get("source", "original"),
                "reply_to_version_id": active_version.get("reply_to_version_id", ""),
                "siblings": siblings,
                "versions": siblings,
                "tool_count": len(tool_events),
                "model": resolved.name,
                "provider": resolved.provider.label,
            }
        )

        def step_add_text(text: str) -> None:
            if not text:
                return
            if all_content:
                all_content[-1] += text
            else:
                all_content.append(text)

        def record_step(
            text: str,
            reasoning_text: str,
            reasoning_field: str | None,
            reasoning_details: list[dict],
            tool_call_ids: list[str],
            upstream_provider: str = "",
        ) -> dict | None:
            """Persist one streamed step's reasoning for verbatim replay."""
            if not (text or reasoning_text or reasoning_details or tool_call_ids):
                return None
            record = {
                "text": text,
                "reasoning": reasoning_text,
                "reasoning_field": reasoning_field,
                "reasoning_details": reasoning_details,
                "tool_call_ids": list(tool_call_ids),
                "upstream_provider": upstream_provider,
            }
            reasoning_steps.append(record)
            return record

        step = 0
        tool_steps = 0
        budget_exhausted = False
        while True:
            if state.cancel.is_set():
                cancelled = True
                break
            if tool_steps >= CONFIG.max_tool_steps:
                budget_exhausted = True
                break
            step += 1

            step_text: list[str] = []
            step_reasoning: list[str] = []
            step_details: list[dict] = []
            step_reasoning_field: str | None = None
            step_upstream = ""
            step_visuals: list[dict[str, Any]] = []
            calls: dict[int, dict] = {}
            step_finish: str | None = None

            async for chunk in client.stream(
                messages,
                tools,
                model_id=resolved.model_id,
                cancel=state.cancel,
                on_retry=emit,
                session_id=sticky_session_id,
            ):
                if state.cancel.is_set():
                    cancelled = True
                    break
                decoded = extract_delta(chunk)
                text = decoded.text
                reasoning = decoded.reasoning
                if not step_upstream and getattr(decoded, "upstream_provider", ""):
                    step_upstream = decoded.upstream_provider
                    logger.debug(
                        "chat %s step %s served by upstream %s (generation %s)",
                        chat_id,
                        step,
                        step_upstream,
                        getattr(decoded, "generation_id", ""),
                    )
                if decoded.reasoning_details:
                    step_details = merge_reasoning_details(
                        step_details, decoded.reasoning_details
                    )
                    if not reasoning:
                        # Encrypted/signed-only reasoning has no scalar text;
                        # surface any readable detail text for the UI instead.
                        reasoning = reasoning_detail_text(decoded.reasoning_details)
                if decoded.reasoning_field and step_reasoning_field is None:
                    step_reasoning_field = decoded.reasoning_field
                chunk_finish = decoded.finish_reason
                chunk_usage = decoded.usage
                if chunk_finish:
                    step_finish = chunk_finish
                if chunk_usage:
                    usage = chunk_usage
                if text:
                    step_text.append(text)
                    await emit({"type": "delta", "text": text})
                if reasoning:
                    step_reasoning.append(reasoning)
                    await emit({"type": "reasoning", "text": reasoning})
                for delta in decoded.tool_calls:
                    index = int(delta.get("index", 0))
                    entry = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if delta.get("id"):
                        entry["id"] = delta["id"]
                    function = delta.get("function") or {}
                    if function.get("name") and not entry["name"]:
                        entry["name"] = function["name"]
                    if function.get("arguments"):
                        entry["arguments"] += function["arguments"]

            if step_text:
                step_add_text("".join(step_text))
            if step_reasoning:
                all_reasoning.append("".join(step_reasoning))
            if (
                sticky_session_id is None
                and resolved.provider.id == "openrouter"
                and any(is_opaque_detail(detail) for detail in step_details)
            ):
                # This very step produced host-scoped reasoning: pin the
                # rest of the turn (and, via stored steps, later turns) to
                # the upstream host that served it.
                sticky_session_id = chat_id
            if cancelled or state.cancel.is_set():
                cancelled = True
                break

            if step_finish == "length":
                # The provider stopped at its output cap. A step like this can
                # end mid-tool-call, so its arguments are not trustworthy:
                # keep the text, drop the calls, and ask for a smaller
                # continuation instead of executing partial JSON.
                truncated = True
                finish_reason = "length"
                partial = "".join(step_text)
                record = record_step(
                    partial,
                    "".join(step_reasoning),
                    step_reasoning_field,
                    step_details,
                    [],
                    step_upstream,
                )
                reasoning_fields = lower_reasoning_fields(record, native=True)
                if partial or reasoning_fields:
                    messages.append(
                        {"role": "assistant", "content": partial, **reasoning_fields}
                    )
                if continuations >= max_continuations:
                    break
                continuations += 1
                await emit(
                    {
                        "type": "output_limit",
                        "attempt": continuations,
                        "max": max_continuations,
                        "provider": resolved.provider.id,
                    }
                )
                messages.append({"role": "user", "content": CONTINUE_AFTER_OUTPUT_LIMIT})
                continue

            if step_finish:
                finish_reason = step_finish

            if not calls:
                record_step(
                    "".join(step_text),
                    "".join(step_reasoning),
                    step_reasoning_field,
                    step_details,
                    [],
                    step_upstream,
                )
                break

            tool_steps += 1
            ordered = [calls[index] for index in sorted(calls)]
            assistant_calls = []
            for index, call in enumerate(ordered):
                call_id = call["id"] or f"call_{step}_{index}"
                call["id"] = call_id
                replay_arguments = call["arguments"] or "{}"
                if not is_valid_tool_call_arguments(replay_arguments):
                    # Truncated/malformed JSON from the model: keep the call's
                    # identity and its (error) tool result so the model can
                    # self-correct, but never replay the bad blob verbatim —
                    # strict providers reject the next request with a 400.
                    # Execution below still receives the raw string, so the
                    # tool result reports the JSON error.
                    logger.warning(
                        "Malformed JSON arguments for %s tool call %s; "
                        "replacing them with {} in the replayed history",
                        call["name"],
                        call_id,
                    )
                    replay_arguments = "{}"
                assistant_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": replay_arguments,
                        },
                    }
                )
            # The reasoning that produced these calls rides back on the same
            # assistant message, verbatim: DeepSeek thinking+tools requires
            # reasoning_content here, Claude/OpenRouter require the signed /
            # encrypted reasoning_details block alongside its tool calls.
            record = record_step(
                "".join(step_text),
                "".join(step_reasoning),
                step_reasoning_field,
                step_details,
                [str(call["id"]) for call in assistant_calls],
                step_upstream,
            )
            messages.append(
                {
                    "role": "assistant",
                    "content": "".join(step_text) or None,
                    "tool_calls": assistant_calls,
                    **lower_reasoning_fields(record, native=True),
                }
            )

            for index, call in enumerate(ordered):
                name = call["name"]
                raw_args = call["arguments"] or "{}"
                try:
                    parsed_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    parsed_args = raw_args

                await emit(
                    {
                        "type": "tool_call",
                        "id": call["id"],
                        "name": name,
                        "args": parsed_args,
                    }
                )
                tool_started = time.monotonic()
                result = await execute(name, raw_args, ctx)
                event = {
                    "id": call["id"],
                    "name": name,
                    "args": parsed_args
                    if isinstance(parsed_args, dict)
                    else {"raw": str(parsed_args)[:1000]},
                    "ok": result.ok,
                    "summary": result.summary,
                    "duration": round(time.monotonic() - tool_started, 2),
                    "data": _compact_data(name, result.data),
                }
                tool_events.append(event)
                await emit(
                    {
                        "type": "tool_result",
                        **{
                            k: event[k] for k in ("id", "name", "ok", "summary", "duration", "data")
                        },
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": name,
                        "content": result.content,
                    }
                )
                tool_outputs.append(
                    {
                        "index": len(messages) - 1,
                        "name": name,
                        "summary": result.summary,
                        "chars": len(result.content),
                        "elided": False,
                    }
                )
                _elide_tool_outputs(messages, tool_outputs)
                if result.media:
                    step_visuals.extend(result.media)
                if state.cancel.is_set():
                    cancelled = True
                    break
                if result.awaiting_user and result.ok:
                    # The user must answer before the model can sensibly
                    # continue, so the turn pauses here instead of looping:
                    # remaining calls in this step are skipped (the prompt
                    # tells the model to ask on its own) and the caller
                    # finishes as `awaiting_user` below.
                    pending_questions = {
                        "id": str(result.data.get("set_id") or ""),
                        "status": "pending",
                        "questions": result.data.get("questions") or [],
                    }
                    await emit(
                        {
                            "type": "question",
                            "message_id": assistant_message_id,
                            "set_id": pending_questions["id"],
                            "questions": pending_questions["questions"],
                            "status": "pending",
                        }
                    )
                    break
            # Tool messages must stay consecutive, so native media content is
            # attached in one user message after every tool result for this step.
            # It is deliberately not persisted: the next turn rebuilds history
            # from the database. Filtering is per-kind against the resolved
            # model's modalities (an audio-capable model without vision must
            # still receive audio), with image and total-media budgets.
            if step_visuals:
                accepted: list[tuple[dict, dict, str]] = []
                accepted_images = 0
                accepted_media = 0
                accepted_bytes = 0
                for item in step_visuals:
                    kind = str(
                        item.get("kind")
                        or item.get("modality")
                        or (
                            "image"
                            if str(item.get("mime", "")).startswith("image/")
                            else ""
                        )
                    )
                    if not kind:
                        continue
                    if kind == "image":
                        if not ctx.supports_image:
                            continue
                        if images_sent + accepted_images >= CONFIG.vision_max_images_per_turn:
                            continue
                    elif not _media_kind_supported(
                        kind, ctx.input_modalities, ctx.provider_id
                    ):
                        continue
                    part = _media_part(item)
                    if part is None:
                        continue
                    if kind != "image":
                        size = len(str(item.get("data") or ""))
                        if media_items_sent + accepted_media >= CONFIG.media_max_items_per_turn:
                            continue
                        if (
                            media_bytes_sent + accepted_bytes + size
                            > CONFIG.media_max_total_mb * 1_000_000
                        ):
                            continue
                        accepted_media += 1
                        accepted_bytes += size
                    else:
                        accepted_images += 1
                    accepted.append((item, part, kind))
                if accepted:
                    labels = ", ".join(
                        str(item.get("label") or kind) for item, _part, kind in accepted
                    )
                    media_parts: list[dict[str, Any]] = [
                        {
                            "type": "text",
                            "text": (
                                f"Media content returned by your tools: {labels}. "
                                "Use it directly; you do not need to read the file again."
                            ),
                        }
                    ]
                    for _item, part, kind in accepted:
                        media_parts.append(part)
                        if kind == "image":
                            images_sent += 1
                        else:
                            media_items_sent += 1
                            media_bytes_sent += len(str(_item.get("data") or ""))
                    messages.append({"role": "user", "content": media_parts})
            if cancelled:
                break
            if pending_questions is not None:
                break

        if budget_exhausted and not cancelled:
            # Tool budget exhausted: ask for a final answer with tools disabled.
            # The answer is the handoff for the next turn, so it must state the
            # real state precisely instead of vaguely promising to continue.
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "The tool budget for this turn is exhausted. Stop calling tools and "
                        "answer now using everything you have learned. State briefly what is "
                        "done, what is still missing, and the exact next step. The task list "
                        "and your tool results are kept for the next turn, so do not claim "
                        "work you did not complete and do not plan to repeat work already "
                        "done."
                    ),
                }
            )
            handoff_text: list[str] = []
            handoff_reasoning: list[str] = []
            handoff_details: list[dict] = []
            handoff_field: str | None = None
            handoff_upstream = ""
            async for chunk in client.stream(
                messages,
                None,
                tool_choice=None,
                cancel=state.cancel,
                on_retry=emit,
                session_id=sticky_session_id,
            ):
                if state.cancel.is_set():
                    cancelled = True
                    break
                decoded = extract_delta(chunk)
                text = decoded.text
                reasoning = decoded.reasoning
                if not handoff_upstream and getattr(decoded, "upstream_provider", ""):
                    handoff_upstream = decoded.upstream_provider
                if decoded.reasoning_details:
                    handoff_details = merge_reasoning_details(
                        handoff_details, decoded.reasoning_details
                    )
                    if not reasoning:
                        reasoning = reasoning_detail_text(decoded.reasoning_details)
                if decoded.reasoning_field and handoff_field is None:
                    handoff_field = decoded.reasoning_field
                chunk_usage = decoded.usage
                if chunk_usage:
                    usage = chunk_usage
                if decoded.finish_reason:
                    finish_reason = decoded.finish_reason
                    truncated = truncated or decoded.finish_reason == "length"
                if text:
                    await emit({"type": "delta", "text": text})
                    step_add_text(text)
                    handoff_text.append(text)
                if reasoning:
                    await emit({"type": "reasoning", "text": reasoning})
                    all_reasoning.append(reasoning)
                    handoff_reasoning.append(reasoning)
            record_step(
                "".join(handoff_text),
                "".join(handoff_reasoning),
                handoff_field,
                handoff_details,
                [],
                handoff_upstream,
            )

    except ProviderError as exc:
        error_message = str(exc)
        # Provider failures used to vanish from the journal entirely,
        # leaving only "Provider returned error" in the UI. Log the full
        # classification (including OpenRouter's metadata.raw) so a failed
        # run is diagnosable from `journalctl --user -u nexus.service`.
        logger.warning(
            "Provider error for chat %s message %s: %s "
            "(status=%s code=%s provider=%s account=%s upstream_raw=%s)",
            chat_id,
            assistant_message_id,
            exc,
            getattr(exc, "status", 0),
            exc.code,
            exc.provider or (resolved.provider.id if resolved else ""),
            exc.account,
            getattr(exc, "upstream_raw", "") or getattr(exc, "detail", ""),
        )
        error_event: dict[str, Any] = {
            "type": "error",
            "message": error_message,
            "code": exc.code,
            "provider": exc.provider or (resolved.provider.id if resolved else ""),
            "account": exc.account,
        }
        if getattr(exc, "status", 0):
            error_event["status"] = exc.status
        if getattr(exc, "detail", ""):
            error_event["detail"] = exc.detail
        if getattr(exc, "upstream_raw", ""):
            error_event["upstream_raw"] = exc.upstream_raw
        await emit(error_event)
    except asyncio.CancelledError:
        cancelled = True
        interrupted = True
        raise
    except Exception as exc:
        error_message = f"{type(exc).__name__}: {exc}"
        logger.warning(
            "Unexpected error for chat %s message %s: %s", chat_id, assistant_message_id, exc
        )
        await emit({"type": "error", "message": error_message})
    finally:
        duration_ms = int((time.monotonic() - started) * 1000)
        content = "".join(all_content).strip()
        content = normalize_citations(content)
        reasoning = "\n\n".join(all_reasoning).strip()
        status = (
            "interrupted"
            if interrupted
            else ("error" if error_message else ("awaiting_user" if pending_questions else "complete"))
        )
        # Persist the tool output the model actually ended the turn with (after
        # per-turn elision) so later turns can replay the work instead of
        # repeating it. New events already have ``output``; this also captures
        # cancellations and budget handoffs.
        for index, event in enumerate(tool_events):
            if index >= len(tool_outputs):
                break
            position = tool_outputs[index].get("index")
            if isinstance(position, int) and 0 <= position < len(messages):
                event["output"] = messages[position].get("content") or ""
        if not content and error_message:
            content = f"_Could not generate a response: {error_message}_"
        if not content and cancelled:
            content = "_Stopped._" if status == "complete" else "_Interrupted._"
        try:
            await db.update_message(
                assistant_message_id,
                content,
                reasoning,
                tool_events,
                duration_ms=duration_ms,
                **(
                    {
                        "model": resolved.model_id,
                        "provider": resolved.provider.id,
                        "model_label": resolved.name,
                    }
                    if resolved is not None
                    else {}
                ),
                finish_reason=finish_reason or "",
                truncated=truncated,
                status=status,
                version_id=getattr(state, "node_id", "") or None,
                reasoning_steps=reasoning_steps,
                questions=pending_questions,
            )
            await db.touch_chat(chat_id)
        except Exception as exc:
            logger.exception("Failed to persist assistant message for chat %s: %s", chat_id, exc)

        # Generate a topic-based chat title on the first nexus turn.
        try:
            chat = await db.get_chat(chat_id)
            if not cancelled and chat and chat.get("title") in {"", "New chat"}:
                messages = await db.path_nodes(chat_id)
                assistant_count = sum(1 for m in messages if m["role"] == "assistant")
                print(f"[title] chat title={chat.get('title')!r} assistant_count={assistant_count}")
                if assistant_count == 1:
                    user_content = _extract_user_text(history)
                    print(f"[title] user_content={user_content[:100]!r}")
                    new_title = await _generate_title(
                        client,
                        user_content,
                        content or "The assistant asked clarifying questions.",
                        cancel=state.cancel,
                    )
                    print(f"[title] generated={new_title!r}")
                    if new_title and new_title != "New chat":
                        await db.update_chat(chat_id, title=new_title)
                        await emit(
                            {
                                "type": "title",
                                "chat_id": chat_id,
                                "title": new_title,
                            }
                        )
        except Exception as exc:
            print(f"[title] error: {exc}")

        try:
            final_version_id = getattr(state, "node_id", "") or (
                (await db.get_message(assistant_message_id) or {}).get("active_version_id", "")
            )
            final_node = (await db.get_message_version(final_version_id)) or {}
            siblings = await db.sibling_entries(final_node) if final_node.get("id") else []
            await emit(
                {
                    "type": "done",
                    "message_id": assistant_message_id,
                    "content": content,
                    "reasoning": reasoning,
                    "tool_events": _strip_tool_outputs(tool_events),
                    "duration_ms": duration_ms,
                    "usage": usage,
                    "cancelled": cancelled,
                    "truncated": truncated,
                    "finish_reason": finish_reason or "",
                    "continuations": continuations,
                    "model": resolved.model_id if resolved else "",
                    "model_label": resolved.name if resolved else "",
                    "provider": resolved.provider.id if resolved else "",
                    "version_id": final_version_id,
                    "node_id": final_version_id,
                    "parent_version_id": final_node.get("parent_version_id", ""),
                    "version": final_node.get("version", 1),
                    "siblings": siblings,
                    "versions": siblings,
                    "status": status,
                    "awaiting_user": pending_questions is not None,
                    "questions": pending_questions,
                }
            )
        except Exception:
            pass
