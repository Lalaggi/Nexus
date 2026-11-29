from __future__ import annotations

import pytest

from nexus.config import CONFIG
from nexus.tools.base import ToolContext
from nexus.tools.edit import edit_file

CHAT = "editchat"


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(CONFIG, "home", home)
    (home / "useruploads" / CHAT).mkdir(parents=True)
    (home / "outputs" / CHAT).mkdir(parents=True)
    (home / ".workspaces" / CHAT).mkdir(parents=True)
    return ToolContext(chat_id=CHAT, db=None)  # type: ignore[arg-type]


async def test_basic_exact_replacement(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "hello.txt"
    path.write_text("foo\nbar\nfoo\n")

    result = await edit_file(
        ctx, {"path": "/mnt/outputs/hello.txt", "old_string": "bar", "new_string": "baz"}
    )

    assert result.ok is True
    assert result.summary == "Edited hello.txt (1 replacement)"
    assert path.read_text() == "foo\nbaz\nfoo\n"


async def test_replace_all_replaces_every_occurrence(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "repeat.txt"
    path.write_text("foo foo foo")

    result = await edit_file(
        ctx,
        {
            "path": "/mnt/outputs/repeat.txt",
            "old_string": "foo",
            "new_string": "bar",
            "replace_all": True,
        },
    )

    assert result.ok is True
    assert result.summary == "Edited repeat.txt (3 replacements)"
    assert path.read_text() == "bar bar bar"


async def test_non_unique_without_replace_all_fails(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "repeat.txt"
    path.write_text("foo foo foo")

    result = await edit_file(
        ctx, {"path": "/mnt/outputs/repeat.txt", "old_string": "foo", "new_string": "bar"}
    )

    assert result.ok is False
    assert result.summary == "Multiple matches"
    assert "3 matches" in result.content
    assert path.read_text() == "foo foo foo"


async def test_not_found_returns_hint(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "hello.txt"
    path.write_text('def greet():\n    return "hello"\n')

    result = await edit_file(
        ctx,
        {
            "path": "/mnt/outputs/hello.txt",
            "old_string": '    return "hello"\nprint("surprise")',
            "new_string": '    return "hey"\nprint("surprise")',
        },
    )

    assert result.ok is False
    assert result.summary == "Not found"
    assert "Could not find old_string" in result.content
    assert "The closest lines in the file:" in result.content
    assert "return" in result.content
    assert path.read_text() == 'def greet():\n    return "hello"\n'


async def test_empty_old_string_rejected(ctx):
    result = await edit_file(
        ctx, {"path": "/mnt/outputs/x.txt", "old_string": "", "new_string": "y"}
    )
    assert result.ok is False
    assert result.summary == "Empty old_string"


async def test_identical_strings_rejected(ctx):
    result = await edit_file(
        ctx, {"path": "/mnt/outputs/x.txt", "old_string": "same", "new_string": "same"}
    )
    assert result.ok is False
    assert result.summary == "No change"


async def test_crlf_line_endings_preserved(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "crlf.txt"
    path.write_text("line one\r\nline two\r\nline three\r\n")

    result = await edit_file(
        ctx, {"path": "/mnt/outputs/crlf.txt", "old_string": "line two", "new_string": "LINE TWO"}
    )

    assert result.ok is True
    assert result.summary == "Edited crlf.txt (1 replacement)"
    # read_text() translates \r\n -> \n, so compare raw bytes.
    assert path.read_bytes() == b"line one\r\nLINE TWO\r\nline three\r\n"


async def test_whitespace_indentation_must_match(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "indent.py"
    path.write_text("def foo():\n    pass\n")

    # old_string with wrong indentation (pass at column 0) does not match
    # the indented pass at column 4.
    result = await edit_file(
        ctx,
        {
            "path": "/mnt/outputs/indent.py",
            "old_string": "def foo():\npass\n",
            "new_string": "def foo():\n    return 1\n",
        },
    )
    assert result.ok is False
    assert result.summary == "Not found"
    assert path.read_text() == "def foo():\n    pass\n"

    # Correct indentation with surrounding context matches.
    result = await edit_file(
        ctx,
        {
            "path": "/mnt/outputs/indent.py",
            "old_string": "def foo():\n    pass\n",
            "new_string": "def foo():\n    return 1\n",
        },
    )
    assert result.ok is True
    assert path.read_text() == "def foo():\n    return 1\n"


async def test_file_not_found(ctx):
    result = await edit_file(
        ctx, {"path": "/mnt/outputs/does_not_exist.txt", "old_string": "a", "new_string": "b"}
    )
    assert result.ok is False
    assert "File not found" in result.content


async def test_uploads_read_only(ctx):
    (CONFIG.chat_uploads_dir(CHAT) / "uploaded.txt").write_text("do not change")
    result = await edit_file(
        ctx,
        {
            "path": "/mnt/useruploads/uploaded.txt",
            "old_string": "do not change",
            "new_string": "changed",
        },
    )
    assert result.ok is False
    assert "read-only" in result.content
    assert (CONFIG.chat_uploads_dir(CHAT) / "uploaded.txt").read_text() == "do not change"


async def test_workspace_editable(ctx):
    path = CONFIG.chat_workspace_dir(CHAT) / "scratch.py"
    path.write_text("x = 1\n")
    result = await edit_file(
        ctx, {"path": "/workspace/scratch.py", "old_string": "x = 1", "new_string": "x = 2"}
    )
    assert result.ok is True
    assert path.read_text() == "x = 2\n"


async def test_traversal_rejected(ctx):
    result = await edit_file(
        ctx, {"path": "/mnt/outputs/../../evil.txt", "old_string": "a", "new_string": "b"}
    )
    assert result.ok is False


async def test_binary_file_rejected(ctx):
    path = CONFIG.chat_outputs_dir(CHAT) / "bin.dat"
    path.write_bytes(b"\x00\x01\x02binary")
    result = await edit_file(
        ctx, {"path": "/mnt/outputs/bin.dat", "old_string": "binary", "new_string": "text"}
    )
    assert result.ok is False
    assert result.summary == "Binary file"
