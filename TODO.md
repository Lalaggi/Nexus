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

## Next up (planned)

### 5. Smart loading of chats to avoid lag with long chats

**Problem:** Long chats render all messages at once, causing lag on load and while scrolling.

**Plan:** Implement virtualized/windowed rendering: load and unload chat messages based on scroll position, keeping only the visible window plus a small buffer in the DOM, hydrating/dehydrating messages as the user scrolls.

### 6. Background-safe runs: keep generating when the app is minimised, locked, or switched away

**Problem:** A turn is currently owned by the HTTP request that started it. `_sse_stream` in `routes/chats.py` cancels `run_turn` as soon as `request.is_disconnected()` is true (or the stream generator is torn down). Android aggressively throttles/freezes WebView sockets when the app is backgrounded, the screen is locked, or another app takes focus (a split-screen/floating window keeps it alive, which is why that case works). The result is that locking the phone or switching apps silently kills the run mid-answer, and reopening the app shows a truncated message.

**Plan:** Make the run backend-owned and reconnectable, rather than trying to keep the socket alive.

- Add a run registry (e.g. `runs.py`) keyed by assistant message id: it owns the `run_turn` task, an event log (monotonic sequence numbers), a cancel flag, and a terminal state. Client disconnects no longer cancel the task; only an explicit Stop does.
- Persist run progress (assistant text, reasoning, tool events, status) as it is produced — at minimum periodically and on terminal state — so a backend restart leaves a coherent message and a recoverable `interrupted` status.
- Add a replay endpoint, e.g. `GET /api/chats/{chat_id}/runs/{message_id}/stream?after=<seq>`, that replays logged events and then follows live ones. Keep the existing `POST .../messages` stream working by delegating to the same registry.
- Frontend: on `visibilitychange` → visible, `online`, and app resume, refetch the chat and re-attach to any still-active run using the last seen sequence number; stop aborting runs on unload/unmount and remove the "connection lost" hard failure. Render partial output while reattaching.
- Capacitor: listen to `App.addListener("appStateChange", …)` to trigger the reconnect, and re-check on `resume`. Only consider an Android foreground service/keep-alive if reconnect-after-resume proves insufficient, since it needs a persistent notification and Play policy justification.
- Server-side: shorten/keep the 15s SSE ping as a liveness hint only; treat stream loss as a normal client event, not a run failure. Handle an unrecoverable provider disconnect by marking the run failed and leaving the partial message editable/regenerable.

## Notes

- `CLEANUP_PLAN.md` item 6 (add public `db.get_message()`) and item 7 (move `import re` to top of `tools/notes.py`) are already done in the current code.
