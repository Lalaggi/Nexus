# Architecture

Nexus is a single FastAPI process serving a React UI. This document describes the architecture and data flow.

## Components

```
+----------------+      HTTP/SSE      +-------------------------+
|  React UI      | <================> |  FastAPI backend        |
|  (web/src)     |      /api          |  (src/nexus)            |
+----------------+                    +-------------------------+
                                                 |
                                      +----------v----------+
                                      |  SQLite database    |
                                      |  (data/nexus.db)    |
                                      +----------+----------+
                                                 |
                                      +----------v----------+
                                      |  Provider API       |
                                      |  (NIM / OpenRouter) |
                                      +----------+----------+
                                                 |
                                      +----------v----------+
                                      |  SearXNG (search)   |
                                      |  Podman (sandbox)   |
                                      +---------------------+
```

## Backend (`src/nexus/`)

| Module | Responsibility |
|--------|--------------|
| `config.py` | Runtime configuration and filesystem layout (`ASSISTANT_*` env vars) |
| `main.py` | FastAPI app, lifespan, CORS, auth middleware, security headers, SPA serving |
| `__main__.py` | CLI entry point (`uv run nexus`) |
| `db.py` | SQLite persistence (aiosqlite), schema, migrations, encryption |
| `crypto.py` | Fernet at-rest encryption for sensitive DB fields |
| `agent.py` | Streaming tool-use loop: context building, tool calling, SSE emission, title generation |
| `runs.py` | Backend-owned `Run`/`RunRegistry`: event log, replay, subscribers, progress persistence, cancellation |
| `providers.py` | Provider registry, named API-key accounts, model/account resolution, OpenAI-compatible streaming client |
| `retry.py` | Retry/rate-limit handling: `RetryPolicy`, `parse_retry_after_ms`, `is_retryable`, `next_delay` |
| `prompt.py` | System prompt |
| `media.py` | Render images/PDF pages as native visual content; classify files by MIME→modality and encode native audio/video/file parts |
| `routes/chats.py` | Chat, message, task, version, and SSE-stream endpoints |
| `routes/files.py` | Upload handling and read-only file serving |
| `routes/notes.py` | User notes CRUD |
| `routes/settings.py` | Settings, health, auth, model catalog, custom models |
| `tools/base.py` | Tool registry, `Tool`, `ToolContext`, `ToolResult` |
| `tools/files.py` | `write_file`, `read_file`, `list_files`, `edit_file` |
| `tools/sandbox.py` | Isolated Podman container execution |
| `tools/search.py` | SearXNG web search |
| `tools/tasks.py` | Goal/task tools |
| `tools/notes.py` | User notes tools |
| `tools/webfetch.py` | Web page fetch + extraction |

## Frontend (`web/src/`)

React + TypeScript + Vite, packaged with Capacitor for Android.

| File | Responsibility |
|------|--------------|
| `App.tsx` | Composition root: boot/auth, chat loading, streaming, settings wiring |
| `api.ts` | API client (`streamRequest`, `uploadFile`, fetch helpers) |
| `server.ts` | Server URL/token storage (native + web) |
| `useChatHistory.ts` | Fetch the latest chat page and prepend older pages as requested |
| `useGesture.ts` | Drag-follow touch gesture hook |
| `types.ts` | TypeScript interfaces (Chat, Message, ToolEvent, SettingsSnapshot, ...) |
| `styles.css` | Global styles |
| `components/` | `ChatView`, `MessageView`, `Composer`, `Sidebar`, `SettingsDialog`, `TasksPanel`, `ToolTimeline`, `BranchSwitcher`, `FilePreview`, `Markdown`, `Connect`, `Login`, `Welcome`, `Brandmark`, `NexusIcons` |

`ChatView` uses TanStack Virtual to mount a measured window of messages. The chat route pages history along the active branch path by a `"<depth>:<node_id>"` cursor and decrypts only the requested page's nodes (inactive branches are not sent). Loaded pages stay in the client's transcript state, so scrolling back through them needs no request.

## Data flow — one chat turn

1. Frontend `POST /api/chats/{chat_id}/messages` with content + attachments, plus optional `model` and `provider`.
2. Backend resolves the chat's model/provider against the model catalog (`model_catalog` table), creates the user message and a `streaming` assistant message, and registers a backend-owned run in `RunRegistry`.
3. `agent.run_turn` builds context from the database (recent window, up to 350k chars, ≤70 messages, ≤6 images). Earlier assistant turns are replayed with their reasoning, tool calls, and tool results, and the persisted goal/task list is added to the system prompt, so a continuation does not restart from a blank slate. The system prompt also carries user notes and custom instructions.
4. On tool calls, the backend executes the tool, emits `tool_call`/`tool_result` SSE events, appends tool messages to the context, and continues the loop (up to `max_tool_steps`). When the budget is exhausted, the final answer is a handoff that names what is done, what remains, and the next step; the tool results are persisted for the next turn.
5. While streaming, the run persists partial content, reasoning, and tool events every couple of seconds and at tool boundaries. On completion, `update_message` writes the run's branch node with `complete`, `error`, or `interrupted`, a title is generated on the first turn, and a `done` event is emitted with version info.
6. Frontend renders deltas, reasoning, tool events, and the branch switcher. If the socket drops, it reattaches with the last seen `seq` (or a snapshot) instead of failing the turn.

### Reasoning continuation

Providers disagree on how prior reasoning must be handed back, so Nexus stores it at the granularity providers require — per streamed step, alongside the tool calls that step produced:

- **Capture** (`providers.extract_delta`): the scalar reasoning text plus the field it arrived under (`reasoning_content` / `reasoning` / `reasoning_text`, first non-empty wins), and the structured `reasoning_details` fragments. Fragments are sanitized to the known dialects (OpenRouter `reasoning.text`/`reasoning.summary`/`reasoning.encrypted`; bare Kimi `summary`/`encrypted`) — unknown types are dropped at the boundary — then merged per step: consecutive same-kind text/summary deltas accumulate (a late `signature` fills in), encrypted entries never merge, and conflicting id/index/format/signature starts a new entry. This follows OpenCode's OpenAI Chat protocol handling.
- **Storage**: each step records `{text, reasoning, reasoning_field, reasoning_details, tool_call_ids, upstream_provider}` in the encrypted-at-rest `reasoning_steps` column on `messages`/`message_versions`. `upstream_provider` is the host OpenRouter actually served the step from (stream chunk `provider`), which the Nexus-level provider/model pair cannot distinguish behind one slug. The flat `reasoning` string remains the UI/display text. Steps are not exposed in chat API payloads.
- **Intra-turn**: the reasoning that produced a tool call is echoed on the same assistant message as its `tool_calls`, verbatim — DeepSeek thinking+tools requires `reasoning_content` here, Claude/OpenRouter require the signed or encrypted `reasoning_details` block alongside its tool calls.
- **Cross-turn gating** (`agent._assistant_history_messages` per-step mode: native/portable/deepseek/digest, following OpenCode's same-model replay rule and LibreChat's DeepSeek replay): encrypted and signature-bearing details are host-scoped — OpenRouter may serve the same slug from sibling hosts (e.g. Meta vs Google Vertex for Muse Ember), and a signature replayed to the wrong host draws a 400. They replay natively only on an exact provider+model match (direct providers) or, on OpenRouter, when routing pins exactly the origin host (`provider.only` singleton, or `order` singleton with fallbacks off). Portable reasoning (scalar text, unsigned details) replays on the same slug or same model family via OpenRouter, which translates dialects itself. A DeepSeek target reconstructs `reasoning_content` from readable text; anything else falls back to the labelled plaintext digest. Separately, when stored history (or the current turn) shows opaque reasoning for this provider/model family, requests carry OpenRouter `session_id=chat_id` so sticky routing keeps the chat on the originating host; open-reasoning models send no `session_id` and keep default price/speed provider mixing. (OpenRouter's catalog metadata has no encrypted-reasoning flag, so detection is empirical from captured steps.) As a backstop, the provider client retries a reasoning-worded 400 once with opaque details stripped. Rows without steps (pre-dating this change) always use the legacy fallback. Tool-call ids and per-step grouping/order are preserved in all paths; steps that cannot be matched to their tool events fall back wholesale.

## Background-safe runs

Runs are owned by `RunRegistry`, not by the HTTP request that started them. Each `Run` owns its `run_turn` task, a monotonically sequenced event log, subscriber queues, aggregate content/reasoning/tool state, and a cancel event. A client disconnect only unsubscribes; `POST /api/chats/{chat_id}/stop` is the only user cancellation.

`GET /api/chats/{chat_id}/runs/{message_id}/stream?after=<seq>` replays events after a cursor and then follows live events. A zero or stale cursor returns a `snapshot` with the full current state, so a reload never duplicates deltas. Terminal runs stay replayable for ten minutes (`TERMINAL_TTL`), then return `404`; the frontend refetches the persisted chat.

`GET /api/chats/{chat_id}` includes `active_run` so the app can reattach after a reload or Android WebView recreation. The frontend reconnects on `visibilitychange`, `online`, Capacitor `appStateChange`, and `resume`, with backoff. The 15-second SSE comment is only a liveness ping.

Because the registry is in-process, run this app with a single Uvicorn worker, which matches the single-user design. A backend restart cannot resume generation: startup marks orphaned `streaming` versions `interrupted`, and the UI offers Continue or Regenerate.

## Database

SQLite with WAL journal, foreign keys, and secure_delete. Tables: `chats`, `messages`, `message_versions`, `tasks`, `uploads`, `settings`, `user_notes`, `custom_models`, `model_catalog`, `provider_accounts`, `integration_events`. Sensitive columns are encrypted at rest. Migrations run on startup (duration_ms column, message_versions table, tree parent/depth/leaf backfill, plaintext encryption, model_catalog table, provider_accounts migration).

### Providers and accounts

`providers.py` owns a small declarative provider registry (`PROVIDERS`) instead of scattered
`if provider == ...` checks. A provider has one or more **accounts**: named API keys with their
own base URL, enabled/default state, and provider options. OpenRouter accounts can require ZDR,
which is merged into that request's `provider` object. The model catalog stores an optional
`account_id` per model; an empty binding uses the provider default, while a binding pins the model
to that key. A missing or disabled bound account is a hard error rather than a silent fallback, so
confidential traffic cannot drift to a non-ZDR key.

Model sync runs once per account. For OpenRouter it prefers `/models/user` (the key-scoped list)
and falls back to `/models` only when that endpoint is unavailable; discovered models are bound to
the account that reported them. Provider-supplied metadata (context length, modalities, supported
parameters) is stored as JSON and used for capability checks.

### Model catalog

Nexus is model-agnostic. Available models live in the `model_catalog` table (`provider`, `model_id`, `name`, `enabled`, `is_default`, `source`, `account_id`, `metadata_json`, `context_length`). Nemotron 3.5 Super VL is seeded as **enabled + default** on NIM and **enabled** on OpenRouter so a fresh instance works out of the box. Users search the catalog, enable models they want, bind a model to an account when it should not use the provider default, and pick one as default; only enabled models appear in the message composer dropdown. The catalog can be synced from each account's OpenAI-compatible model list via `POST /api/models/catalog/sync`, or entries can be added manually.

## Versioning

Conversations are trees: each row in `message_versions` is a node with `parent_version_id`, `depth`, and `last_active_child_id`; siblings share a parent, and `chats.active_leaf_version_id` is the visible branch tip. The transcript and `build_context` follow the root→leaf path only. Editing a user node creates a sibling user node plus a fresh assistant sibling and rewinds the leaf (`create_edit_resend`); regenerating appends a sibling reply at the leaf only; switching branches descends via `last_active_child_id` (falling back to the newest child). `messages` slots/`seq`/`active_version_id` are kept as a legacy mirror of each slot's newest version. Assistant messages cannot be edited, and rewinding never rolls back tool side effects (tasks, files, sandbox, email). Every generation uses the composer-selected model; the chat's stored model only re-seeds the composer on open (sends persist it back, regenerates/edits do not), and each assistant node records its own model/provider provenance for display.

## Config layout

- `data/nexus.db` — SQLite database
- `data/home/useruploads/` — uploads (per chat)
- `data/home/outputs/` — generated files (per chat)
- `data/home/.workspaces/` — per-chat scratch
- `~/.config/nexus/secret.key` — encryption key (if not using `ASSISTANT_ENCRYPTION_KEY`)
- `.env` — runtime configuration (gitignored)
