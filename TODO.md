# TODO — Planned Work & Backlog

Canonical backlog for Nexus. Items here are **not yet implemented**. When an item is done, move it to `COMPLETED.md` and remove it from here.

Items are grouped roughly in suggested implementation order (lowest risk first), consistent with `CLEANUP_PLAN.md` § "Order of Implementation".

## Frontend (`web/src/`) — code hygiene

### 1. Split `App.tsx` (~1200 lines) — god component

**Problem:** `App.tsx` handles boot/auth, chat loading, streaming, message draft, attachments, file listing, task updates, settings save/test, and rendering. It is hard to read, test, or modify in isolation.

**Plan:** Extract into focused modules and hooks:

- `useChats.ts` — chat list, create, delete, load, refresh.
- `useStream.ts` — `startStream`, SSE handling, abort/stop, optimistic messages.
- `useFiles.ts` — `fetchFiles`, `changeFileKind`, `refreshFiles`.
- `ChatHeader.tsx` — topbar title, provider chip, task/files buttons, settings.
- `ComposerDock.tsx` — composer wrapper + composer note text.
- Keep `App.tsx` as the composition root only (state + wiring).

### 2. Split `SettingsDialog.tsx` (~1200 lines)

**Problem:** One file contains the dialog shell plus three full category panels (Provider, Personalisation, Stats) and the model catalog.

**Plan:** Split into:

- `SettingsDialog.tsx` — dialog shell, tabs, save/test/notify wiring only.
- `ProviderPanel.tsx` — provider API keys, model catalog, custom models, test connection.
- `PersonalisationPanel.tsx` — name, temperature, custom instructions, notes.
- `NotesPanel.tsx` — notes list + add/remove form (split out of Personalisation).
- `StatsPanel.tsx` — sandbox status, storage, SearXNG.

### 3. Split `ToolTimeline.tsx` (~680 lines)

**Problem:** Event grouping, group titles/previews, per-kind body renderers, and the top-level `WorkGroup`/`ToolTimeline` are all in one file.

**Plan:** Extract:

- `grouping.ts` — `groupEvents`, `groupTitle`, `groupPreview`, `kindOf`, `iconFor`.
- `bodies.ts` — per-kind renderers (`GoalBody`, `TasksBody`, `SearchBody`, `FetchBody`, `WriteBody`, `CodeBody`, `FileLinks`).
- Keep `ToolTimeline.tsx` for the top-level summary/worklog rendering only.

## Big features (deferred)

### 4. Headless browser / `browser_*` tools (JS-rendered pages)

**Goal:** read pages that `web_fetch` cannot: JS-rendered SPAs, content that only
appears after scrolling (infinite scroll / lazy load), click-to-reveal content,
and client-side-rendered tables/feeds — by actually driving a headless browser
(open, scroll, wait, click, fill) instead of scraping raw HTML to Markdown.

**Why this is not just an extension of `web_fetch`:** `web_fetch`
(`tools/webfetch.py`) is httpx + trafilatura on the raw response, with no JS
execution, and is deliberately SSRF-hardened (hostname resolved once, connection
pinned to a validated public IP, private/loopback/link-local blocked, 3 MB cap).
A real browser reopens every one of those questions: it does its own DNS,
follows redirects, and runs page JS that can fetch/XHR/WebSocket to arbitrary
hosts. The reuse-`_prepare_request` check is therefore necessary but not
sufficient (TOCTOU / DNS-rebinding) — see Security below.

**Open decision — where does the browser run? (decide before writing tools)**

- **In the app process (host Playwright):** simplest to wire up, worst option.
  Chromium (~hundreds of MB plus system libraries) would run as the app user,
  next to `~/.config/nexus/secret.key` and the database, executing arbitrary
  website JS. Do not do this.
- **Inside the existing `sandbox` tool, per call:** isolated, but the sandbox is
  a fresh `--rm` container per call (768 MB / 1 CPU / 128 PIDs, read-only root)
  — state dies between calls, cold-starting Chromium every call is slow, and a
  multi-step scroll/click flow cannot hold a session without bolting a daemon
  onto a tool designed to be one-shot.
- **Separate long-lived browser container (preferred direction):** a dedicated
  Podman container (its own Containerfile/setup script, like `sandbox/`),
  running Chromium + a Playwright driver, with no host mounts, dropped caps,
  and its own memory/CPU/PID caps. Nexus talks to it (Playwright
  `connect_over_cdp`, or the Python driver in-process against a CDP endpoint)
  and holds the session registry. Fits the existing sandbox isolation story;
  costs a heavier install and a new health/status surface (cf. `sandbox_status()`
  in Settings → Stats).
- **Driver choice to evaluate in the spike, not by assumption:** Playwright
  (Python async API — matches the backend — or Node) vs. raw CDP against
  headless Chromium vs. lighter engines (e.g. Lightpanda: fast, incomplete).
  Playwright is the incumbent and its accessibility-tree snapshots (below) are
  the right model-facing representation, but verify size/startup/RAM.

**Shape (stateful `browser_*` set, phase 2)**

- `browser_open(url)` → `session_id`, title, final URL, and a first snapshot.
- `browser_snapshot(session_id)` → Playwright ARIA snapshot with stable element
  refs (`e12`, …). This — not raw HTML — is what the model clicks/fills by ref.
- `browser_read_page(session_id, start_char/section/query?)` → rendered text,
  reusing `web_fetch`'s extraction/pagination conventions where possible.
- `browser_scroll(session_id, direction/amount/to_selector)` → scrolls, waits
  for lazy content, returns only the newly revealed viewport text.
- `browser_click(ref)`, `browser_fill(ref, text)` / `browser_type`, `browser_press`,
  `browser_wait_for(selector|text, timeout)`, `browser_navigate` (back/forward/reload),
  `browser_close(session_id)`.
- Sessions live in an in-process registry keyed by `chat_id` (like `runs.py`):
  idle TTL (e.g. 15–30 min), a global concurrency/memory cap, cleanup on expiry
  and on interpreter shutdown. Decide: one page per session in v1 (no tabs/popups).

**Security — non-negotiables and open questions**

- **SSRF/egress:** block private/reserved/loopback at the browser container's
  network layer (egress firewall or filtering proxy), *plus* Playwright request
  interception as defence-in-depth. A URL check in Python alone does not cover
  redirects, subresources, or JS-initiated requests. This needs a local test
  page proving LAN/localhost targets are unreachable.
- **No logged-in browsing in v1:** fresh ephemeral context per session, cookies
  destroyed on close, no persistent profile, no stored credentials. Anything
  needing a login is out of scope until a credential story is designed.
- **No arbitrary `browser_evaluate` in v1:** model-supplied JS defeats request
  interception and invites exfiltration; add only behind a separate decision.
- **Resource limits:** navigation/action timeouts, cap on sessions/pages per
  chat, downloads blocked, popups/new tabs blocked or handled explicitly.
- **Prompt injection:** rendered page text is untrusted data, same as
  `web_fetch` — but an interactive browser can wander further, so prompt
  guidance should keep `web_fetch` first (cheap, static) and browser for
  JS/interactive pages only. Bot walls/CAPTCHAs will block headless Chromium on
  some sites; surface that failure and fall back, never try to solve them.

**Work items (phased)**

- *Phase 0 spike:* stand up Chromium+Playwright in a throwaway container;
  measure cold start, RAM per page, and behaviour on a JS-heavy page, an
  infinite-scroll page, and a bot-walled page. Decide driver + hosting from
  step 2 above.
- *Phase 1 MVP (smallest useful):* ephemeral render-only mode — navigate, wait
  for load/`networkidle`/a selector, extract via the existing trafilatura path,
  close. No session persistence or interaction. Proves the stack and covers
  most JS-only pages.
- *Phase 2:* session registry + the `browser_*` tools above; config flags
  (e.g. `ASSISTANT_BROWSER_ENABLED`, container/image settings beside the
  `sandbox_*` ones in `config.py`); health check in Settings → Stats; tool
  descriptions + system-prompt guidance (`prompt.py`); `docs/tools.md`.
- *Tests:* local fixture server serving static, JS-rendered, and lazy-scroll
  pages; assert rendered content is read, scrolling reveals more, and
  private/local targets are blocked. No live-internet tests.
- *Optional later:* `browser_screenshot` for vision models; selector-scoped
  extraction; PDF/image capture from rendered pages.

## Notes

- `CLEANUP_PLAN.md` item 6 (add public `db.get_message()`) and item 7 (move `import re` to top of `tools/notes.py`) are already done in the current code.
