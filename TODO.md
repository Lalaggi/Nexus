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

### 10. Mobile settings incomplete (integrations missing)
**Problem:** The desktop Settings dialog was updated with new categories (integrations, etc.) but the
mobile bottom-sheet settings were never brought up to parity. The integrations category is missing
entirely from mobile settings.

**Plan:** Add the integrations category (and any other desktop-only categories) to the mobile
bottom-sheet settings so mobile users can configure email and other integrations.

**Files:** `web/src/components/SettingsDialog.tsx`, `web/src/styles.css`

### 11. Sidebar swipe animation sometimes stuck with a sliver
**Problem:** On mobile, swiping the sidebar open occasionally leaves a thin sliver of the sidebar
visible on screen even though there is no active touch. The animation does not fully resolve to open
or closed.

**Plan:** Ensure the sidebar transform always snaps fully open or closed on lift, and add a
safety check that settles the position when no touch is active.

**Files:** `web/src/useGesture.ts`, `web/src/App.tsx`, `web/src/components/Sidebar.tsx`, `web/src/styles.css`

### 12. Codeblocks / reasoning block horizontal swipe opens sidebar
**Problem:** On mobile, swiping horizontally inside a code block or the reasoning block (which can
scroll horizontally) still triggers the sidebar open/close gesture. Tables were already fixed to
ignore horizontal scroll in the gesture zone, but code blocks and reasoning blocks were not.

**Plan:** Extend the gesture hook to ignore horizontal swipes when the touch started inside an
element that scrolls horizontally (code blocks, reasoning blocks, wide tables, etc.).

**Files:** `web/src/useGesture.ts`, `web/src/components/Markdown.tsx`, `web/src/components/ToolTimeline.tsx`

### 13. System back action handled in unintuitive order
**Problem:** On Android, the system back gesture/button does not respect the current Z-order. It
should act on whatever is topmost on screen (settings sheet, tasks panel, file panel, version
switcher, etc.) before falling back to the app-level back behavior.

**Plan:** Implement a back-handler stack so the topmost interactive sheet/modal consumes the back
action first, closing that layer before any app-level navigation.

**Files:** `web/src/App.tsx`, `web/src/components/SettingsDialog.tsx`, mobile Capacitor back-handler

### 14. No forced text wrap for long single words
**Problem:** When a single word/URL is longer than the screen width, it overflows off the screen
instead of being force-wrapped. Other services force-wrap at screen width even for single words.

**Plan:** Add `word-break: break-word` / `overflow-wrap: break-word` (and `hyphens: auto` where
appropriate) to message content, code blocks, and any container that can hold long unbroken text.

**Files:** `web/src/styles.css`

### 15. No animation for settings open/close and other interactions
**Problem:** The sidebar has open/close animations, but the settings dialog, tasks panel, file panel,
and other interactions snap in/out without any transition.

**Plan:** Add slide/fade animations to settings open/close, tasks panel, file panel, version
switcher, and other modal/sheet interactions so they feel consistent with the sidebar.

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
