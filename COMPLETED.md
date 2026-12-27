# Completed Work

Canonical record of features and polish items that have been implemented and shipped. Items here were previously tracked in `FUTURE_PLANS.md`, `MOBILE_APP_PLANS.md`, or the git history, and are marked "Done".

## Frontend code hygiene

### Split `App.tsx` (TODO item 1) ✅
Pure refactor, no behavior change. `App.tsx` 2,293 → 974 lines, now only the composition root (boot/auth, cross-cutting actions, panel state, rendering wiring). Extracted flat in `web/src/` alongside the existing hooks: `useStream.ts` (SSE handling, reconnect, start/stop), `useChats.ts`, `useFiles.ts`, `useAvailableModels.ts`, `useToast.ts`, `useSidebarDrag.ts`, `streamHelpers.ts` (pure helpers), plus components `ChatHeader.tsx` and `ComposerDock.tsx`. Boot/auth, `resetToNew`, optimistic send/edit actions, and panel state deliberately stayed in App (composition-root logic).

### Split `SettingsDialog.tsx` (TODO item 2) ✅
Pure refactor, exported API/props unchanged. `SettingsDialog.tsx` 2,264 → 898 lines (shell only: state, save/test wiring, tabs/mobile cards, footer), plus `ProviderPanel.tsx` (incl. `ModelCatalogPanel`), `PersonalisationPanel.tsx`, `NotesPanel.tsx`, `StatsPanel.tsx`, and `IntegrationsPanel.tsx` (email + GitHub/GitLab — a category the TODO sketch didn't list but a clean seam).

### Split `ToolTimeline.tsx` (TODO item 3) ✅
Pure refactor, exported API unchanged. `ToolTimeline.tsx` 780 → 198 lines (top-level summary/worklog), plus `toolTimeline/grouping.tsx` (event grouping/titles/previews) and `toolTimeline/bodies.tsx` (per-kind body renderers). `.tsx` rather than `.ts` because the moved code returns JSX; subfolder avoids generic filenames in the flat `components/` directory.

Verified together: `npx tsc --noEmit` exit 0 and `npm run build` exit 0.

## Headless browser (`browser_*` tools)

### Browser automation, Phases 0–2 ✅
Design: `BROWSER_PLAN.md` (researched against Playwright MCP, Chrome DevTools MCP, Stagehand, browser-use, screenshot-CUA). Opt-in (`ASSISTANT_BROWSER_ENABLED`, default off).
- **Own container:** `browser/Containerfile` + `scripts/build-browser.sh` build a long-lived Chromium image run by `src/nexus/browser_container.py` via the sandbox Podman path (dedicated account, dropped caps, read-only root, **no mounts**, memory/CPU/PID caps), CDP published on loopback only. A tiny in-image forwarder (`browser/cdp_forwarder.py`) exists because current Chromium binds CDP to container-loopback only. This is separate from the code sandbox tool/container.
- **Tools:** `src/nexus/tools/browser.py` registers `browser_open/snapshot/read_page/click/fill/type/fill_form/select_option/press_key/scroll/wait_for/navigate/close` only when enabled. `src/nexus/browser_sessions.py` holds the session registry (chat-owned, idle TTL reaped on calls, session cap), AI-mode aria snapshots via Playwright (`page.aria_snapshot_json(mode="ai")`) with `aria-ref=` locators, snapshot slicing/`find=`/truncation, and stale-ref errors. `browser_read_page` reuses `web_fetch`'s extraction + `windowed_text` paging on the rendered DOM.
- **Security:** layered SSRF — initial URL validation like `web_fetch`, plus a per-request route guard (and WebSocket guard) aborting any host that does not resolve *only* to globally routable addresses. Phase 0 spike proved coverage for JS `fetch`, redirects, WebSockets, and service-worker fetches (fixture secret hit-count stayed 0). No `browser_evaluate`, downloads/uploads/tabs blocked, ephemeral contexts only, bot walls reported never solved. `ASSISTANT_BROWSER_NO_SANDBOX` opts out of Chromium's own sandbox where nested user namespaces are forbidden (this host).
- **Prompt/UI/settings:** `prompt.py` browser guidance gated on the flag; `browser_status()` beside `sandbox_status()` in `/api/settings` + `/api/health`, rendered in Stats; timeline `browser` group + `BrowserBody`.
- Life-cycle fixes from testing: the context popup handler must not close the session's own first page (fixed + covered by integration tests).
- Tests: unit `tests/test_browser_sessions.py` + `tests/test_browser_tools.py` (snapshot formatting, egress table, registry TTL/cap/ownership, handler validation with a fake page, prompt gating) in the default suite (341 passed); gated real-container suite `tests/test_browser_integration.py` (JS render/click/fill, batch form + select + submit, lazy scroll, private-target blocking incl. redirect and page-JS fetch) — 4 passed with `NEXUS_BROWSER_INTEGRATION=1`; live smoke `scripts/test-browser.sh` against example.com passes.
- Not done (plan Phase 3, on demand): screenshots for vision models, uploads/downloads, snapshot diffs, record/replay, any `browser_evaluate`.
- **Post-release fixes from a live Wikipedia test (2026-12-27):** `browser_press_key` passed `timeout=` to `Keyboard.press()` (Python API takes `delay=` only) — instant TypeError; `browser_navigate back` could brick the session because Chromium's back-forward cache restoration via CDP closed the target, and the snapshot fallback called `page.accessibility` (removed in Playwright 1.66); ref actions on replaced elements hung 30s. Fixes: container runs Chromium with `--disable-back-forward-cache`; snapshots retry and fall back to a body-scoped aria snapshot (never `page.accessibility`); blank-page (`about:blank`) snapshots succeed as a minimal tree; history navigation reports no-ops gracefully and a failed navigation refreshes refs instead of poisoning the session; ref actions probe `count()` first and use 10s action timeouts so stale refs fail in ~0s. Verified live on Wikipedia (click in-article link → back → forward, press Enter/Escape, stale ref) plus a 5-test real-container integration suite.

## Performance (Android / WebView)

### Android typing lag in long chats (TODO item 6) ✅
Measured first on a real phone (CPH2663, Android 16, WebView 159) against an isolated local test server (`adb reverse` to 127.0.0.1:8849, throwaway DB — never the homeserver deployment), then fixed only what the numbers indicted.
- **Harness (dev-gated, inert normally):** `web/src/perf.ts` — enabled only by `?perf=1` / localStorage `nexus.perf=1`; collects longtask/event timings, per-keystroke handler cost, scroll frame times, DOM/heap, and render counts (`window.__nexusPerf`). React `<Profiler>` does not fire in production builds, so render counting is done by in-body counters (`recordRender`) behind the same gate.
- **Fixture + driver:** `scripts/perf-fixture.py` seeds two deterministic chats (150 short turns; 12 turns with ~6.7k-char Markdown/tool replies) into an isolated data dir and refuses to run without one. `scripts/perf-drive.mjs` drives the harness over raw CDP with Node built-ins only (fetch + WebSocket — no Playwright dependency, so it works on deployments without it): synthetic typing, real `Input.dispatchKeyEvent` keys, typing with a long draft present, and driven scrolling. Prerequisite discovered the hard way: the WebView DevTools socket only appears for **debuggable** builds, so measure with a debug build re-signed with the release key (data-preserving install).
- **Baseline (few-long fixture):** every keystroke re-rendered the whole chat — 408 keys produced 408 longtasks (29.3s total), mean handler+commit cost 66.5ms (p95 86ms), real keydown-to-paint 92ms. Render counts: ChatView 408, MessageView 2040 (5 mounted × every key — memo defeated by recreated callbacks from `App`, where draft state lives), Markdown 1224 (3 replies re-parsed per key: react-markdown + highlight + KaTeX). Many-short showed the same storm cheaper (10.1ms mean). Exonerated: long-draft typing cost identical to empty-draft (composer auto-grow layout read is not the bottleneck here); scrolling already at 16.6ms median frames with no slow frames.
- **Fix:** stable delegates for App→ChatView/Sidebar callbacks (`latestActionsRef` mirror in `App.tsx`, same pattern as `loadChatRef`), `memo` on `ChatView`, `Sidebar`, and `Markdown`. Streaming still re-renders correctly (content changes per token).
- **After (same fixture + device + harness):** few-long driven keys 66.5ms → **3.6ms mean** (p95 86→4.5ms, max 120→12ms), longtasks 408 → **0**, MessageView/Markdown renders per 408 keys 2040/1224 → **0**, real-key latency 92ms → 24ms (the two-frame paint floor, now equal across both fixtures). Many-short driven keys 10.1ms → 4.1ms. Scroll unchanged (16.6ms median, 0–1 slow frames).
- Files: `web/src/perf.ts`, `web/src/App.tsx`, `web/src/components/ChatView.tsx`, `web/src/components/Sidebar.tsx`, `web/src/components/Markdown.tsx`, `web/src/components/MessageView.tsx` (counter only), `scripts/perf-fixture.py`, `scripts/perf-drive.mjs`.

## Core features

### Clarifying questions / `ask_questions` ✅
The model can pause a turn and ask structured questions in an interactive card instead of guessing or asking in prose. Modeled on OpenCode's `question` tool semantics (short header per question, labeled choices with optional descriptions, multiple choice, always-available free-form answer unless opted out, dismissing cancels), adapted to Nexus's branch-tree runs; implementation is original.
- Tool: `src/nexus/tools/clarify.py` validates and normalizes the payload (1–6 questions, unique slug ids, ≤8 options each; OpenCode `multiple`/`custom` aliases accepted; invalid payloads are ordinary retryable tool errors), persists the set on the asking assistant node, and returns `awaiting_user`. `ToolResult.awaiting_user` + `ToolContext.message_id/node_id` in `tools/base.py`.
- Backend: `questions`/`answers` encrypted JSON columns on `messages`/`message_versions` (migrated in place, encrypted at rest like `tool_events`); `db.get_pending_questions` reads the active branch path, `set_questions_status` moves a set between pending/answered/discarded/superseded. `agent.py` stops the loop on an `ask_questions` result, emits a `question` SSE event, and finishes the turn as version status `awaiting_user` with `awaiting_user`/`questions` on `done` (also carried by run snapshots/terminal events in `runs.py`). Answered sets replay their answers on the original tool result in later contexts.
- Routes: `POST /api/chats/{id}/questions/{set_id}/answer` validates against the stored set, stores a normal user message (readable Q/A text + structured `answers` metadata), and streams the next reply like a composer send; `POST .../discard` dismisses without a turn. Edit-resend/regenerate past the asking reply discards the set; a plain send supersedes it; branch switching keeps each branch's set. `GET /chats/{id}` and switch-branch return `pending_questions`.
- Web: `QuestionCard` in the chat thread (native radio/checkbox fieldsets, 48px targets, 16px inputs so phones don't zoom, single-column layout that works at every width, draft answers kept in session storage across virtualized unmounts and reloads), read-only rendering for answered/dismissed/superseded sets, composer locked while pending, stream handling for `question`/`done`/`snapshot`, answer submission and dismiss with rollback on failure. System prompt: ask only when a wrong guess would be costly, batch into one call, never re-ask after a dismissal.
- Tests: `tests/test_clarify_questions.py` (validation, persistence, agent pause, context replay, answer/discard/supersede/edit routes) plus prompt assertions.

### Usable model selection and visible API errors ✅
- The composer lists only enabled catalog models whose provider has an enabled key and whose bound account (if any) still exists and is enabled. A new chat, chat load, or fresh default uses the first usable model when the stored default cannot run, instead of starting a turn that the backend must reject.
- Hard 4xx failures (`400`, `403`, `404`, …) from starting a stream are shown as an inline error and finish the turn immediately; they are no longer treated as a temporary disconnect. If a reconnected run has neither an active backend run nor persisted output, the UI explains that the response never started rather than showing an empty reply.
- Catalog entries left enabled after their provider's last key was removed are automatically disabled on startup, when settings load, and after account create/update/delete. The settings toggle then shows an unchecked, locked state instead of an enabled model the user cannot switch off. A fresh install with no keys keeps its seeded catalog untouched, and tests cover provider loss, missing/disabled bound accounts, and the fresh-install case.
- Verified against the live NIM key and in Chromium: a real Nemotron turn completes and survives reload; a forced `400 No API key configured for OpenRouter` renders inline with no "Reconnecting" state.

### Omnimodal file reading (OpenRouter) ✅
- `read_file` classifies files by MIME type against the catalog model's OpenRouter-listed `input_modalities` and returns native parts in OpenRouter's global Chat Completions format (`input_audio`, `video_url`, `file` for PDFs, `image_url` for rendered images), letting OpenRouter convert per upstream host. Audio/video require the modality to be explicitly listed and OpenRouter as provider; PDFs ride OpenRouter's parser on any model. Attached audio/video/PDFs in user turns take the same path in `build_context`, gated by the target model's modalities, with per-file/per-turn payload caps. Tests: `tests/test_files_tools.py`, capability parsing in `tests/test_providers.py`.

### Sandbox scratch, status honesty, and reversible setup ✅
- Sandbox calls run with `TMPDIR` on a per-call `/workspace/.tmp/run-…` directory (removed afterwards), so pip installs of large wheels no longer exhaust the 256 MB `/tmp` tmpfs with `ENOSPC` while the workspace has free space. The tmpfs size is configurable and the recon blocklist now actually matches `/proc/mounts`/`mount`/`lsblk` patterns.
- `sandbox_status` reports `isolation: dedicated|partial|development` with a warning for non-dedicated modes (surfaced in Settings) instead of silently presenting host-filesystem fallback as ready.
- `setup-sandbox-user.sh` is manifest-based (`/var/lib/nexus-sandbox/manifest`), supports `--dry-run` without root, makes the host nftables guard opt-in (`--with-firewall`, off by default), and refuses to adopt a pre-existing disk image without recording it (`--adopt-existing`). `teardown-sandbox-user.sh` removes only recorded artifacts (dry-run unless `--yes`; data kept unless `--purge-data`).
- **Dedicated mode actually runs from the app's working directory.** Every podman invocation (status probes, `run`, timeout cleanup) now executes with `cwd=/`: `sudo -u sandbox` inherits the caller's directory and fails with `cannot chdir` when the target account cannot traverse it — the app lives in the app user's 0700 home, so after setup every probe and tool call died before podman started. `test-sandbox.sh` runs from `/`, `build-sandbox.sh` runs its wrapper calls from `/` too, and `test-sandbox.sh` uses the app's exact `keep-id` mapping (the dedicated account's uid/gid, not a hardcoded 1000:1000) because rootless storage re-chowns the whole image layer once per distinct mapping — a mismatched test mapping would flip the layer and storm the disk on every test ↔ app alternation. Verified on a live deployment (Debian 13): dedicated mode, image built on the capped filesystem, smoke test 5/5; a mapping's first run pays a one-time multi-minute `storage-chown-by-maps`, then starts containers in under a second. The setup script now prints Debian package names for missing prerequisites (Arch already covered). Tests: `tests/test_sandbox_tool.py` (cwd assertions for both the status probes and `run_sandbox`).

### Upstream-host-aware reasoning replay ✅
- Each reasoning step records the upstream host OpenRouter served it from. Encrypted/signature-bearing `reasoning_details` replay natively only on an exact match or when routing pins that host; portable reasoning replays across same-slug/same-family OpenRouter models; a reasoning-worded 400 retries once with opaque details stripped. Tests: `tests/test_reasoning_replay.py`, `tests/test_retry.py`, `tests/test_providers.py`.

### Background-safe reconnectable runs ✅
- Runs are now owned by the backend, not the HTTP request. `src/nexus/runs.py` keeps a `RunRegistry` keyed by assistant message id: each run owns its `run_turn` task, a monotonic event log, subscriber queues, aggregate UI state, and a cancel event. A dropped client only unsubscribes; only `POST /api/chats/{id}/stop` cancels the turn.
- New `GET /api/chats/{chat_id}/runs/{message_id}/stream?after=<seq>` replays events after a cursor and then follows live events. A zero or stale cursor gets a `snapshot` event with the full current content, reasoning, tool timeline, duration, and version info, so a reload never duplicates or loses text.
- Progress is persisted every ~2 seconds and on tool boundaries (`db.save_message_progress`), and the active version stays `streaming` until the final `update_message` writes `complete`, `error`, or `interrupted`. On startup, orphaned `streaming` versions become `interrupted` so a crashed backend leaves a coherent, continuable message.
- `GET /api/chats/{id}` returns `active_run` (`message_id`, `seq`, `status`) so the frontend can reattach after a reload. The 15-second SSE comment is now only a liveness ping; disconnects are normal.
- Frontend: `App.tsx` tracks `{chatId, messageId, seq}` for the active run, reconnects with backoff instead of finalising `_No response._`, handles `snapshot`/`meta`/`done` uniformly, and reattaches on `visibilitychange`, `online`, Capacitor `appStateChange`, and `resume`. Explicit Stop asks the backend to cancel and then collects the cancelled `done`; switching versions or leaving the chat abandons the local reader without cancelling anything else.
- `MessageView` shows an **Interrupted** banner with Continue for replies left partial by a backend restart.
- Tests: `tests/test_runs.py` (sequence/replay/snapshot/terminal/subscriber/registry), route tests for `active_run`, replay, disconnect-not-cancel, and streaming through the registry, plus startup recovery and progress persistence. Frontend: `npx tsc --noEmit` and `npm --prefix web run build`.

### On-demand loading for long conversations ✅
- Opening a chat fetches the newest 24 messages and their versions. Scrolling near the top fetches an older page by cursor and inserts it without moving the message being read.
- `ChatView` mounts only the messages near the viewport. Rows are measured as Markdown, media, and tool details change height. Streaming follows the newest reply while at the bottom, and **Jump to latest** resumes following from older history.
- The existing full-chat API remains available when called without paging parameters. Tests cover cursor ordering, appending during pagination, and version data.

### Multiple provider accounts and per-model key binding ✅
- New `provider_accounts` table stores any number of named API keys per provider, with the key and account options encrypted at rest.
- Accounts have a label, optional base URL, enabled/default state, and OpenRouter `zdr` / `data_collection` / routing options. The **Require ZDR** flag adds `provider.zdr: true` to requests made with that key.
- `model_catalog.account_id` binds a model to a specific account. Empty uses the provider default; a missing or disabled bound account is a hard error, never a silent fallback to another key.
- Existing `nim_api_key` / `openrouter_api_key` settings migrate into the provider's first default account on startup. Environment keys remain available as read-only fallback accounts.
- `Database._migrate_schema` upgrades older databases in place: it adds missing columns first, then creates indexes that depend on them. This fixes the startup failure where `idx_model_catalog_account` was created before `model_catalog.account_id` existed.
- Model sync runs per account and prefers OpenRouter's key-scoped `/models/user` endpoint, so models available only on a non-ZDR key are discovered and bound to it automatically. Provider metadata (context length, modalities, supported parameters) is stored as JSON.
- Frontend Provider settings now manage account lists (add, edit/replace key, test, enable/disable, make default, remove) and each model row has an account selector.
- Tests: `tests/test_provider_accounts.py`.

### LaTeX math rendering ✅
Assistant replies and Markdown file previews render LaTeX with KaTeX instead of showing raw `$…$` source.
- `web/src/components/Markdown.tsx` adds `remark-math` + `rehype-katex` to the ReactMarkdown pipeline; KaTeX errors render inline in `--error` rather than throwing mid-stream.
- `web/src/mathDelimiters.ts` normalises `\(…\)` → `$…$` and `\[…\]` → `$$…$$` before parsing, skipping fenced code blocks and inline code spans.
- Currency heuristic: a candidate `$…$` span is escaped as literal text instead of parsed as an equation when its body ends in whitespace (`$5 and $10`), its would-be closing `$` is followed by a digit opening another amount (`$15m … **$1 salary**`, `$5-$10`), or its body crosses a paragraph break or a Markdown link destination; well-formed spans are copied whole so a closing `$` is never mistaken for an opener.
- `web/src/main.tsx` imports `katex/dist/katex.min.css`; `web/src/styles.css` sizes maths to the message typography and lets wide display equations scroll horizontally.
- Dependencies: `katex`, `remark-math`, `rehype-katex`.

### Cited sources (deterministic collection) ✅
- System prompt tells the model to cite inline as `[!N](url)` after each factual claim, with no footnotes and no separate "Sources" section.
- `Markdown.tsx` renders `[!N](url)` as clickable citation bubbles (`<a class="citation-bubble">`) that open the URL in a new tab via `openExternal`. Footnote anchor links (`href="#"`) from old `[^N]` footnotes render as plain text so they never break navigation.
- `MessageView.tsx` collects citations deterministically: `extractCitations()` parses `[!N](url)` from message content; `sourceList()` pulls tool-event sources from search/fetch results. Both feed into `SourcesBubble`, which shows a globe-icon toggle with cited sources as chips and a "more sources" dropdown for fetched-but-uncited results.
- Replaced the old `Sources` numbered list component.

### Message editing & regeneration with version history ✅
Every edit or regenerate appends a new version to a message instead of overwriting it, and the user can switch between versions.
- `messages` gained an `active_version_id` column; new `message_versions` table stores each version (`version`, `content`, `reasoning`, `tool_events`, `attachments`, `status`, `source`, `reply_to_version_id`, `created_at`).
- All sensitive version fields are encrypted at rest alongside the rest of the transcript.
- Existing databases are migrated on startup: each pre-versioning message gets a single version 1, and assistant replies are linked to the user version they answered.
- `db.py`: `add_message` seeds version 1; `create_message_version` appends a new version (edit/regenerate/draft) and optionally activates it; `activate_message_version` switches the active content; `list_message_versions` / `get_message_version` expose the chain; `set_message_content` / `update_message` keep the active version in sync.
- `routes/chats.py`: editing/PATCH creates a new version; regenerate appends a new version to the existing assistant message (no duplicate sibling) and removes stale trailing messages; new endpoints `GET /api/chats/{chat_id}/messages/{message_id}/versions`, `POST .../versions` (create an edited version), and `POST .../versions/{version_id}/activate` (switch version, plus the linked user/assistant side of an edited turn).
- `agent.py`: the `meta` and `done` SSE events now carry `version_id`, `version`, `version_source`, `reply_to_version_id`, and `versions`.
- Web: `VersionSwitcher` component (vN chips / dropdown with prev/next arrows and a version drawer showing source, relative time, and a preview), rendered on both user and assistant messages; switching versions re-renders the message without contacting the model; the active version is what's sent as context in later turns; composer is disabled while streaming.
- Files: `src/nexus/db.py`, `src/nexus/routes/chats.py`, `src/nexus/agent.py`, `web/src/types.ts`, `web/src/components/VersionSwitcher.tsx`, `web/src/components/MessageView.tsx`, `web/src/components/ChatView.tsx`, `web/src/App.tsx`, `web/src/styles.css`, `tests/test_message_versions.py`, `tests/test_version_api.py`.

### Tree branching: hybrid edit/regenerate/switch ✅ (supersedes the linear model above)

Each version is now a tree node and the visible transcript is exactly one root→leaf path:

- Schema: `message_versions.parent_version_id`, `depth`, `last_active_child_id`; `chats.active_leaf_version_id`. Existing databases are backfilled once on startup from the linear spine (active versions), with assistant parents from the recorded `reply_to_version_id`; a fixture test on a legacy-shaped DB asserts the reconstructed active path is unchanged.
- `db.py`: `path_nodes` / `list_path_page` / `get_path_messages` read the active branch (inactive branches are never decrypted or sent); `create_edit_resend` creates a sibling user node + fresh assistant sibling and rewinds the leaf; `create_regenerate_node` is leaf-only; `switch_branch` descends via `last_active_child_id` (newest-child fallback) so subtrees remember their tip; runs target a node id (`Run.node_id`, `update_message(version_id=…)`, `save_message_progress(version_id=…)`).
- `routes/chats.py`: `POST /chats/{id}/nodes/{node_id}/edit-resend` (user nodes on the active path only; unchanged text rejected; streams the reply starting with an `edit_message` event), leaf-only `POST …/regenerate`, `POST …/switch-branch` returning the new path page, and composer-model resolution that never persists to the chat on regenerate/edit. The old PATCH/create-version/delete-after endpoints are removed; the activate endpoint remains as a shim over branch switching. Chat paging cursors are `"<depth>:<node_id>"` over the path.
- `agent.py`: `build_context` walks the active path only, so superseded branches can't leak into the prompt.
- Web: inline editor on any user message (attachments add/remove, Cancel/Esc restores with no request); `BranchSwitcher` (`< n/m >` only when siblings exist, preview menu with source/model/time) replaces `VersionSwitcher`; regenerate appears only on the leaf reply; branch actions are disabled while streaming. Every generation uses the composer-selected model — the chat's stored model only re-seeds the composer on chat open (sends persist it back), while per-reply model labels come from each node's own provenance.
- Deliberate omissions: assistant-message editing, save-without-resending edits, per-message/branch deletion, fork-to-new-chat, and rollback of tool side effects (tasks/files/sandbox/email already executed stay executed).
- Tests: `tests/test_tree_branching.py` (rewind/branch shape, subtree-tip memory, true-sibling validation, context exclusion, leaf-only regenerate with composer model + chat model unchanged, edit rejections, legacy backfill) plus updated `test_version_api.py` / `test_chats_routes.py`.

### 429 / retry & rate-limit handling ✅
- `src/nexus/retry.py` with pure, testable helpers: `parse_retry_after_ms`, `is_retryable`, `next_delay`, and the `RetryPolicy` dataclass.
- `StreamClient.stream` retries `429`, `500`, `502`, `503`, `504` (and `408`, `409`, `425`, `529`) with jittered exponential backoff and honors provider `Retry-After` / `retry-after-ms` / HTTP-date headers, clamped to `retry_after_max` (15 min).
- Terminal classification for `402`, quota/billing exhaustion markers, auth errors, and invalid requests; `x-should-retry` header is authoritative.
- `on_retry` callback emits an SSE `retry` event so the UI can show attempt and delay while waiting; Stop interrupts a retry wait.
- No request is retried after any output has been streamed to the client.
- Settings: `retry_max_attempts`, `retry_base_delay`, `retry_max_delay`, `retry_after_max`, `retry_jitter`, `retry_timeout_attempts`.
- Tests: `tests/test_retry.py`.

### Mid-conversation model switching ✅
Change provider/model at any point in an existing chat (e.g. when an OpenRouter daily quota runs out) without starting over, and record which model wrote each reply.
- `messages` and `message_versions` gained `model`, `provider`, `model_label`, `finish_reason`, and `truncated` columns; existing rows are migrated by copying the chat's pair.
- `agent.run_turn` persists the resolved model/provider on the assistant message and includes them in `done`; `finish_reason` and `truncated` are captured.
- `routes/chats.py`: `send_message` stores provenance on the assistant message; `regenerate` accepts optional `model`/`provider` override so "retry with another model" becomes a new version; new `POST /chats/{id}/messages/{message_id}/continue` endpoint continues a truncated reply; `GET /chats/{id}` returns `model_available` warning when the stored model is no longer enabled.
- `retry.py`/`providers.py`: `error_code(status, body)` classifies terminal failures (`quota`, `auth`, `rate_limit`, `server`, `request`); `ProviderError` carries `code` and `provider`; SSE `error` event includes them.
- Frontend: picker keys models by `provider:model_id` (`{key, model_id, provider, label, name}`) so NIM/OpenRouter copies are separate entries; dropdown shows provider labels; `selectedModel` state uses the composite key; chat-load uses `chat.model`+`chat.provider`; stale-model notice shown when `model_available` is false; `MessageView` shows a model caption and a truncated badge with Continue button.
- Files: `src/nexus/db.py`, `src/nexus/routes/chats.py`, `src/nexus/agent.py`, `src/nexus/providers.py`, `src/nexus/retry.py`, `src/nexus/config.py`, `web/src/App.tsx`, `web/src/components/Composer.tsx`, `web/src/components/MessageView.tsx`, `web/src/components/ChatView.tsx`, `web/src/types.ts`, `web/src/styles.css`.

### Output-token-limit continuation ✅
Stop silently truncating long answers when a provider hits its output cap; make truncation visible and recoverable.
- `agent.py` captures `finish_reason` from `extract_delta`; on `length`, truncated tool calls are dropped (opencode behavior), the partial assistant text is kept, a continuation user message is injected ("Your last response hit the output token limit… do not apologise, recap, or repeat yourself; break the remaining work into smaller pieces."), and the loop continues up to `output_limit_continuations` (default 2) using a separate counter that does not consume `max_tool_steps`.
- SSE `output_limit` event (`{attempt, max, provider}`) emitted per continuation; `done` carries `truncated`, `continuations`, `finish_reason`, `model`, `model_label`, `provider`.
- `finish_reason` and `truncated` persisted on `messages` and `message_versions`; survive reloads.
- Frontend: `MessageView` shows a "Truncated" badge + Continue button on truncated messages; Continue starts a normal run via `POST /chats/{id}/messages/{id}/continue`.
- `config.py`: new `output_limit_continuations: int = 2` setting.
- `prompt.py`: system-prompt rule to keep answers within the output budget and write long artefacts with `write_file` instead of printing them into chat.

### Native PDF/image reading in `read_file` ✅
- `src/nexus/media.py` renders images and PDF pages (pypdfium2 + Pillow) as base64 JPEG image parts for vision-capable models.
- PDFs also return their extracted text layer (pypdf) — one call gives both full text and visual layout.
- Per-image size budget, max dimension downscaling, `vision_max_pages`, `vision_max_file_mb`, `vision_max_total_mb`, `vision_max_images_per_turn` settings.
- Text-only models fall back to extracted text; `read_file` never converts via Python/OCR/pdftotext just to read.
- `media.py` is a pure on-demand converter — nothing rendered is written to disk.

### Edit file tool (`edit_file`) ✅
- `src/nexus/tools/edit.py` ports the anomalyco/opencode `edit` tool: exact `old_string` → `new_string` replacement inside files in the chat's outputs and workspace folders.
- `old_string` must match exactly once (whitespace and indentation included) unless `replace_all` is true; multiple matches fail unless `replace_all` is set.
- Existing LF/CRLF line endings are preserved; strings differing only in `\r` change line endings themselves.
- A missed match returns a hint pointing at the closest lines in the file so the next attempt can succeed.
- Uploads are read-only; path traversal and binary files are rejected.
- Registered via `tools/base.py` `load_builtin_tools`; documented in `docs/tools.md` and `docs/usage.md`.
- Tests: `tests/test_edit_file_tool.py` (13 tests).

### Custom models, notes management ✅
- Custom models (not in the curated registry) route through OpenRouter with the user's model ID.
- `custom_models` table; `/api/models/custom` CRUD endpoints.
- User notes: `note_list` / `note_get` / `note_set` / `note_delete` tools + `/api/notes` CRUD endpoints. Notes are user-level (not per-chat), key/value with validation (lowercase keys, max 60-char key, max 1000-char value).
- Notes appear in the system prompt and are referenced only when genuinely relevant.

### Model catalog ✅
- Model-agnostic provider backend: any model on NVIDIA NIM or OpenRouter can be used; the hardcoded Nemotron registry is replaced by a database-backed `model_catalog` table (`provider`, `model_id`, `name`, `enabled`, `is_default`, `source`).
- Nemotron 3.5 Super VL seeded as enabled + default on NIM and enabled on OpenRouter (works out of the box with either key).
- `GET /api/models/catalog`, `POST /api/models/catalog/sync` (fetches both NVIDIA NIM and OpenRouter `/models`; syncs every provider with a configured key, or one when `provider` is given), `PATCH .../toggle`, `PATCH .../default`, `DELETE .../catalog/{id}` endpoints.
- `GET /api/settings` returns the full catalog plus `default_model`; `POST /api/settings/test` uses the provider's default enabled model.
- `resolve_provider(db, provider, model_id)` resolves an explicit provider + API model id to a `ProviderSpec` and key.
- Chats persist both `model` and `provider`; composer dropdown shows only enabled models.
- Frontend selector (flat list, no provider grouping): default model at top, enabled models alphabetical beneath, "Show all"/"Hide all models" button toggles disabled models alphabetical. Search auto-includes disabled matches. Pretty display names shown, raw API model IDs never renamed, provider label "NVIDIA" (not "NIM"), filled star for default (enabled models only), Material 3 toggle switches. Only Nemotron 3.5 Super VL enabled by default on NIM and OpenRouter; all discovered models added disabled.
- Model catalog panel includes manual "Add model" form for models not returned by a provider's `/models` endpoint.
- Provider settings panel reduced to just the two API key fields (NIM + OpenRouter); provider cards, description, default model ID override, custom model section, and test connection removed — all covered by the model catalog.
- Composer model dropdown: removed stale "Custom model ID" entry.
- Material 3 styling throughout: switches use colorOutline/colorPrimaryContainer track and colorOnSurface/colorPrimary handle per m3 specs (less round thumb, 18px); filled text inputs use surface-container-low with outline-variant border and primary focus state; consistent 40px height density.
- Removed redundant provider-chip from topbar (showed "Nemotron · OpenRouter", duplicated catalog provider badge).
- Removed hardcoded "Nemotron · provider" label from Sidebar footer (showed misinformation — always said Nemotron regardless of selected model).
- Removed unused `providerName` prop from Composer.
- Settings layout locks height with `align-items: stretch` so switching categories no longer jumps the dialog; settings sidebar gap increased to 10px between category buttons; sidebar-top icons use consistent 44px height with `space-between` justification; sidebar-footer padding balanced (16px top/bottom) with 8px margin-top.
- Catalog cards use 20px border-radius (matching settings-section), not fully round (shape-full). Input boxes, dropdowns, buttons, and toggles stay round.

### Provider/model consistency ✅
+- Provider and model are now resolved together (`resolve_selection` in `src/nexus/providers.py`), so a model id can never be sent to a provider that does not serve it (e.g. the seeded `nvidia/nemotron-3.5-super-vl-120b-a12b` id to OpenRouter, which returned `HTTP 400: … is not a valid model ID`).
+- An `auto`/missing provider is inferred from the model's catalog entry; a model owned by another provider is replaced with the requested provider's catalog default; with no hints, the catalog default pair is used.
+- `POST /api/chats` stores the catalog default pair instead of a hardcoded NIM fallback + `auto`; `POST /messages`, `/regenerate`, and `/continue` normalise the pair before resolving credentials.
+- Tests: `tests/test_providers.py` (`resolve_selection`, mismatched pair) and `tests/test_chats_routes.py` (chat creation stores/repairs a consistent pair).

### OpenRouter provider routing ✅
- OpenRouter requests can carry a `provider` object that controls which upstream providers serve the model. Settings now expose an allowlist (`only`), blocklist (`ignore`), preferred order (`order`), and an `allow_fallbacks` switch.
- Stored in the encrypted `settings` table as `openrouter_provider_order`, `openrouter_provider_only`, `openrouter_provider_ignore`, and `openrouter_allow_fallbacks`; the allowlist and blocklist are mutually exclusive.
- `openrouter_routing(db)` in `src/nexus/providers.py` builds the request object; `resolve_provider` attaches it to `ProviderSpec.routing`; `StreamClient.stream` adds it to the payload for OpenRouter only.
- `GET /api/settings/openrouter/providers` proxies OpenRouter's `/providers` endpoint so the settings UI can load provider names/slugs and offer per-provider Allow/Block/Default controls.
- Tests: `tests/test_providers.py` covers routing assembly and request payload; `tests/test_openrouter_settings.py` covers API round-trip, validation, and mutual exclusion.

### Settings redesign ✅
- Collapsible category cards (Provider, Personalisation, Stats) instead of swapping whole panels.
- Mobile bottom sheet (≤900px) instead of centered modal; desktop/tablet two-column sidebar preserved (≥901px).
- Mobile-only "App Settings" card with Change Server / sign out.
- Smooth expand/collapse animation with measured `max-height` transition.
- Props contract unchanged (`SettingsPatch`, `onSave`/`onTest`/`onNotify`/`onSignOut`/`onClose`); `App.tsx` not modified.

### Responsive header & sidebar chrome ✅
- One shared `SidebarToggleIcon` whose small left pane is filled when the sidebar is open and outlined when it is closed (`web/src/components/NexusIcons.tsx`). The Nexus "N" mark moved into the same module so the sidebar and collapsed topbar use one definition.
- Desktop, sidebar open: the topbar starts with the filled toggle; the sidebar header holds search and refresh. No duplicate search or new-chat buttons in the topbar.
- Desktop, sidebar closed: the topbar shows the Nexus logo followed by a pill containing the unfilled toggle and new chat.
- Mobile, sidebar closed: the topbar pill contains only the unfilled toggle; tasks, files, and new chat stay in the topbar actions.
- Mobile, sidebar open: the drawer's header shows the filled toggle next to search and refresh; the covered topbar does not render a second toggle.
- The Nexus logo in the sidebar and the collapsed topbar is a button that returns to the new-chat/home screen.
- Removed the topbar message-count subtitle and the composer hint line ("Enter to send · Shift+Enter…").
- Sidebar collapse now animates layout width and transform together. A fixed-width `.sidebar-inner` panel prevents the contents from being squeezed while the layout slot shrinks.
- The tasks/files sheet stays mounted for its 320ms close animation instead of unmounting instantly; the backdrop fades out and both stop receiving pointer events while closing.

### Mobile gestures ✅
- `web/src/useGesture.ts` — drag-follow touch gesture hook with passive listeners that never block scrolling or taps.
- Swipe right from anywhere opens the chats sidebar; swipe left closes it. The sidebar tracks the finger 1:1 while dragging, then snaps open/closed on lift with a 250ms ease transition seeded by release position and velocity (directional flick threshold).
- `prefers-reduced-motion` disables the sidebar slide animation while keeping the gesture functional.
- Sidebar positioning switched from `margin-left` to `transform: translateX()`.
- Built and installed on Android (user 0 only) via `adb install -r --user 0`.

### Clipboard ✅
- Copy code blocks and messages with a legacy fallback for plain-HTTP LAN origins.
- Copy success logged at `console.log` level.

## Codebase hygiene ✅

### Frontend cleanup
- Removed the duplicate `CustomModel` interface in `web/src/types.ts`; a single declaration remains.
- Removed the dead `run_python` mapping from `KIND_ORDER` and the unreachable "Ran Python" title branch in `ToolTimeline.tsx` (the backend registers `sandbox`, not `run_python`).

### Interaction animations (TODO #5)
- Source bubbles (`SourcesBubble` in `MessageView.tsx`) fade/slide in on open, fade/slide out on dismiss; stays mounted during exit via `rendered`/`closing` state.
- Switching chats cross-fades: `.chat-thread` gets `fadeUp` on remount (keyed by `chatId`).
- Toasts (`App.tsx`) fade/scale out on dismiss instead of unmounting instantly; stays mounted during exit via `rendered`/`closing` state.
- Version switcher dropdown (`VersionSwitcher.tsx`) fades out on close instead of unmounting instantly; stays mounted during exit via `rendered`/`closing` state.
- Segmented tabs (TasksPanel Tasks/Files, Outputs/Uploads): a sliding active-indicator pill (`segmented-indicator`) moves precisely between tabs via ref-measured `translateX`, content panels cross-fade (`panelFade`), tab buttons no longer scale on press (removed the shake).
- Version switcher flicker fix: `handleActivateVersion` in `App.tsx` now only swaps the single message whose version changed (keeping other message references stable) and skips the update entirely if `active_version_id` is unchanged — so the slide animation isn't fought by a full-thread re-render.
- Button shake fix: `.icon-btn` transform transition changed from spring to `ease-emphasized`, active press scale reduced from 0.92 to 0.96 (also `.message-actions button`), so refresh/attach/settings buttons press cleanly without oscillating.
- Settings category buttons (`settings-cat`): scale on hover/press, active category scales up, all transitions use CSS duration/easing tokens.
- Chat timeline version switching: sideways page-flip slide (`timelineSlideNext`/`timelineSlidePrev`) driven by `data-flip` on `.chat-thread`, direction tracked via `versionFlip` state in `ChatView.tsx`.
- Model enable/disable slider (`catalog-toggle`): uses CSS duration/easing tokens instead of hardcoded 0.2s, thumb scales on state change.
- Model catalog star (`catalog-star`): fill animation (`starFill`) when set as default, scale on press.
- Buttons (`btn-primary`, `btn-tonal`, `btn-ghost`, `.message-actions button`, `.segmented button`): active press scale (0.92–0.96) so every button reacts when clicked.
- Copy button flashes (`copyFlash` keyframe) briefly when copy reports success.
- All animations reuse existing tokens (`--dur-short`, `--dur-med`, `--ease-emphasized`, `--ease-emphasized-decel`, `--ease-spring`) and respect `prefers-reduced-motion` via the existing global override.
- Files: `web/src/styles.css`, `web/src/App.tsx`, `web/src/components/ChatView.tsx`, `web/src/components/MessageView.tsx`, `web/src/components/SettingsDialog.tsx`, `web/src/components/TasksPanel.tsx`, `web/src/components/VersionSwitcher.tsx`.

### Backend robustness
- `tools/sandbox.py`: resolved the sandbox account's real `pw_uid`/`pw_gid` via `pwd.getpwnam(CONFIG.sandbox_account)` and used them for `--userns=keep-id` and `--user`, with a `1000:1000` development fallback instead of hardcoding.
- `tools/sandbox.py`: sandbox timeouts now kill the process, wait up to 10s for `communicate()`, then `terminate()` if still alive before the final wait, so a stuck container can no longer hang the tool.
- `agent.py`: the `run_turn` `finally` block now logs persistence failures with `logger.exception` instead of silently swallowing them.
- `db.py` / `routes/chats.py`: `delete_chat` explicitly deletes `messages`, `tasks`, and `uploads` rows rather than relying on cascade, and workspace/outputs/uploads removal logs an `OSError` warning instead of using `ignore_errors=True`.

## Testing & tooling ✅

### Backend tests (`tests/`)
Added pytest/pytest-asyncio test coverage for previously untested backend surface:
- `tests/test_db_core.py` — chat/message/task/upload/note CRUD, message versions (create/activate/list), settings, custom models, model catalog seeding/toggle/default, encryption at rest.
- `tests/test_search_tool.py` — `web_search` with mocked SearXNG HTTP (ranked results, num_results clamping, empty query, HTTP error, invalid JSON, time_range pass-through).
- `tests/test_sandbox_tool.py` — sandbox precondition logic (empty command, size limit, disabled sandbox, private-IP block, network-recon block, no podman, missing image) without running Podman.
- `tests/test_providers.py` — `resolve_provider` selection logic (unknown provider, missing API key, NIM/OpenRouter resolution, shorthand model fallthrough to catalog default).
- `tests/test_chats_routes.py` — chat CRUD, tasks, message versions, message patch via ASGI transport against the FastAPI app.
- Existing coverage: `test_encryption.py`, `test_files_tools.py`, `test_message_versions.py`, `test_notes_api.py`, `test_prompt.py`, `test_retry.py`, `test_version_api.py`, `test_webfetch.py`, `test_edit_file_tool.py`, `test_email_tool.py`, `test_email_settings.py`, `test_harness_hardening.py`.

Suite: `uv run pytest` — 141 passing.

### Linting / type-check (TODO #6, #7)
- Frontend: `eslint` + `prettier` + `typescript-eslint` in `web/package.json`; `web/eslint.config.js`; `web/.prettierrc`; `npm run lint`, `npm run format`; `tsc --noEmit` standalone as part of `build`.
- Python: `ruff` + `mypy` in `pyproject.toml` dev dependencies; `[tool.ruff]` lint + format config; `[tool.mypy]` strict config; `uv run ruff check src/ tests/`, `uv run ruff format src/ tests/`, `uv run mypy src/`.

## Code host contributions ✅
The agent's sandbox already has the configured GitLab/GitHub token injected into its environment, so `gh` and `glab` CLIs authenticate automatically. Code host contributions work out of the box for public repositories without an interactive auth step.


## Mobile app (Capacitor Android) ✅

### Mixed content / networking
- `server.androidScheme: 'http'` so the local bundle loads at `http://localhost/` instead of `https://localhost/` — LAN server fetches over plain HTTP are no longer blocked as mixed content.
- `server.cleartext: true` retained for Android cleartext traffic policy.
- `android.allowMixedContent: true` as defense in depth.
- Stale `https://localhost` comment updated in `web/src/server.ts`.

### Boot flow
- Removed stale-closure early-return in `bootApp()` (`if (IS_NATIVE && !connected) return;`) that permanently blocked boot after reinstall.
- Mount `useEffect` now guards boot with `isConfigured()` so the Connect screen shows until a server URL is saved.
- Added a 15s default timeout to `api()` fetch calls in `web/src/api.ts` so boot fails over to an error screen instead of hanging indefinitely.

### Android system bars / orientation
- `android:screenOrientation="portrait"` in `AndroidManifest.xml` — locked to portrait on phone.
- `styles.xml` defines `AppTheme` / `AppTheme.NoActionBarLaunch` with `statusBarColor` / `navigationBarColor` set to `#141218` (Material 3 surface).
- `MainActivity` uses edge-to-edge mode + `WindowInsetsCompat` padding so content stays clear of status/nav bars.

### Launch splash
- Enabled the Android 12 splash screen API (`AppTheme.NoActionBarLaunch` now inherits `Theme.SplashScreen`) with `postSplashScreenTheme` pointing back at `AppTheme`, so the launch splash no longer falls back to the system's oversized adaptive foreground.
- Added `splash_icon` drawables (all densities) built from the full app icon — rounded background panel plus the N mark — with transparent padding, so the icon renders at a comfortable size on `#2E1F52`.
- Regenerated the legacy `drawable-*/splash.png` images (portrait and landscape) from `assets/splash.svg`: branded gradient background with the full icon centered at 128dp instead of filling the screen.
- `capacitor.config.ts` splash `backgroundColor` updated to `#2E1F52` to match.

### Mobile UI fixes
- Markdown tables: `white-space: nowrap` on `th`/`td` so wide tables scroll horizontally instead of stretching rows vertically.
- `.custom-model-id`: `min-width: 0` + `word-break: break-all` so long model IDs wrap cleanly.
- `.dialog-actions` buttons: `white-space: nowrap` so "Change server" / "Save changes" stay on one line.
- Mobile composer: Return inserts a newline instead of sending. `Composer` takes an `enterSends` prop; `App` sets it false for the native app and touch-only pointers (`(pointer: coarse)` without `(any-pointer: fine)`), and the textarea uses `enterKeyHint="enter"`. Desktop keeps Enter-to-send / Shift+Enter-newline.

### Mobile settings parity (TODO #10)
- Added the Integrations card (email + GitHub/GitLab PATs) to the mobile bottom-sheet settings, matching the desktop two-column layout. Mobile users can now configure the email credential, mailbox, signature, and GitHub/GitLab tokens from the bottom sheet.

### Sidebar swipe animation fix (TODO #11)
- `CLOSED_OFFSET` computed dynamically from `--sidebar-width` so the JS closed offset matches the CSS closed transform on both desktop (-298px) and mobile (-304px), eliminating the 6px sliver on mobile.
- Added `onCancel` to `useDrag` + `touchcancel` listener in `useGesture.ts` so system-gesture touch cancels clear leftover inline drag styles instead of stranding the sidebar mid-drag.

### Gesture zone for horizontally-scrollable content (TODO #12)
- `useGesture.ts` gained `scrollsHorizontally()` which walks up from the touch target looking for elements whose content overflows horizontally with `overflow-x: auto | scroll`. Honors `data-gesture-ignore="true"` as an explicit opt-out.
- Added `data-gesture-ignore="true"` to code blocks (`Markdown.tsx`) and the reasoning body (`ToolTimeline.tsx`).

### System back-action handler stack (TODO #13)
- Capacitor `backButton` event handled by a back-handler stack: file preview → settings dialog → tasks/files panel → version switcher → sidebar → app-level (landing/new chat).
- Version switchers register close callbacks via `VersionSwitcher.requestClose` → `MessageView` → `ChatView` → `App.tsx`.

### Forced text wrap for long words (TODO #14)
- `overflow-wrap: break-word` + `word-break: break-word` added to `.markdown`, `.user-text`, `.work-text`, `.reasoning-body`, and `.code-block pre` so long single tokens (URLs, base64 blobs) are force-wrapped at screen width.

### Settings dialog close animation (TODO #15)
- Settings dialog now has a slide-down/fade-out close animation (`dialogOut` keyframe) matching the existing open animation. Stays mounted during close via `rendered`/`closing` state, matching the `TasksPanel.tsx` pattern.
- Tasks panel, file panel, and version switcher menu already had open/close animations.

### Integrations — Email ✅
- `src/nexus/integrations/openemail.py` — async client for OpenEmail's v1 REST API
  (`whoami`, mailbox, thread list/get, message content, thread reply).
- `tools/email.py` — `email_list`, `email_read`, `email_reply` (read + reply only; no outbound
  origination). Replies send immediately; the recipient is derived server-side from the thread.
- Encrypted settings: `email_provider`, `email_api_key`, `email_mailbox_id`, `email_address`,
  `email_signature`. A mailbox app password (`oemp_…`) is enough; the mailbox id is discovered by
  **Test connection**.
- `routes/settings.py` — email fields and `POST /api/settings/email/test` (whoami + mailbox fetch).
- Frontend: Integrations category with Email card and Test connection button.
- System prompt: email section (untrusted-data guidance) when configured.
- `integration_events` audit table + `db.add_integration_event` / `list_integration_events`.
- Tests: `tests/test_email_tool.py`, `tests/test_email_settings.py`.
- Docs: `docs/tools.md`, `docs/configuration.md`, `docs/security.md`.
- **Migration (2026-12):** replaced the retired Zurchin client with OpenEmail and removed the
  draft/approval workflow (`email_reply_mode`, approval UI, `GET /api/settings/email/inboxes`).

### Chat auto-scrolling ✅
- `web/src/useStickToBottom.ts` pins the thread to new output only while the reader is within 48px of the bottom. It reads the position synchronously on scroll (and on upward wheel/touch gestures) so a streamed delta cannot snap the view back after the user scrolls up, and a `ResizeObserver` follows late-loading images, maths, and viewport/composer resizes.
- `ChatView.tsx` wraps the thread in `.chat-area` and renders a floating **Jump to latest** pill whenever the view is detached; the button uses a short smooth scroll, while streaming follow is instant. Switching chats always opens at the newest message, and sending always reveals the new turn.
- `styles.css`: removed `scroll-behavior: smooth` from `.chat-scroll` (the source of the tug-of-war), added `overscroll-behavior: contain`, and replaced the sticky arrow with an absolutely positioned, animated pill.

### Clipboard upload filename collisions ✅
- `tools/files.py` gained `unique_filename()` (with a random-suffix fallback); `routes/files.py` uses it for temp uploads.
- `routes/chats.py:_prepare_attachments` now makes the name unique against the destination chat directory, records the final name through the new `Database.attach_upload()`, deduplicates attachment IDs, and skips missing temp files instead of attaching a broken URL.
- This fixes a later `image.png` upload silently overwriting an earlier screenshot with the same name when it was moved from `tempuploads` into the chat.
- Tests: `tests/test_upload_attachments.py`.

### System prompt guides KaTeX maths (TODO 9) ✅
- `src/nexus/prompt.py`: new "Maths (KaTeX)" section tells the model to write inline equations with `$...$`, display equations with `$$...$$`, and never wrap maths in backtick code blocks/codesegments (they are copied verbatim and KaTeX won't render).
- Pricing/literal dollars: use `\$` **outside** math spans (renders as plain `$`). Explicit warning not to put `\$` inside a `$...$` span, since it breaks closing-delimiter detection — pricing goes outside math instead. Matches the frontend's `normalizeMathDelimiters`, which already escapes whitespace-ending `$` spans as `\$` and passes `\$` through to KaTeX as a literal `$`.
- Tests: `tests/test_prompt.py` asserts the section is present.
- Docs: `docs/usage.md` maths section documents `$…$` for equations and `\$` for pricing.

## Process / licensing

### License updated to Apache 2.0 ✅
- To give wider opportunity for adoption.
