# AGENTS.md — Nexus

This file orients agents working on **Nexus**, a self-hosted, single-user
ChatGPT replacement that works with any model on NVIDIA NIM or OpenRouter
(Nemotron 3.5 VL Super is enabled by default). It streams reasoning, calls
tools, searches the web through a local SearXNG instance, and gives the model
a disposable Linux sandbox for Python, git, curl, and file output.

Keep this file current when you change user-facing behavior, commands, or the
codebase layout.

---

## One-line summary

Single FastAPI process serving a React (TypeScript/Vite) SPA. Backend in
`src/nexus/`, frontend in `web/src/`, SQLite at `data/nexus.db`, config via
`ASSISTANT_*` env vars in `.env`.

---

## Essential commands

| Task | Command |
|------|---------|
| Install backend deps | `uv sync` |
| Install frontend deps | `npm --prefix web install` |
| Build frontend (production) | `npm --prefix web run build` |
| Run backend with reload | `uv run uvicorn nexus.main:app --reload --port 8848` or `uv run nexus` |
| Run frontend dev server | `npm --prefix web run dev` (proxies `/api` to `:8848`, port `5173`) |
| Run tests | `uv run pytest` |
| Type-check frontend | `npx tsc --noEmit` |
| Sandbox one-time host setup | `sudo ./scripts/setup-sandbox-user.sh` |
| Test the sandbox | `./scripts/test-sandbox.sh` |

The app opens at `http://127.0.0.1:8848`. It binds to loopback by default; set
`ASSISTANT_HOST=0.0.0.0` only with a password and preferably HTTPS.

---

## Stuff you need to know about the architecture

This is the short version so you spend less time exploring. Full details live
in `docs/architecture.md`, `docs/development.md`, and `docs/tools.md`.

### Components

```
React UI (web/src)  <== HTTP/SSE /api ==>  FastAPI backend (src/nexus)
                                                    |
                                          SQLite DB (data/nexus.db)
                                                    |
                                          Provider API (NIM / OpenRouter)
                                                    |
                                          SearXNG (search) / Podman (sandbox)
```

### Backend (`src/nexus/`)

| Module | Responsibility |
|--------|----------------|
| `config.py` | Runtime config + filesystem layout from `ASSISTANT_*` env vars |
| `main.py` / `__main__.py` | FastAPI app, lifespan, CORS, auth, security headers, SPA serving; CLI entry (`uv run nexus`) |
| `db.py` | SQLite persistence (aiosqlite), schema, migrations, encryption |
| `crypto.py` | Fernet at-rest encryption for sensitive DB fields |
| `agent.py` | Streaming tool-use loop: context building, tool calling, SSE emission, title generation |
| `runs.py` | Backend-owned `Run`/`RunRegistry`: replayable event log, subscribers, progress persistence, cancellation |
| `providers.py` | Provider registry, named API-key accounts, model/account resolution, streaming client |
| `retry.py` | `RetryPolicy`, `parse_retry_after_ms`, `is_retryable`, `next_delay` |
| `prompt.py` | System prompt |
| `media.py` | Render images/PDF pages as native visual content; classify files MIME→modality and encode native audio/video/file parts |
| `routes/chats.py` | Chat, message, task, version, SSE-stream endpoints |
| `routes/files.py` | Upload handling and read-only file serving |
| `routes/notes.py` | User notes CRUD |
| `routes/settings.py` | Settings, health, auth, model catalog, custom models |
| `tools/base.py` | Tool registry, `Tool`, `ToolContext`, `ToolResult` (`awaiting_user` pauses a turn) |
| `tools/clarify.py` | `ask_questions`: validates question sets/answers, formats answer text |
| `tools/files.py` | `write_file`, `read_file`, `list_files` |
| `tools/sandbox.py` | Isolated Podman container execution |
| `browser_container.py` / `browser_sessions.py` | Long-lived Chromium container lifecycle (own container, loopback CDP, no mounts) + session registry, aria snapshots/refs, per-request egress guard |
| `tools/browser.py` | `browser_*` tools (registered only when `ASSISTANT_BROWSER_ENABLED`); see `BROWSER_PLAN.md` |
| `tools/search.py` | SearXNG web search |
| `tools/tasks.py` | Goal/task tools |
| `tools/notes.py` | User notes tools |
| `tools/webfetch.py` | Web page fetch + extraction |

### Frontend (`web/src/`)

React + TypeScript + Vite, packaged with Capacitor for Android
(`web/android/`).

| File | Responsibility |
|------|----------------|
| `App.tsx` | Composition root: boot/auth, cross-cutting actions, panel state, rendering wiring (hooks below own chat/stream/file state) |
| `useStream.ts` / `useChats.ts` / `useFiles.ts` / `useAvailableModels.ts` / `useToast.ts` / `useSidebarDrag.ts` | Stream/SSE+reconnect, chat list/load, file listing, model selection, toast, sidebar drag — extracted from `App.tsx` |
| `streamHelpers.ts` | Pure stream helpers/types extracted from `App.tsx` |
| `api.ts` | API client (`streamRequest`, `uploadFile`, fetch helpers) |
| `server.ts` | Server URL/token storage (native + web) |
| `useChatHistory.ts` | Load the latest chat page and prepend older pages on scroll |
| `useGesture.ts` | Drag-follow touch gesture hook |
| `types.ts` | TypeScript interfaces (Chat, Message, ToolEvent, SettingsSnapshot, …) |
| `styles.css` | Global styles |
| `components/` | `ChatView`, `MessageView`, `Composer`, `Sidebar`, `ChatHeader`, `ComposerDock`, `SettingsDialog` (+ `ProviderPanel`/`PersonalisationPanel`/`NotesPanel`/`StatsPanel`/`IntegrationsPanel`), `TasksPanel`, `ToolTimeline` (+ `toolTimeline/grouping`, `toolTimeline/bodies`), `BranchSwitcher`, `FilePreview`, `Markdown`, `QuestionCard`, `Connect`, `Login`, `Welcome`, `Brandmark` |

`ChatView` renders a measured window of messages and requests older pages as the user approaches the top of the loaded transcript. The chat detail endpoint still returns the full transcript for callers that omit paging parameters.

### One chat turn (data flow)

1. Frontend `POST /api/chats/{chat_id}/messages` with content + attachments.
2. Backend creates user and assistant branch nodes (`status` `streaming`; each
   node's parent is the previous leaf / the new user node), moves the chat's
   active leaf to the assistant node, registers a backend-owned run targeting
   that node, and returns an SSE stream.
3. `agent.run_turn` builds context from the DB (recent window, ≤350k chars,
   ≤70 messages, ≤6 images), replaying earlier reasoning, tool calls, and tool
   results, and adds the system prompt (with user notes, custom instructions,
   and the live goal/task list), then streams from the provider. Reasoning is
   replayed provider-natively where possible: each step's scalar reasoning
   field and verbatim `reasoning_details` (Claude signatures, encrypted blobs)
   ride on the same assistant message as their tool calls, stored in the
   encrypted-at-rest `reasoning_steps` column (with the OpenRouter upstream
   host that served the step). Encrypted/signed details replay natively only
   to the producing provider/model — on OpenRouter, only when routing pins
   that upstream host; portable reasoning replays across same-family models.
   A reasoning-worded 400 retries once with opaque details stripped.
   DeepSeek targets reconstruct `reasoning_content` from readable text; other
   model switches fall back to a labelled plaintext digest. Legacy rows
   without steps keep the old replay.
4. On tool calls, the backend executes the tool, emits `tool_call`/`tool_result` SSE events, appends tool messages, and continues the loop (up to `max_tool_steps`). An `ask_questions` result instead persists the question set on the assistant node (`questions` column, encrypted), emits a `question` event, and ends the turn as `awaiting_user`; answering posts the answers as a normal user message with structured `answers` metadata and starts a fresh turn, while dismissing/editing past/regenerating/superseding marks the set discarded/superseded.
5. Progress is persisted every ~2 seconds and at tool boundaries. On completion, `update_message` writes the run's branch node with `complete`, `error`, `interrupted`, or `awaiting_user`, a title is generated on the first turn, and a `done` event is emitted with version info.
6. Frontend renders deltas, reasoning, tool events, and the branch switcher. A dropped socket reattaches via `GET /api/chats/{chat_id}/runs/{message_id}/stream?after=<seq>`; a disconnect never cancels the run.

### Database & storage

- SQLite with WAL journal, foreign keys, `secure_delete`. Tables: `chats`,
  `messages`, `message_versions`, `tasks`, `uploads`, `settings`, `user_notes`,
  `custom_models`, `model_catalog`, `provider_accounts`, `integration_events`.
  Sensitive columns are encrypted at rest with Fernet. `model_catalog.account_id`
  pins a model to a named provider key; empty uses the provider default.
- Conversations are trees of version nodes (`message_versions`): each node has
  `parent_version_id` + `depth`, siblings share a parent, and
  `chats.active_leaf_version_id` marks the visible tip. The transcript and
  model context are exactly the root→leaf path. Editing a user node
  (edit-resend) creates a sibling user node + fresh reply and rewinds the
  leaf; regenerating is leaf-only; switching branches follows
  `last_active_child_id` links so each subtree remembers where you left it.
  `messages` slots/`seq`/`active_version_id` remain as a legacy mirror.
  Assistant messages cannot be edited. Tool side effects (tasks, files,
  sandbox, email) are not rolled back by rewinding.
- Config layout: `data/nexus.db`, `data/home/useruploads/`,
  `data/home/outputs/`, `data/home/.workspaces/`,
  `~/.config/nexus/secret.key` (encryption key, if not using
  `ASSISTANT_ENCRYPTION_KEY`), `.env` (runtime config, gitignored).

### Runtime boundaries to remember

- Single-user by design: no multi-tenant isolation. Run one instance per
  person, each with its own database and encryption key.
- Run the backend with a single Uvicorn worker. The run registry and replay
  event log are in-process; multiple workers would each own different runs.
- `data/`, `*.db`, `.env`, and key files are gitignored.
- The sandbox protects your home directory and keys from the model's code,
  **not** the app process from you.
- Back up `~/.config/nexus/secret.key` (or the `ASSISTANT_ENCRYPTION_KEY`):
  without it, the encrypted database cannot be recovered.

---

## Repository layout

```
src/nexus/          backend (FastAPI)
web/src/            frontend (React + TypeScript + Vite)
web/android/        Capacitor Android app
sandbox/            sandbox Containerfile
scripts/            setup-sandbox-user.sh, build-sandbox.sh, test-sandbox.sh,
                    perf-fixture.py + perf-drive.mjs (Android perf harness, TODO item 6)
android-sdk/        vendored Android SDK
tests/              pytest tests
docs/               detailed reference and operational guides
data/               runtime data (gitignored)
.env                runtime config (gitignored)
```

## Code conventions

Follow these when touching code; they match `docs/development.md` and
`docs/contributing.md`.

### Python (`src/nexus/`, `tests/`)

- `requires-python = ">=3.13"`; Python 3.13 (see `.python-version`).
- Dependency manager: `uv` (`uv sync`, `uv run …`).
- Module docstring first, then the Apache 2.0 copyright header:

  ```python
  """Module summary."""
  # Copyright (C) 2026 Ellie Wells <elilovescomputers@gmail.com>
  #
  # Licensed under the Apache License, Version 2.0 (the "License");
  # ... (full block, see src/nexus/agent.py)
  #

  from __future__ import annotations
  ```

- Type hints on public functions; `logger = logging.getLogger(__name__)`.
- Tests: `pytest` + `pytest-asyncio` (`asyncio_mode = "auto"`), files in
  `tests/`. Run with `uv run pytest`.
- Linting/formatting are **planned, not configured** (TODO items 6–7: add
  `ruff` + `mypy` to dev dependencies). Do not introduce a new linter without
  updating `pyproject.toml` and `TODO.md`.

### TypeScript / React (`web/src/`)

- React functional components + hooks, TypeScript strict mode,
  `lucide-react` icons.
- Dev server: `npm --prefix web run dev`; build: `npm --prefix web run build`;
  type-check: `npx tsc --noEmit`.
- No ESLint/Prettier or frontend unit tests yet (TODO item 6).

### Commits

Conventional, descriptive messages (see `git log`). Commit directly on
`main`; this is a single-user project and the agent is the maintainer, so
there is no need to create a throwaway branch for every change. Reserve a
named branch only for larger, isolated work that benefits from being kept
separate until review.

---

## Documentation standards (from docs/contributing.md)

- `README.md` — project front door, quick start, feature overview.
- `CHANGELOG.md` — versioned release notes (Keep a Changelog style).
- `COMPLETED.md` — canonical record of implemented features.
- `TODO.md` — planned work / backlog.
- `CLEANUP_PLAN.md` — codebase hygiene plan (code splits, backend fixes,
  testing/tooling).
- `FUTURE_PLANS.md` / `MOBILE_APP_PLANS.md` — big features and mobile plans.
- `docs/` — detailed reference: installation, configuration, usage, tools,
  API, sandbox, security, architecture, development, mobile, contributing.

When you ship a user-facing change, update the relevant `docs/` file and the
root tracking files.

---

## How to make a change

1. Pick an item from `TODO.md` (or `CLEANUP_PLAN.md` for hygiene work).
2. Make the change on `main`, following the coding style above. (Do not
   create a new branch for every small change; only use a named branch for
   larger, isolated work that benefits from being kept separate.)
3. Commit directly on `main` with a conventional, descriptive message.
4. Add or update tests in `tests/` where applicable.
5. Update `docs/` and root tracking files if the change affects users.
6. Open a pull request (or commit directly if you are the maintainer).

---

## License

Apache 2.0 — see `LICENSE`.
