"""Exact-string file edit tool (old_string -> new_string), constrained to the chat's outputs and workspace.

This is a port of the anomalyco/opencode ``edit`` tool. It replaces an exact
``old_string`` with ``new_string`` inside a single file. It never mangles files
with line-based insertions or sed: ``old_string`` must match exactly once
(including whitespace and indentation) unless ``replace_all`` is set, existing
LF/CRLF line endings are preserved, and a failed match returns a helpful hint
pointing at the closest lines in the file.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..config import CONFIG
from .base import Tool, ToolContext, ToolResult, register
from .files import (
    _candidates,
    _file_url,
    _human_size,
    _markdown_link,
    _sandbox_path,
)

log = logging.getLogger(__name__)

CRLF = "\r\n"

# A single edit must not rewrite an entire multi-megabyte file in memory.
MAX_EDIT_BYTES = 8_000_000

# --- matching primitives (ported from anomalyco/opencode Edit tool) ---


def _normalize_for_match(value: str) -> str:
    """Normalize typographic quote/dash/space variants so near-matches still land."""
    value = (
        value.replace("‘", "'")
        .replace("’", "'")
        .replace("‚", "'")
        .replace("‛", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("„", '"')
        .replace("‟", '"')
    )
    value = (
        value.replace("‐", "-")
        .replace("‑", "-")
        .replace("‒", "-")
        .replace("–", "-")
        .replace("—", "-")
        .replace("―", "-")
        .replace("−", "-")
    )
    value = value.replace("\u00a0", " ")
    for ch in (
        "\u2002",
        "\u2003",
        "\u2004",
        "\u2005",
        "\u2006",
        "\u2007",
        "\u2008",
        "\u2009",
        "\u200a",
        "\u202f",
        "\u205f",
        "\u3000",
    ):
        value = value.replace(ch, " ")
    return value


def _find_occurrences(content: str, search: str) -> list[tuple[int, int]]:
    """Return every (start, end) offset of ``search`` inside ``content``."""
    result: list[tuple[int, int]] = []
    offset = 0
    while True:
        offset = content.find(search, offset)
        if offset == -1:
            break
        result.append((offset, offset + len(search)))
        offset += len(search)
    return result


def _find_line_occurrences(content: str, search: str) -> list[tuple[int, int]]:
    """Line-based matches tolerant of trailing whitespace on each line.

    Used as a last resort when ``old_string`` matches nowhere exactly. Each
    line of ``search`` is compared to a consecutive run of lines in ``content``
    after trimming trailing whitespace and normalizing typographic characters.
    """
    trailing_newline = search.endswith("\n")
    expected = search.split("\n")
    if trailing_newline:
        expected.pop()

    lines: list[dict] = []
    for match in re.finditer(r"[^\n]*(?:\n|$)", content):
        chunk = match.group(0)
        if chunk == "":
            continue
        newline = chunk.endswith("\n")
        text = chunk[:-1] if newline else chunk
        content_end = match.start() + len(text) - (1 if text.endswith("\r") else 0)
        lines.append(
            {
                "start": match.start(),
                "end": match.end(),
                "text": text,
                "content_end": content_end,
                "newline": newline,
            }
        )

    candidates: list[tuple[int, int]] = []
    span = len(expected)
    for index in range(len(lines) - span + 1):
        actual = lines[index : index + span]
        if len(actual) != span:
            continue
        if not all(
            _normalize_for_match(item["text"].rstrip())
            == _normalize_for_match(expected[line_index].rstrip())
            for line_index, item in enumerate(actual)
        ):
            continue
        last = actual[-1]
        if trailing_newline and not last["newline"]:
            continue
        candidates.append(
            (actual[0]["start"], last["end"] if trailing_newline else last["content_end"])
        )

    result: list[tuple[int, int]] = []
    for candidate in candidates:
        if any(
            existing["end"] > candidate[0] and existing["start"] < candidate[1]
            for existing in result
        ):
            continue
        result.append(candidate)
    return result


def _line_ending(text: str, fallback: str) -> str:
    """The dominant line ending in ``text``, or ``fallback`` when there is none."""
    crlf_count = text.count(CRLF)
    lf_count = text.count("\n") - crlf_count
    if crlf_count == lf_count:
        return fallback
    return CRLF if crlf_count > lf_count else "\n"


def _align_lines(before: list[str], after: list[str]) -> list[int | None]:
    """Longest-common-subsequence alignment of ``after`` lines onto ``before`` lines.

    Returns, for each ``after`` line, the index of the ``before`` line it keeps,
    or ``None`` for inserted lines. Used to reuse each source line's ending when
    a replacement line is unchanged.
    """
    width = len(after) + 1
    table = [0] * ((len(before) + 1) * width)
    for i in range(len(before) - 1, -1, -1):
        base = i * width
        for j in range(len(after) - 1, -1, -1):
            if before[i] == after[j]:
                table[base + j] = table[(i + 1) * width + j + 1] + 1
            else:
                table[base + j] = max(table[(i + 1) * width + j], table[base + j + 1])

    result: list[int | None] = [None] * len(after)
    gap_before: list[int] = []
    gap_after: list[int] = []

    def flush() -> None:
        for j, k in zip(gap_after, gap_before):
            result[j] = k
        gap_before.clear()
        gap_after.clear()

    i = 0
    j = 0
    while i < len(before) and j < len(after):
        if before[i] == after[j]:
            flush()
            result[j] = i
            i += 1
            j += 1
            continue
        if table[(i + 1) * width + j] >= table[i * width + j + 1]:
            gap_before.append(i)
            i += 1
        else:
            gap_after.append(j)
            j += 1
    while i < len(before):
        gap_before.append(i)
        i += 1
    while j < len(after):
        gap_after.append(j)
        j += 1
    flush()
    return result


def _with_region_endings(region: str, replacement: str, fallback: str) -> str:
    """Join ``replacement``'s lines with endings taken from ``region``.

    A replacement line that keeps a source line (per LCS alignment) reuses that
    line's ending; an inserted line takes ``fallback``. The final line gets no
    ending (the text following the match supplies it). Unchanged context inside
    a match therefore keeps its bytes even in a mixed-ending file.
    """
    before = re.split(r"\r?\n", region)
    endings = [match.group(0) for match in re.finditer(r"\r?\n", region)]
    after = replacement.split("\n")

    def key(line: str) -> str:
        return _normalize_for_match(line.rstrip())

    source = _align_lines([key(line) for line in before], [key(line) for line in after])
    out: list[str] = []
    for index, line in enumerate(after):
        if index == len(after) - 1:
            out.append(line)
            continue
        ending = fallback
        kept = source[index]
        if kept is not None and kept < len(endings):
            ending = endings[kept]
        out.append(line + ending)
    return "".join(out)


def _count_before(positions: list[int], offset: int) -> int:
    """Number of sorted positions strictly before ``offset``."""
    low, high = 0, len(positions)
    while low < high:
        middle = (low + high) >> 1
        if positions[middle] < offset:
            low = middle + 1
        else:
            high = middle
    return low


def _match_view(source: str, old_string: str, new_string: str) -> dict:
    """Match ``old_string`` against the LF view of ``source``.

    Offsets are mapped back into the source (undoing removed ``\r`` characters)
    so CRLF and mixed line endings neither block matches nor leak into untouched
    regions. Returns ``{"matches": [...], "replace": callable}``.
    """
    view = source.replace(CRLF, "\n")
    removed = [match.start() - index for index, match in enumerate(re.finditer(r"\r\n", source))]
    file_ending = _line_ending(source, "\n")
    search = old_string.replace(CRLF, "\n")
    replacement = new_string.replace(CRLF, "\n")

    exact = _find_occurrences(view, search)
    if exact:
        matches = exact
    else:
        unicode_matches = _find_occurrences(
            _normalize_for_match(view), _normalize_for_match(search)
        )
        matches = unicode_matches if unicode_matches else _find_line_occurrences(view, search)

    mapped = [
        (start + _count_before(removed, start), end + _count_before(removed, end))
        for (start, end) in matches
    ]

    def replace(match: tuple[int, int]) -> str:
        start, end = match
        region = source[start:end]
        return _with_region_endings(region, replacement, _line_ending(region, file_ending))

    return {"matches": mapped, "replace": replace}


def _miss_hint(source: str, old_string: str, new_string: str) -> str | None:
    """A short hint for a missed ``old_string`` so the next attempt can succeed."""
    view = source.replace(CRLF, "\n")
    replacement = new_string.replace(CRLF, "\n")
    if len(replacement.strip()) >= 20 and _normalize_for_match(replacement) in _normalize_for_match(
        view
    ):
        return "new_string is already in the file, so this edit may already be applied."

    def key(line: str) -> str:
        return re.sub(r"\s+", " ", _normalize_for_match(line)).strip()

    def distinct(line: str) -> bool:
        return any(ch.isalnum() for ch in line)

    lines = view.split("\n")
    search = old_string.replace(CRLF, "\n").split("\n")
    positions: dict[str, list[int]] = {}
    for index, line in enumerate(lines):
        value = key(line)
        if not distinct(value):
            continue
        positions.setdefault(value, []).append(index)

    votes: dict[int, int] = {}
    wanted = 0
    for offset, line in enumerate(search):
        value = key(line)
        if not distinct(value):
            continue
        wanted += 1
        for index in positions.get(value, []):
            votes[index - offset] = votes.get(index - offset, 0) + 1

    if not votes:
        return None
    start, count = max(votes.items(), key=lambda item: item[1])
    if count == 0 or count * 2 < wanted:
        return None

    matched: list[int] = []
    for offset, line in enumerate(search):
        value = key(line)
        index = start + offset
        if value != "" and 0 <= index < len(lines) and key(lines[index]) == value:
            matched.append(index)
    if not matched:
        return None

    from_ = matched[0]
    to = min(matched[-1] + 1, from_ + 12)
    hint_lines = ["The closest lines in the file:"]
    for i in range(from_, to):
        line = lines[i]
        display = line if len(line) <= 200 else line[:200] + "\u2026"
        hint_lines.append(f"{i + 1}: {display}")
    return "\n".join(hint_lines)


# --- path resolution ---


def _edit_target(path_text: str, chat_id: str) -> Path:
    """Resolve an existing, writable file to edit.

    Uploads are read-only; edits are allowed only in the outputs and workspace
    folders.
    """
    token = unquote(path_text.strip())
    if token.startswith("file://"):
        token = urlparse(token).path
    candidates = _candidates(token, chat_id)
    existing = next((p for p in candidates if p.is_file()), None)
    if existing is None:
        if any(p.is_dir() for p in candidates):
            raise ValueError(f"{path_text} is a folder, not a file.")
        raise ValueError(f"File not found: {path_text}. Use list_files to see available files.")

    resolved = existing.resolve()
    outputs = CONFIG.chat_outputs_dir(chat_id).resolve()
    workspace = CONFIG.chat_workspace_dir(chat_id).resolve()
    if not (resolved.is_relative_to(outputs) or resolved.is_relative_to(workspace)):
        raise ValueError(
            "Edits are only allowed in the outputs and workspace folders; "
            "uploads are read-only. Write new files to /mnt/outputs with write_file."
        )
    return resolved


# --- tool ---

EDIT_PARAMETERS = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "File to edit. A bare filename is looked up in outputs, uploads, then the "
                "workspace. Paths like /mnt/outputs/report.md, /mnt/useruploads/notes.txt, "
                "and /workspace/script.py also work. Uploads are read-only; edit files in "
                "outputs or /workspace."
            ),
        },
        "old_string": {
            "type": "string",
            "description": (
                "Exact text to find and replace. Must match exactly once, including "
                "whitespace and indentation, unless replace_all is true."
            ),
        },
        "new_string": {
            "type": "string",
            "description": "Text to replace old_string with. Must differ from old_string.",
        },
        "replace_all": {
            "type": "boolean",
            "description": (
                "Whether to replace every occurrence of old_string. When false, "
                "old_string must match exactly once. Defaults to false."
            ),
        },
    },
    "required": ["path", "old_string", "new_string"],
}


async def edit_file(ctx: ToolContext, args: dict) -> ToolResult:
    path_text = str(args.get("path", "")).strip()
    old_string = args.get("old_string")
    new_string = args.get("new_string")
    replace_all = args.get("replace_all", False)

    if not path_text:
        return ToolResult(content="A path is required.", ok=False)
    if not isinstance(old_string, str):
        return ToolResult(content="old_string must be a string.", ok=False)
    if not isinstance(new_string, str):
        return ToolResult(content="new_string must be a string.", ok=False)
    if old_string == new_string:
        return ToolResult(
            content="No changes to apply: old_string and new_string are identical.",
            ok=False,
            summary="No change",
        )
    if old_string == "":
        return ToolResult(
            content=("old_string must not be empty. Use write_file to create or overwrite a file."),
            ok=False,
            summary="Empty old_string",
        )
    try:
        replace_all = bool(replace_all)
    except (TypeError, ValueError):
        replace_all = False

    try:
        target = _edit_target(path_text, ctx.chat_id)
    except ValueError as exc:
        return ToolResult(content=str(exc), ok=False)
    if not target.is_file():
        return ToolResult(
            content=f"File not found: {path_text}. Use list_files to see available files.",
            ok=False,
            summary="Not found",
        )

    try:
        raw = target.read_bytes()
    except OSError as exc:
        return ToolResult(content=f"Could not read {target.name}: {exc}", ok=False)
    if len(raw) > MAX_EDIT_BYTES:
        return ToolResult(
            content=f"File is too large to edit ({_human_size(len(raw))}, limit {_human_size(MAX_EDIT_BYTES)}).",
            ok=False,
        )
    if b"\x00" in raw[:4096]:
        return ToolResult(
            content=(
                f"{target.name} is binary data, and edit_file only edits UTF-8 text. "
                "Inspect it with the sandbox instead."
            ),
            ok=False,
            summary="Binary file",
        )

    source = raw.decode("utf-8", "replace")

    # Strings that differ only in \r ask to change line endings themselves, so
    # they apply to the exact bytes. Every other edit matches the LF view the
    # model sees and keeps the file's endings.
    endings_only = old_string.replace("\r", "") == new_string.replace("\r", "")
    if endings_only:
        matches = _find_occurrences(source, old_string)

        def replace(match: tuple[int, int]) -> str:
            return new_string
    else:
        view = _match_view(source, old_string, new_string)
        matches = view["matches"]
        replace = view["replace"]

    replacements = len(matches)
    to_replace = matches if replace_all else matches[:1]

    # Apply from last to first so earlier offsets stay valid.
    content = source
    for start, end in reversed(to_replace):
        content = content[:start] + replace((start, end)) + content[end:]

    if replacements == 0:
        hint = _miss_hint(source, old_string, new_string)
        message = (
            f"Could not find old_string in {_sandbox_path(target, ctx.chat_id)}. "
            "It must match exactly, including whitespace and indentation."
        )
        if hint:
            message += f"\n\n{hint}"
        return ToolResult(content=message, ok=False, summary="Not found")

    if replacements > 1 and not replace_all:
        return ToolResult(
            content=(
                f"Found {replacements} matches for old_string, but expected exactly one. "
                "Add more surrounding context to make old_string unique, or set replace_all "
                "to true to replace every occurrence."
            ),
            ok=False,
            summary="Multiple matches",
        )

    if content == source:
        return ToolResult(
            content=(
                f"No changes to apply: {_sandbox_path(target, ctx.chat_id)} already has "
                "those line endings. Line endings follow the file; to change them, write "
                "\\r explicitly in old_string or new_string."
            ),
            ok=False,
            summary="No change",
        )

    temp = target.with_suffix(target.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8")
    temp.replace(target)

    size = target.stat().st_size
    count_word = "replacement" if replacements == 1 else "replacements"
    return ToolResult(
        content=(
            f"Edited {_sandbox_path(target, ctx.chat_id)} ({replacements} {count_word}).\n"
            f"Link it for the user exactly as: {_markdown_link(target, ctx.chat_id)}"
        ),
        summary=f"Edited {target.name} ({replacements} {count_word})",
        data={
            "path": _sandbox_path(target, ctx.chat_id),
            "url": _file_url(target, ctx.chat_id),
            "name": target.name,
            "replacements": replacements,
        },
    )


register(
    Tool(
        name="edit_file",
        description=(
            "Edit the contents of a file by finding and replacing exact text. When editing "
            "text from read_file output, preserve the exact indentation (tabs or spaces) and "
            "omit any line-number prefix. Write line breaks as \\n; the file's existing LF/CRLF "
            "line endings are matched and preserved unless old_string and new_string differ only "
            "in \\r. old_string must match exactly once unless replace_all is true; add more "
            "surrounding context to disambiguate, or set replace_all to true to replace every "
            "occurrence. The edit fails if old_string is not found, and a hint pointing at the "
            "closest lines in the file is returned. Edits are allowed only in the outputs and "
            "workspace folders; uploads are read-only."
        ),
        parameters=EDIT_PARAMETERS,
        handler=edit_file,
    )
)
