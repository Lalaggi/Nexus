"""Seed synthetic long chats for the Android perf harness (TODO item 6).

Creates two deterministic chats in a *throwaway* Nexus database:

- ``perf fixture — many short``: 150 short turns (300 messages).
- ``perf fixture — few long``: 12 turns whose assistant replies are ~9k
  characters of Markdown (headings, code blocks, a table, maths, lists)
  with search/sandbox tool events attached.

Shape (c) from the TODO — a long draft being typed — is produced by the
in-page driver (`window.__nexusPerf.typeText`) rather than stored data.

Usage (always against an isolated data dir, never the real deployment)::

    ASSISTANT_DATA_DIR=/tmp/opencode/nexus-perf/data \\
    ASSISTANT_HOME=/tmp/opencode/nexus-perf/home \\
    ASSISTANT_SECRET_KEY_FILE=/tmp/opencode/nexus-perf/secret.key \\
    uv run python scripts/perf-fixture.py

The server serving that data dir must use the same env (same encryption
key) for the seeded rows to decrypt. The script refuses to run when
``ASSISTANT_DATA_DIR`` is unset so it cannot hit the real ``data/`` by
accident. Re-running replaces the two fixture chats.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from nexus.db import Database  # noqa: E402

MANY_SHORT_TURNS = 150
FEW_LONG_TURNS = 12
MANY_SHORT_TITLE = "perf fixture — many short"
FEW_LONG_TITLE = "perf fixture — few long"


def short_user(index: int) -> str:
    return f"Short question {index}: what is the weather like in Oslo today?"


def short_assistant(index: int) -> str:
    return (
        f"Answer {index}: mild and dry in Oslo, around 12°C with a light "
        f"north-westerly breeze. See [the forecast](https://example.com/fc-{index})."
    )


def long_markdown(index: int) -> str:
    """One ~9k-character assistant reply exercising every renderer path."""
    code_lines = "\n".join(
        f"    value_{n} = compute(step={n}, seed={index} * 1000 + {n})  # step {n}"
        for n in range(60)
    )
    table_rows = "\n".join(
        f"| row-{n} | {index * 100 + n} | {(index + 1) * (n + 3)} | stable |" for n in range(14)
    )
    list_items = "\n".join(
        f"{n}. Checklist item {n} for fixture reply {index} with enough text "
        f"to wrap on a narrow phone screen when the answer is rendered."
        for n in range(1, 11)
    )
    return f"""## Fixture reply {index}: a long answer

This is a synthetic long assistant message used to measure typing and
scrolling cost on Android (TODO item 6). It deliberately mixes prose,
code, tables, and maths so a single mounted row is expensive to render,
the way a real long answer with highlighted code and KaTeX is.

Inline maths like $E = mc^2$ and $\\sum_{{n=1}}^{{20}} n^2$ appear in the
prose, and pricing stays literal: costs $5 and $10 are not equations.

### Python block

```python
def fixture_{index}():
    total = 0
{code_lines}
    return total
```

### Results table

| name | input | output | status |
| --- | --- | --- | --- |
{table_rows}

### Display maths

$$\\int_0^1 x^{index} \\, dx = \\frac{{1}}{{{index + 1}}}$$

### Checklist

{list_items}

> A blockquote with a citation [!{index}](https://example.com/source-{index})
> so the citation-bubble path is exercised too.

Closing paragraphs repeat the pattern several times so the message stays
several screens tall on a phone: scrolling through it forces the
virtualizer to measure, unmount, and remount expensive rows, and typing in
the composer while it is mounted is exactly the reported lag scenario.
Each paragraph restates that the fixture is deterministic, seeded data —
never a real conversation — so runs remain comparable across builds.
"""


def long_tool_events(index: int) -> list[dict]:
    return [
        {
            "id": f"perf-search-{index}",
            "name": "web_search",
            "args": {"query": f"fixture topic {index}"},
            "ok": True,
            "summary": "6 results",
            "duration": 420,
            "data": {
                "query": f"fixture topic {index}",
                "results": [
                    {
                        "title": f"Fixture source {n} for reply {index}",
                        "url": f"https://example.com/src-{index}-{n}",
                        "snippet": "A short snippet describing the fixture source.",
                    }
                    for n in range(6)
                ],
            },
        },
        {
            "id": f"perf-sandbox-{index}",
            "name": "sandbox",
            "args": {"command": f"python3 fixture_{index}.py"},
            "ok": True,
            "summary": "exit 0",
            "duration": 900,
            "data": {
                "exit_code": 0,
                "stdout": "\n".join(f"fixture {index} step {n}: ok" for n in range(40)),
                "stderr": "",
            },
        },
    ]


async def _replace_fixture_chats(db: Database) -> None:
    for chat in await db.list_chats():
        if chat.get("title") in {MANY_SHORT_TITLE, FEW_LONG_TITLE}:
            await db.delete_chat(chat["id"])


async def seed(db: Database) -> dict:
    """(Re)create the fixture chats on an open database; return stats."""
    await _replace_fixture_chats(db)
    stats: dict[str, dict] = {}

    chat = await db.create_chat(MANY_SHORT_TITLE, model="perf-fixture", provider="test")
    total_chars = 0
    for i in range(MANY_SHORT_TURNS):
        for role, body in (("user", short_user(i)), ("assistant", short_assistant(i))):
            total_chars += len(body)
            await db.add_message(chat["id"], role, body, model="perf-fixture")
    stats["many_short"] = {
        "chat_id": chat["id"],
        "title": MANY_SHORT_TITLE,
        "turns": MANY_SHORT_TURNS,
        "messages": MANY_SHORT_TURNS * 2,
        "total_chars": total_chars,
    }

    chat = await db.create_chat(FEW_LONG_TITLE, model="perf-fixture", provider="test")
    total_chars = 0
    longest = 0
    for i in range(FEW_LONG_TURNS):
        user_body = f"Long answer {i}: please explain this in full detail."
        body = long_markdown(i)
        total_chars += len(user_body) + len(body)
        longest = max(longest, len(body))
        await db.add_message(chat["id"], "user", user_body, model="perf-fixture")
        await db.add_message(
            chat["id"],
            "assistant",
            body,
            reasoning="Fixture reasoning: " + ("thinking aloud. " * 40),
            tool_events=long_tool_events(i),
            model="perf-fixture",
        )
    stats["few_long"] = {
        "chat_id": chat["id"],
        "title": FEW_LONG_TITLE,
        "turns": FEW_LONG_TURNS,
        "messages": FEW_LONG_TURNS * 2,
        "total_chars": total_chars,
        "longest_message_chars": longest,
    }
    return stats


async def _main_async(data_dir: Path) -> dict:
    from nexus.crypto import get_cipher

    db = Database(data_dir / "nexus.db", cipher=get_cipher())
    await db.connect()
    try:
        return await seed(db)
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.parse_args()
    data_dir = os.environ.get("ASSISTANT_DATA_DIR", "").strip()
    if not data_dir:
        raise SystemExit(
            "Refusing to run without ASSISTANT_DATA_DIR: set it to an isolated "
            "throwaway data dir (see the usage example in this file's docstring)."
        )
    stats = asyncio.run(_main_async(Path(data_dir).expanduser()))
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
