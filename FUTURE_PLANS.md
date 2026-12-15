# Future Work Pile

Deliberately deferred work. This is the canonical backlog for big features; mobile
implementation detail for items 2 and 3 stays in `MOBILE_APP_PLANS.md`.

Current focus: native PDF/image reading in `read_file` (implemented). Items 2
(mobile gestures) and 3 (mobile settings redesign) are now implemented; item 5
(429/retry hardening) is implemented; item 6 (message editing) is now
implemented below; items 7 (mid-conversation model switching) and 8
(output-token-limit continuation) and item 9 (hybrid tree branching) are now
implemented below; item 4 (provider backend remake) remains.

## Readiness snapshot

| # | Item | Size | Risk | Best first slice |
| --- | --- | --- | --- | --- |
| 1 | Clarifying questions / `ask_questions` | Large (3–5 days) | Medium–high: run lifecycle, persistence, UI state | Backend question state machine + tool, then UI card |
| 2 | Mobile gestures — Done | — | — | Left-edge open/close sidebar only |
| 3 | Mobile settings redesign — Done | — | — | Responsive full-screen shell + top category chips |
| 4 | Provider backend remake | Done | High: provider quirks, metadata, picker | Model catalog DB table + catalog endpoints done; SettingsDialog OpenCode-style picker + Composer filter done |
| 5 | 429/retry handling | Done | — | `src/nexus/retry.py` policy + tests, retry status event in the UI |
| 6 | Message editing with version history | Done | — | Version column/table + a "switch version" control on one assistant message |
| 7 | Mid-conversation model switching | Done | — | `(provider, model_id)` selection identity + per-message model columns |
| 8 | Output-token-limit continuation | Done | — | Capture `finish_reason` + opencode-style continuation message and cap |
| 9 | Version history: hybrid tree branching | Done | — | Implemented: server-side tree + restrained surface (edit-resend anywhere, leaf-only regenerate, `< n/m >` switching with subtree memory) |

---

## 1. Clarifying questions / `ask_questions`

**Goal:** let the model pause and ask the user a structured question in an interactive
GUI instead of guessing or asking in prose.

**Shape:**
- New tool, e.g. `ask_questions`, with a schema like:
  `[{ "id": "scope", "question": "...", "options": [{ "id": "a", "label": "..." }],
  "allow_multiple": false, "allow_free_text": true }]`.
- The tool persists a pending question set, emits an SSE `question` event, and ends the
  current turn with an `awaiting_user` state rather than continuing the tool loop.
- The UI renders question cards in the chat: radio/checkbox options, optional free-text
  field, and a single Submit button. Composer is disabled while questions are pending.
- Submitting posts the answers (e.g. `POST /api/chats/{chat_id}/answers`), stores them as
  a normal user message plus structured `answers` metadata, and starts a new run with the
  pending question attached to context.
- Cancelling or editing the message should discard the pending question set.
- Add a timeout/fallback: if the user never answers, the next message supersedes it.

**Work items:**
- `db.py`: pending-questions table (or a `questions` JSON column on messages).
- `tools/clarify.py`: register the tool and validate the payload.
- `agent.py`: stop the loop on a question result; surface `awaiting_user` in `done`.
- `routes/chats.py`: answer endpoint and run restart.
- Web: `QuestionCard` component, stream event handling, answer submission, mobile layout.
- Prompt: tell the model to ask only when a wrong guess would be costly, and to batch
  related questions into one call.

---

## 2. Mobile gestures

**Goal:** reduce reliance on small buttons and match common chat-app muscle memory.

**Ideas:**
- Swipe right from the left edge → open the chats sidebar; swipe left → close it.
- Swipe down on the composer or message area → dismiss tasks/files sheets.
- Swipe left/right on a message → reveal copy, edit, regenerate.
- Pull-to-refresh on the chat list and settings.
- Respect reduced-motion settings and Android back-gesture zones.

**Files:** `web/src/App.tsx`, `web/src/components/Sidebar.tsx`, sheets (`TasksPanel`,
file panel), plus a small touch/gesture hook (custom handlers or `use-gesture`).
See also `MOBILE_APP_PLANS.md` §2.

**Implemented ✅**

- `web/src/useGesture.ts` (new) — drag-follow touch gesture hook with passive listeners
  that never block scrolling or taps. Claims the gesture only on clear horizontal
  movement past a threshold, so vertical scrolling is never interrupted.
- `web/src/App.tsx` — swipe right from anywhere opens the chats sidebar; swipe left
  closes it. The sidebar tracks the finger 1:1 while dragging (direct transform writes,
  no transition), then snaps open/closed on lift with a 250ms ease transition seeded by
  release position and velocity (directional flick threshold: quick short flicks count).
  `prefers-reduced-motion` disables the sidebar slide animation while keeping the
  gesture functional.
- `web/src/components/Sidebar.tsx` — forwarded ref so the gesture hook can attach to
  the sidebar element for transform animation.
- `web/src/styles.css` — sidebar positioning switched from `margin-left` to
  `transform: translateX()` so it can track touch directly; `.reduce-motion` disables
  the slide transition.
- Built and installed on Android (user 0 only) via `adb install -r --user 0`.

---

## 3. Mobile settings redesign

**Goal:** stop feeling like "desktop settings squeezed into a phone"; use the screen
shape properly.

**Ideas:**
- Full-screen or bottom-sheet settings on phones instead of a centered modal.
- Top category chips / segmented control, single-column scrolling content below.
- Collapsible cards per category instead of swapping whole panels.
- Group API keys, model choice, custom instructions, and notes into cards.
- Keep the two-column sidebar layout only on tablets/foldables via width breakpoints.
- Larger, thumb-friendly Save / Cancel / Change server actions.

**Files:** `web/src/components/SettingsDialog.tsx`, `web/src/styles.css`
(`.settings-layout`, `.settings-sidebar`, `.settings-content`).
See also `MOBILE_APP_PLANS.md` §1.

**Implemented ✅**

- `web/src/components/SettingsDialog.tsx` — on phones (≤900px) settings open as a
  bottom sheet (~95dvh) instead of a centered modal. Categories are independent
  collapsible cards in one scrolling column (no duplicate chip bar). Cards expand
  and collapse with a measured `max-height` transition for smooth open/close.
  A mobile-only "App Settings" card contains Change Server / sign out. Footer
  shows only Save changes (the header X is cancel). "Changes apply to new
  messages" hint removed. Desktop/tablet two-column sidebar layout preserved
  (≥901px, `app` category filtered out). Props contract (`SettingsPatch`,
  `onSave`/`onTest`/`onNotify`/`onSignOut`/`onClose`) unchanged; App.tsx not
  modified.
- `web/src/styles.css` — `.dialog` bottom sheet on phones (`bottom: 0`,
  `height: 95dvh`, top-corner radius, slide-up animation); footer actions are
  full-width 44px thumb-friendly buttons; `.settings-card` / `.settings-card-body`
  expand/collapse with `grid-template-rows` + measured `max-height` transition.
- Built and installed on Android (user 0 only) via `adb install -r --user 0`.

---

## 4. Provider backend remake

**Goal:** make providers and models portable instead of hand-curated, so any model on
OpenRouter, NVIDIA NIM, SiliconFlow, and similar services is easy to use.

**Ideas:**
- Provider adapters with a common interface: list models, fetch capabilities
  (vision/tools/context length), resolve a key, and stream completions.
- Pull real model lists from each provider's API instead of a hardcoded registry.
- Cache model metadata (especially `input_modalities`, tool support, and context size)
  and show it in the picker.
- Favorites: star models, persist them, and show only favorites in the quick model
  selector; full searchable list in settings.
- Per-provider base URLs, headers, and auth quirks (OpenRouter, NIM, SiliconFlow, custom
  OpenAI-compatible endpoints).
- Use capability metadata to drive features like native vision reading, so text-only
  models automatically fall back to text extraction.
- Graceful degradation when a provider is offline or a key is missing.

**Files:** `src/nexus/providers.py`, `src/nexus/config.py`, `db.py` (`custom_models` /
favorites), `routes/settings.py`, `web/src/components/SettingsDialog.tsx`, model picker
in `App.tsx` / `Composer.tsx`.

---

## 5. Proper retry and rate-limit handling (429) — implemented

Implemented in `src/nexus/retry.py`, `src/nexus/providers.py`, `src/nexus/agent.py`,
and the web retry status line. The notes below are kept as design context.

**Goal:** survive temporary rate limits and provider outages without failing a turn
prematurely, honor the provider's `Retry-After`, and never duplicate text that was
already shown to the user. Inspired by OpenCode's retry policy.

**Current state and gaps:**
- `StreamClient.stream` retries `429`, `500`, `502`, `503`, and `504` three times with
  fixed `1.5 × attempt` sleeps, and transport failures with the same budget.
- It ignores `Retry-After` / `retry-after-ms`, so free-tier limits that ask for 30–120
  seconds still fail after roughly 4.5 seconds of waiting.
- No jitter, no distinction between a temporary throttle and an exhausted quota or
  billing limit, and no attempt/status visibility in the UI.
- It sleeps inside the request generator without watching `RunState.cancel`, so Stop
  cannot interrupt a long rate-limit wait.
- A transport failure after some deltas have already been yielded is retried from the
  start, which can duplicate partial text in the same assistant message.
- Errors delivered inside an SSE stream (rather than as an HTTP status) are currently
  ignored as ordinary chunks.

**What OpenCode does (GitHub source):**
- `packages/ai/src/route/executor.ts`: parses `retry-after-ms` and `retry-after`
  (seconds or an HTTP date) from response headers and clamps the result.
- `packages/ai/src/schema/errors.ts`: classifies `429` as retryable `RateLimit`, treats
  `402`/quota-exhausted messages as terminal `QuotaExceeded`, honors `x-should-retry`,
  and exposes the provider delay as `retryAfterMs`.
- `packages/core/src/model-retry.ts`: jittered exponential backoff from 2s, capped at
  10s per gap for 10 retries; each gap is `max(backoff, retryAfter)`; provider-requested
  delays are capped at 15 minutes. Unreachable hosts get a separate one-hour budget, and
  timeouts are capped at three attempts so a dead provider cannot hold a call forever.
- `packages/core/src/session/runner/retry.ts`: publishes a retry-scheduled event with
  attempt, delay, and error before sleeping, so the client can show what is happening
  and Stop can interrupt the wait.

**Shape:**
- Add `src/nexus/retry.py` with pure, testable helpers:
  - `parse_retry_after_ms(headers)`: `retry-after-ms`, numeric `retry-after`, or HTTP
    date; clamp to `0..retry_after_max`.
  - `is_retryable(status, body, headers)`: `408`, `409`, `425`, `429`, `500`, `502`,
    `503`, `504`, and `529`; honor `x-should-retry`; stop on auth/invalid-request and
    obvious quota or billing exhaustion.
  - `next_delay(attempt, retry_after_ms)`: jittered exponential base 2s, cap 10s per
    gap, raised to `retry_after_ms` when the provider asks for longer.
- Add settings to `config.py`: `retry_max_attempts=10`, `retry_base_delay=2.0`,
  `retry_max_delay=10.0`, `retry_after_max=900.0`, `retry_jitter=0.2`, and a lower
  `retry_timeout_attempts=3`.
- Refactor `StreamClient.stream` to use the policy, and pass `RunState.cancel` (or a
  cancellation callback) so a wait ends immediately when the user presses Stop.
- Only retry transparently before the first chunk of a request has been yielded. Once
  text or tool-call deltas exist, fail with a clear `ProviderError` and leave the
  message/regenerate path intact. (A later enhancement can restart the whole step on a
  new assistant message, as OpenCode does.)
- Emit a new SSE event before sleeping:
  `{"type": "retry", "attempt": 3, "max_attempts": 10, "delay_ms": 8000, "message": "..."}`.
  Pass an `on_retry` callback from `agent.py` to `StreamClient`; `App.tsx` renders a
  compact status line on the assistant message and clears it on the next delta/done.
- Add tests in `tests/test_retry.py` for header parsing, HTTP-date handling, delay caps
  and jitter bounds, quota/terminal classification, no retry after partial output, and
  the retry event. Extract the response status handling enough to inject a fake
  transport, or test the pure policy first and keep `StreamClient` thin.

**Files:** `src/nexus/providers.py`, `src/nexus/config.py`, `src/nexus/agent.py`,
`src/nexus/routes/chats.py` (event plumbing only, if needed), `web/src/App.tsx`,
`web/src/types.ts`, `web/src/components/MessageView.tsx`, `tests/test_retry.py`.

**Acceptance criteria:**
- A `429` with `Retry-After: 30` waits about 30 seconds instead of failing after 4.5s.
- A `429` with no header backs off exponentially with jitter, up to the attempt limit.
- Auth errors, invalid requests, and obvious quota/billing exhaustion fail immediately
  with the provider's message.
- Stop interrupts a retry wait within about a second.
- No request is retried after any output has been streamed to the client.
- The UI shows attempt and delay while waiting, then resumes normally.

---

## 6. Message editing and regeneration with version history

**Implemented ✅**

Every edit or regenerate now appends a new version to a message instead of
overwriting it in place, and the user can switch between versions.

**Shape shipped**
- Messages are versioned: `messages` gained an `active_version_id` column and a
  new `message_versions` table stores each version (`version`, `content`,
  `reasoning`, `tool_events`, `attachments`, `status`, `source`,
  `reply_to_version_id`, `created_at`). All sensitive version fields are
  encrypted at rest alongside the rest of the transcript. Existing databases are
  migrated on startup: each pre-versioning message gets a single version 1 and
  assistant replies are linked to the user version they answered.
- `db.py`: `add_message` seeds version 1; `create_message_version` appends a new
  version (edit/regenerate/draft) and optionally activates it;
  `activate_message_version` switches the active content; `list_message_versions`
  / `get_message_version` expose the chain; `set_message_content`/`update_message`
  keep the active version in sync.
- `routes/chats.py`: editing/PATCH creates a new version; regenerate appends a
  new version to the existing assistant message (no duplicate sibling) and
  removes stale trailing messages; new endpoints
  `GET /api/chats/{chat_id}/messages/{message_id}/versions`,
  `POST .../versions` (create an edited version), and
  `POST .../versions/{version_id}/activate` (switch version, plus the linked
  user/assistant side of an edited turn).
- `agent.py`: the `meta` and `done` SSE events now carry `version_id`,
  `version`, `version_source`, `reply_to_version_id`, and `versions` so the UI
  can render the switcher from the first delta.
- Web: `VersionSwitcher` component (vN chips / dropdown with prev/next arrows and
  a version drawer showing source, relative time, and a preview), rendered on
  both user and assistant messages; switching versions re-renders the message
  without contacting the model; the active version is what's sent as context in
  later turns; composer is disabled while streaming. Diff view and draft
  discard/defer are deferred follow-ups.

**Files:** `src/nexus/db.py`, `src/nexus/routes/chats.py`, `src/nexus/agent.py`,
`web/src/types.ts`, `web/src/components/VersionSwitcher.tsx`,
`web/src/components/MessageView.tsx`, `web/src/components/ChatView.tsx`,
`web/src/App.tsx`, `web/src/styles.css`, `tests/test_message_versions.py`,
`tests/test_version_api.py`.

**Acceptance criteria:** all met — editing/regenerating preserves previous text
as a version; a version switcher on the message jumps between v1/v2/v3 with
instant content updates; switching versions creates no new messages and sends
nothing to the model; the active version is the context for later turns;
deactivating a draft falls back to the last active version.

---

## 7. Switch models mid-conversation — implemented ✅

**Goal:** change provider/model at any point in an existing chat — especially
when one provider's free daily quota runs out — without starting over, and keep
an accurate record of which model wrote each reply.

**What was shipped**

**Backend:**
- `messages` and `message_versions` gained `model`, `provider`, `model_label`,
  `finish_reason`, and `truncated` columns. Existing rows are migrated on
  startup by copying the chat's `(provider, model_id)` pair for assistant
  messages.
- `agent.run_turn` persists the resolved model/provider on the assistant
  message and includes them in `done`; `finish_reason` and `truncated` are
  captured from `extract_delta`.
- `routes/chats.py`: `send_message` stores provenance on the assistant message;
  `regenerate` accepts optional `model`/`provider` override so "retry this
  reply with another model" becomes a new version of that message rather than a
  chat-wide switch; new `POST /chats/{id}/messages/{message_id}/continue`
  endpoint continues a truncated reply; `GET /chats/{id}` returns
  `model_available` warning when the stored model is no longer enabled.
- `retry.py`/`providers.py`: `error_code(status, body)` classifies terminal
  failures (`quota`, `auth`, `rate_limit`, `server`, `request`); `ProviderError`
  carries `code` and `provider`; SSE `error` event includes them.
- `config.py`: new `output_limit_continuations: int = 2` setting.

**Frontend:**
- `availableModels` entries are `{key, model_id, provider, label, name}` where
  `key = `${provider}:${model_id}``; React keys and `selectedModel` state use
  `key`, so NIM and OpenRouter copies of the same model are separate picker
  entries.
- Dropdown shows provider labels ("Nemotron 3.5 VL · NVIDIA", "· OpenRouter").
- `selectedModel` state uses the composite key; chat-load uses
  `chat.model`+`chat.provider`.
- When a loaded chat's model is no longer enabled, a one-line composer notice
  is shown and the default model is used.
- `MessageView` shows a model caption on assistant messages and a truncated
  badge with Continue button on truncated messages.

**Acceptance criteria:** NIM and OpenRouter copies of the same model id are
separate picker entries and the request really goes to the chosen provider;
every assistant message records and displays its model; switching mid-chat
keeps the same context and history; a quota failure offers a one-click
switch-and-retry; provenance survives reloads; a stale model selection is
explained instead of silently swapped.

---

## 8. Getting past the output-token limit — implemented ✅

**Goal:** stop losing the tail of long answers when a provider stops at its
output cap, and make truncation visible and recoverable instead of silent.

**What was shipped**

**Backend:**
- `agent.run_turn` captures `finish_reason` from `extract_delta`; on
  `finish_reason: "length"`, tool calls parsed from that step are dropped (they
  may be half-serialised JSON); the partial assistant text is appended to
  `messages`; a continuation user message with opencode's verbatim wording
  ("Your last response hit the output token limit (stop reason: length). Do not
  apologise, recap, or repeat yourself. Break the remaining work into smaller
  pieces.") is injected; the loop continues.
- A separate `continuations` counter caps at `output_limit_continuations`
  (default 2) so continuations do not consume the `max_tool_steps` budget.
- After the cap, the partial text is kept and the message is marked
  `truncated = true`.
- SSE `output_limit` event `{attempt, max, provider}` emitted per continuation;
  `done` carries `truncated`, `continuations`, `finish_reason`, `model`,
  `model_label`, `provider`.
- `finish_reason` and `truncated` persisted on `messages` and
  `message_versions`; survive reloads.
- `prompt.py`: system-prompt rule to keep answers within the output budget,
  split long deliverables into sections, and write long artefacts with
  `write_file` then summarise them instead of printing them into chat.

**Frontend:**
- `MessageView` shows a "Truncated" badge + Continue button on truncated
  messages; Continue starts a normal run via `POST /chats/{id}/messages/{id}/continue`.

**Acceptance criteria:** a reply that hits the cap is continued automatically up
to twice with no apology or recap; truncated tool calls never execute; after the
cap the message is marked truncated and offers a working Continue action; long
outputs prefer files over chat text; reloading preserves the truncation state.

---

## 9. Version history hardening, branching, and forking — implemented ✅

**Implemented ✅** — the hybrid tree design below shipped (edit-resend at any
user node, leaf-only regenerate, branch switching with per-subtree tip
memory, composer-selected model for every generation with no chat-model
persist on regenerate/edit). The design notes below are kept as context;
deliberately deferred: branch-in-new-chat fork, regenerate-any-assistant,
version preview menu beyond sibling previews, and tasks/workspace snapshots
for rewind rollback.

**Goal:** keep Nexus's encrypted, server-authoritative version provenance and
backend-owned runs, but fix the correctness bugs in the current linear model
and gain the tree behaviours the PrismML/llama.cpp WebUI has (edit/regenerate
at any position, save-without-resending, fork conversation at a message,
branch-aware delete) without importing its client-only IndexedDB storage.

**Current-state findings (verified against code + tests):**

- Model is linear `messages.seq` slots, each with `message_versions` rows and a
  per-message `active_version_id`; assistant versions link back with
  `reply_to_version_id`. Switching one side of a turn activates the linked
  side (one step only, in `routes/chats.py:activate_message_version`).
- Concrete bugs: (a) `App.tsx:handleActivateVersion` applies only the message
  the user clicked and drops the linked message the API returns, so the other
  half of the pair stays stale until reload; (b) the generic edit endpoint
  (`PATCH /messages/{id}` → `create_message_version(content=…)`) wipes an
  assistant version's `reasoning`/`tool_events` (verified experimentally);
  (c) if no assistant version replies to the active user version, the UI
  filters it out of the switcher but still renders its old active content —
  a reply to a prompt that is no longer shown; (d) pair activation is several
  separately-committed writes, not one transaction.
- UX limits: edit only the *last* user message (via the composer, no
  attachment editing, always re-sends); regenerate only the last turn; no
  assistant edit, no mid-conversation edit/regenerate, no message delete UI,
  no fork/clone chat at all. Downstream messages are shared across versions,
  so divergent follow-ups per version cannot be represented.
- Payload: every chat load decrypts and returns *all* versions of *all*
  loaded messages (only tool `output` is stripped); the dedicated
  `GET …/versions` endpoint is unused by the frontend.

**PrismML/llama.cpp WebUI reference shape (branch `prism`, `tools/ui`):**
client-side IndexedDB tree — each message is a node (`parent`, `children[]`),
the conversation holds one `currNode`, and the visible transcript is the
root→`currNode` path (`filterByLeafNodeId`). Edit user = sibling branch +
regenerate, or in-place "save only"; edit assistant = in-place or sibling
("branch after edit"); regenerate = new sibling assistant (optional model
override); sibling navigation jumps to that sibling's subtree leaf; fork
clones the root→message path into a new conversation
(`forkedFromConversationId`, optional attachments, sidebar tree/reparenting);
delete cascades to descendants with a counted confirmation. Its storage is
browser-local and unencrypted with denormalised `children[]` arrays — do not
copy that part.

**Target decision — hybrid (chosen):** server-side message *tree*, but only
the restrained consumer-app surface (ChatGPT/Claude/DeepSeek/Kimi/Qwen style):

- Each message version is a tree node; chats hold one `active_leaf_version_id`;
  the visible transcript and the model context are exactly the root→leaf path.
  Edits and regenerates create *sibling* nodes (new branches) — never
  overwrite, never append superseded text to the context (the append-only-log
  "ghost edit" failure; cf. tianpan.co, assistant-ui editing guide).
- **Edit user messages at any position on the active path**: inline editor in
  place of the bubble; submitting *rewinds* — creates a sibling user node +
  fresh assistant reply, moves the leaf, and the old path survives as the
  other branch. The editor states how many messages will be rewound and
  warns when the rewound span ran mutating tools (tasks/files/sandbox/email
  are **not** rolled back — cf. DeepSeek Harness rewind plugins, Claude Code
  rewind). Cancel restores the original with no request. No save-only-updates
  mode in v1 (keeps "shown reply actually answers shown prompt" invariant).
- **No assistant-message editing at all** (drops Prism/OpenWebUI assistant
  edit/save-as-copy). Replies change only by regenerating.
- **Regenerate only the leaf assistant reply** in v1 (ChatGPT-style
  restraint); older replies expose only the branch switcher if they have
  siblings. Regenerating an older reply later = same rewind machinery.
- **Branch switching at any level**: small `< n/m >` control under a message
  iff it has siblings (no tree visualiser, no branch names/merging/deleting
  branches, no fork button in v1). Switching moves the leaf to that sibling's
  subtree tip (per-node last-active-child chain), replaces the visible path
  below that level, and persists server-side. All branch/edit/regenerate
  actions disabled while a run is active.
- Reference implementations checked: assistant-ui (edit = sibling branch,
  `BranchPicker` hidden when single, disabled while running), Trigger.dev
  branching (parent-pointer tree, explicit active leaf), Open WebUI
  (backend `parent_id` rows, `childrenIds` reconstructed, `currentId` leaf,
  sibling jump to deepest child; Qwen Chat was built on it), PrismML tree
  (previous section). Kimi Work ships the same restraint split: branch from
  any turn, but edit-and-rewind only the last message.

**Phased work items:**

- **Phase 0 — correctness fixes on the current model (bridge until cutover):**
  apply *all* messages returned by activate in `App.tsx` (or retire that
  endpoint with the tree cutover); restrict the generic edit endpoint to
  user messages with resubmit semantics (removes the assistant
  reasoning/tool wipe); stop returning all historical versions on chat load;
  regression tests.
- **Phase 1 — additive schema + shadow validation:** add
  `message_versions.parent_version_id` and `chats.active_leaf_version_id`;
  backfill by walking the current linear transcript (spine = current active
  versions; assistant parent = existing `reply_to_version_id`; user parent =
  preceding slot's assistant node by spine/timestamp — inactive branches keep
  today's shared downstream, accepted approximation); dual-write pointers on
  new writes; assert in tests that reconstructed active path == today's
  active transcript on fixture DBs. Reads still use the old model.
- **Phase 2 — tree cutover (backend):** path-based `build_context`, chat GET
  paging over the path (inactive branches' contents no longer sent at all),
  runs targeted at node ids. New endpoints (transactional):
  `POST /chats/{id}/nodes/{node_id}/edit-resend` (sibling user node +
  assistant node + leaf move + run; server rejects non-user nodes and
  same-text no-ops), `POST /chats/{id}/regenerate` (leaf assistant only,
  enforced server-side), `POST /chats/{id}/switch-branch` (sibling node →
  move leaf → return new path). Resend/regenerate model = composer-selected
  model without persisting it as the chat model.
- **Phase 3 — frontend:** inline user-message editor (existing attachments
  removable, add via existing upload flow, Esc/Cancel restores, rewind-count
  + mutating-tool warning computed from loaded path tool names, blocked
  while streaming); `< n/m >` switcher replacing the pair-activation logic
  (path replacement + scroll: follow tail if previously at tail, else keep
  anchor); regenerate button leaf-only. Keep the existing slide animation.
- **Phase 4 — cleanup + escape hatches (only if still wanted):** drop
  `messages.seq`/`active_version_id` dual-write and old endpoints;
  "branch in new chat" (ChatGPT-style path clone with remapped ids — the
  moment to decide workspace/tasks cloning); regenerate-any-assistant;
  version preview menu on the counter; tasks/workspace snapshots
  (Claude Code-style conversation-only vs conversation+files rewind).

**Files:** `src/nexus/db.py`, `src/nexus/routes/chats.py`, `src/nexus/agent.py`,
`web/src/App.tsx`, `web/src/types.ts`, `web/src/components/MessageView.tsx`,
`web/src/components/ChatView.tsx`, `web/src/components/VersionSwitcher.tsx`,
`web/src/components/Sidebar.tsx`, `tests/test_message_versions.py`,
`tests/test_version_api.py`, plus new fork/tree tests.

**Acceptance criteria:** the visible transcript is always exactly one
root→leaf path and `build_context` sends exactly that path (a test edits a
mid-conversation prompt and asserts the superseded branch is absent);
editing any user message rewinds coherently with an accurate count/warning
and cancel is a no-op; switching a branch at any level restores that
subtree's tip and survives reloads/devices; regenerate is leaf-only and
assistant editing is impossible via UI *and* API; branch actions are
disabled during runs; chat loads do not decrypt inactive branches; migration
reconstructs today's active transcript byte-for-byte on fixture DBs; all new
behaviour has API + DB regression tests.

---
