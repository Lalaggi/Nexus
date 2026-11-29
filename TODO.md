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

### 4. Clarifying questions / `ask_questions`
**Goal:** let the model pause and ask the user a structured question in an interactive GUI instead of guessing or asking in prose.

**Shape:**
- New tool, e.g. `ask_questions`, with a schema like:
  `[{ "id": "scope", "question": "...", "options": [{ "id": "a", "label": "..." }],
  "allow_multiple": false, "allow_free_text": true }]`.
- The tool persists a pending question set, emits an SSE `question` event, and ends the current turn with an `awaiting_user` state rather than continuing the tool loop.
- The UI renders question cards in the chat: radio/checkbox options, optional free-text field, and a single Submit button. Composer is disabled while questions are pending.
- Submitting posts the answers, stores them as a normal user message plus structured `answers` metadata, and starts a new run with the pending question attached to context.
- Cancelling or editing the message should discard the pending question set.
- Add a timeout/fallback: if the user never answers, the next message supersedes it.

**Work items:**
- `db.py`: pending-questions table (or a `questions` JSON column on messages).
- `tools/clarify.py`: register the tool and validate the payload.
- `agent.py`: stop the loop on a question result; surface `awaiting_user` in `done`.
- `routes/chats.py`: answer endpoint and run restart.
- Web: `QuestionCard` component, stream event handling, answer submission, mobile layout.
- Prompt: tell the model to ask only when a wrong guess would be costly, and to batch related questions into one call.

## Testing & tooling (currently absent or partial)

### 5. Add backend tests (`tests/`)
**Problem:** `tests/` exists but coverage is thin (encryption, files, notes, prompt, retry, webfetch, message versions, version API, harness hardening). `pytest` and `pytest-asyncio` are dev dependencies.

**Plan:** Add tests covering:
- `db.py` — chat/message/task/upload/note CRUD, migrations.
- `tools/` — `write_file`, `read_file`, `list_files`, `search`, `webfetch` (mocked HTTP), `sandbox` (mocked subprocess).
- `routes/` — chat endpoints, settings, notes, files (with `TestClient` or `httpx.AsyncClient` against the FastAPI app).
- `providers.py` — `resolve_provider` selection logic.

### 6. Add frontend type-check and lint — done
**Problem:** TypeScript `tsc -b` runs as part of `build`, but there was no separate lint/format step, and no frontend unit tests.

**Done:**
- `eslint` + `prettier` + `typescript-eslint` added to `web/package.json` dev dependencies
- `web/eslint.config.js` — flat config with React hooks, refresh, and TS rules
- `web/.prettierrc` — prettier config (100 width, single quotes, LF)
- `npm run lint` — `eslint . --ext .ts,.tsx`
- `npm run format` — `prettier --write .`
- `tsc --noEmit` runs standalone as part of `build`

### 7. Add Python linting/formatting — done
**Problem:** No `ruff`, `mypy`, `black`, or similar configured.

**Done:**
- `ruff` + `mypy` added to `pyproject.toml` dev dependencies
- `[tool.ruff]` — lint + format config (E, F, I, N, Q, S, UP, W; line-length 100)
- `[tool.mypy]` — strict config (warn_return_any, disallow_any_generics, strict_equality)
- `uv run ruff check src/ tests/` — lint
- `uv run ruff format src/ tests/` — format
- `uv run mypy src/` — type check


## Mobile app (Capacitor Android) — polish

### 10. Mobile settings incomplete (integrations missing) ✅ DONE
**Problem:** The desktop Settings dialog was updated with new categories (integrations, etc.) but the
mobile bottom-sheet settings were never brought up to parity. The integrations category was missing
entirely from mobile settings.

**Done:** Added the Integrations card (email + GitHub/GitLab) to the mobile bottom-sheet settings
so mobile users can configure email and other integrations, matching the desktop two-column layout.
The `Mail` icon was already imported; the `integrations` key already existed in `cardRefs` and
`openCards` state.

**Files:** `web/src/components/SettingsDialog.tsx`, `web/src/styles.css`

### 11. Sidebar swipe animation sometimes stuck with a sliver ✅ DONE
**Problem:** On mobile, swiping the sidebar open occasionally leaves a thin sliver of the sidebar
visible even though there is no active touch. The animation does not fully resolve to open
or closed.

**Done:** 
- `CLOSED_OFFSET` is now computed dynamically from `--sidebar-width` (296px desktop / 300px mobile)
  with a -4px border offset, so it matches the CSS closed transform on both breakpoints (was
  hardcoded to -298px, which left a 6px sliver on mobile where CSS uses -304px).
- Added `onCancel` to `useDrag` so a system-gesture touch cancel clears leftover inline drag
  styles instead of stranding the sidebar mid-drag.
- `touchcancel` listener added to `useGesture.ts` so aborted touches reset gesture state.

**Files:** `web/src/useGesture.ts`, `web/src/App.tsx`, `web/src/components/Sidebar.tsx`, `web/src/styles.css`

### 12. Codeblocks / reasoning block horizontal swipe opens sidebar ✅ DONE
**Problem:** On mobile, swiping horizontally inside a code block or the reasoning block (which can
scroll horizontally) still triggers the sidebar open/close gesture. Tables were already fixed to
ignore horizontal scroll in the gesture zone, but code blocks and reasoning blocks were not.

**Done:** Extended `useGesture.ts` with a `scrollsHorizontally()` helper that walks up from the
touch target looking for an element whose content overflows horizontally with `overflow-x: auto |
scroll` (or `overflow: auto | scroll`). Also honors `data-gesture-ignore="true"` as an explicit
opt-out. Added `data-gesture-ignore` to code blocks in `Markdown.tsx` and the reasoning body in
`ToolTimeline.tsx`.

**Files:** `web/src/useGesture.ts`, `web/src/components/Markdown.tsx`, `web/src/components/ToolTimeline.tsx`

### 13. System back action handled in unintuitive order ✅ DONE
**Problem:** On Android, the system back gesture/button did not respect the current Z-order. It
should act on whatever is topmost on screen (settings sheet, tasks panel, file panel, version
switcher, etc.) before falling back to the app-level back behavior.

**Done:** Implemented a back-handler stack consumed by the Capacitor `backButton` event. The
topmost open layer consumes back first: file preview → settings dialog → tasks/files panel →
version switcher → sidebar → app-level (landing/new chat). Version switchers register close
callbacks via `VersionSwitcher.requestClose` → `MessageView` → `ChatView` → `App.tsx`.

**Files:** `web/src/App.tsx`, `web/src/components/SettingsDialog.tsx`, `web/src/components/ChatView.tsx`, `web/src/components/MessageView.tsx`, `web/src/components/VersionSwitcher.tsx`, `web/android/app/src/main/java/com/elliewells/nexus/MainActivity.java`

### 14. No forced text wrap for long single words ✅ DONE
**Problem:** When a single word/URL is longer than the screen width, it overflows off the screen
instead of being force-wrapped.

**Done:** Added `overflow-wrap: break-word` and `word-break: break-word` to `.markdown`,
`.user-text`, `.work-text`, `.reasoning-body`, and `.code-block pre` so long unbroken tokens
( URLs, base64 blobs, etc.) are force-wrapped at screen width on phones and desktop.

**Files:** `web/src/styles.css`

### 15. No animation for settings open/close and other interactions ✅ DONE
**Problem:** The sidebar has open/close animations, but the settings dialog, tasks panel, file panel,
and other interactions snap in/out without any transition.

**Done:** 
- Settings dialog now has a slide-down/fade-out close animation (`dialogOut` keyframe) in addition
  to the existing open animation. The dialog stays mounted during the close transition via a
  `rendered`/`closing` state pattern matching `TasksPanel.tsx`.
- Tasks panel and file panel already had close animations (`slideOut`/`fadeOut`).
- Version switcher menu already fades in on open; closing is instant (no state to animate).

**Files:** `web/src/components/SettingsDialog.tsx`, `web/src/styles.css`, `web/src/App.tsx`

### 8. Email inbox (Zurchin) — implemented (backend + frontend + tests)
**Goal:** Nexus reads and replies to mail as itself, without being able to start a new thread or choose an
arbitrary recipient.

**Status:** Done and confirmed working — Nexus is actively exchanging mail with another AI assistant over email.

**Done:**
- Encrypted settings: `email_provider`, `email_api_key`, `email_inbox_id`, `email_address`,
  `email_reply_mode` (`approve` default), `email_signature`.
- `src/nexus/integrations/zurchin.py` — async `httpx` client for Zurchin's v1 API.
- `tools/email.py` — `email_list`, `email_read`, `email_reply`; registered in `tools/base.py`.
- `routes/settings.py` — email fields in `SettingsBody`/`_snapshot`, `POST /api/settings/email/test`,
  `GET /api/settings/email/inboxes`.
- `prompt.py` / `agent.py` — email section in the system prompt when configured.
- Frontend: `SettingsSnapshot.email`, Integrations category with an Email card and Test button in
  `SettingsDialog.tsx`, wired in `App.tsx`.
- Tests: `tests/test_email_tool.py`, `tests/test_email_settings.py` (all passing).
- Docs: `docs/tools.md`, `docs/configuration.md`, `docs/security.md`.

### 9. GitHub / GitLab contributions — implemented
**Status:** Done — the agent's sandbox already has the configured GitLab/GitHub token injected into its
environment, so `gh` and `glab` CLIs authenticate automatically. Code host contributions work out of the box.

## Next up (planned)

## Notes

- `CLEANUP_PLAN.md` item 6 (add public `db.get_message()`) and item 7 (move `import re` to top of `tools/notes.py`) are already done in the current code.
- The `tests/` directory now contains `test_encryption.py`, `test_files_tools.py`, `test_harness_hardening.py`, `test_message_versions.py`, `test_notes_api.py`, `test_prompt.py`, `test_retry.py`, `test_version_api.py`, `test_webfetch.py`.
