#!/usr/bin/env python3
"""Live smoke test for the browser tools (manual; hits example.com).

Not part of the pytest suite. Run via scripts/test-browser.sh, which sets
ASSISTANT_BROWSER_ENABLED=true (and ASSISTANT_BROWSER_NO_SANDBOX=true on
hosts where Chromium's sandbox cannot nest — see BROWSER_PLAN.md §13).
Exercises the real app path: config -> container lifecycle -> CDP -> tools.
"""

from __future__ import annotations

import asyncio
import sys

from nexus.browser_sessions import SESSIONS
from nexus.tools import browser as browser_module
from nexus.tools.base import ToolContext


async def main() -> int:
    ctx = ToolContext(chat_id="browser-smoke", db=None)  # type: ignore[arg-type]
    opened = await browser_module.browser_open(ctx, {"url": "https://example.com/"})
    print(opened.content[:1200])
    if not opened.ok:
        print("SMOKE FAILED: browser_open not ok", file=sys.stderr)
        return 1
    sid = opened.data["session_id"]
    try:
        snap = await browser_module.browser_snapshot(
            ctx, {"session_id": sid, "find": "Example"}
        )
        print("--- snapshot find ---")
        print(snap.content[:800])
        read = await browser_module.browser_read_page(ctx, {"session_id": sid})
        print("--- read_page ---")
        print(read.content[:800])
        if not read.ok or "Example Domain" not in read.content:
            print("SMOKE FAILED: read_page did not contain Example Domain", file=sys.stderr)
            return 1
    finally:
        await browser_module.browser_close(ctx, {"session_id": sid})
        await SESSIONS.close_all()
    print("BROWSER SMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
