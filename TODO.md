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

### 5. Add animations for every interaction

**Problem:** Some interactions (menu, sidebar) are animated and look good, but smaller things like source bubbles, switching chats, etc. have no animation, making the app feel inconsistent and rough.

**Plan:** Audit all interactive elements and add transitions/animations consistent with the existing sidebar/menu animation style:
- Source bubbles (appear/dismiss)
- Switching chats (cross-fade/slide)
- Any remaining instant UI changes (toasts, toggles, dropdowns, etc.)

### 6. Smart loading of chats to avoid lag with long chats

**Problem:** Long chats render all messages at once, causing lag on load and while scrolling.

**Plan:** Implement virtualized/windowed rendering: load and unload chat messages based on scroll position, keeping only the visible window plus a small buffer in the DOM, hydrating/dehydrating messages as the user scrolls.

### 7. Ensure the model understands it has KaTeX support

**Problem:** The model defaults to `codesegments` instead of `$katex$` for math, meaning it doesn't know it has KaTeX support.

**Plan:** Update the system prompt in `prompt.py` to explicitly tell the model it has KaTeX support and should use `$katex$` for math rather than codesegments/backtick code blocks.

## Notes

- `CLEANUP_PLAN.md` item 6 (add public `db.get_message()`) and item 7 (move `import re` to top of `tools/notes.py`) are already done in the current code.
