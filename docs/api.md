# HTTP API reference

Nexus is a single FastAPI process serving a REST API with JSON bodies and Server-Sent Events (SSE) for streaming turns. All endpoints are prefixed with `/api`.

## Authentication

When `ASSISTANT_PASSWORD` is set, all `/api/` endpoints (except `/api/login`, `/api/auth`, `/api/health`) require a session cookie `assistant_session` or an `Authorization: Bearer <token>` header. The token is obtained from `POST /api/login`.

Login failures are rate-limited (10 failures per 5-minute window per IP). The packaged Android app sends a bearer token and appends `?access_token=` to file URLs.

## Chats — `/api/chats`

### `GET /api/chats`

List all chats, newest first, with message counts and previews.

**Response:** `list[{ id, title, goal, model, provider, created_at, updated_at, message_count, preview }]`

### `POST /api/chats`

Create a new chat.

**Body:** `{ title?, model?, provider? }`

**Response:** the created chat object.

### `PATCH /api/chats/{chat_id}`

Update title, goal, model, or provider.

**Body:** `{ title?, goal?, model?, provider? }`

### `GET /api/chats/{chat_id}`

Get a chat with its messages and tasks.

- No query parameters: returns the full transcript.
- `limit`: returns only the newest page of 1–100 messages, in chronological order. The web app requests 24.
- `before`: pass the previous page's `next_before` cursor to fetch the page immediately before it. Defaults to a limit of 24 if `limit` is omitted.

**Response:** `{ chat, messages[], tasks[], model_available, active_run }`. Paged responses also include `next_before` (a cursor string, or `null` when there are no older messages). `active_run` is `null`, or `{ message_id, seq, status }` for a turn that is still generating on the backend; the client can reattach with the replay endpoint below.

### `PATCH /api/chats/{chat_id}`

Update title, goal, or model.

**Body:** `{ title?, goal?, model? }`

### `DELETE /api/chats/{chat_id}`

Delete a chat and its per-chat uploads, outputs, and workspace files.

## Messages — streaming

### `POST /api/chats/{chat_id}/messages`

Send a user message and stream the assistant's response as SSE.

**Body:** `{ content, attachment_ids[], model?, provider? }`

**Response:** `text/event-stream`. Every event carries a monotonically increasing `seq` (also sent as the SSE `id`). Closing the connection does **not** cancel the run; only `POST /chats/{chat_id}/stop` does. The server emits a `: ping` comment every 15 seconds as a liveness hint only. Events:

- `user_message` — the created user message + resolved provider/model
- `meta` — provider, model, version info for the assistant message
- `snapshot` — full current answer, reasoning, tool timeline, duration, and version info, sent when a client reattaches with no usable cursor
- `delta` — text delta
- `reasoning` — reasoning delta
- `tool_call` — a tool call the model is making (`id`, `name`, `args`)
- `tool_result` — the tool's result (`ok`, `summary`, `data`, `duration`)
- `retry` — provider retry in progress (`attempt`, `max_attempts`, `delay_ms`, `message`)
- `title` — generated chat title (first assistant turn only)
- `done` — turn complete (`content`, `reasoning`, `tool_events`, `duration_ms`, `usage`, `cancelled`, `status`, version info)
- `error` — a fatal error

### `GET /api/chats/{chat_id}/runs/{message_id}/stream?after=<seq>`

Reattach to a backend-owned run. Events after `seq` are replayed, then live events follow on the same connection. `after=0`, or a cursor that has fallen out of the retained event window, produces a `snapshot` instead of replaying individual deltas. Returns `404` if the run is unknown or has been pruned (terminal runs stay replayable for about ten minutes); the client should refetch the chat and use the persisted message instead.

### `POST /api/chats/{chat_id}/messages/{message_id}/continue`

Continue an interrupted or truncated assistant reply, appending to its existing content instead of replacing it. **Body:** `{ model_id? }`.

### `POST /api/chats/{chat_id}/regenerate`

Regenerate the leaf assistant reply of the active branch, appending a sibling branch node instead of duplicating the message. **Body:** `{ model?, provider? }` — the composer-selected model wins; the chat's stored model is not overwritten. Returns the SSE stream.

### `POST /api/chats/{chat_id}/nodes/{node_id}/edit-resend`

Edit a user message on the active branch and regenerate from there: creates a sibling user node plus a fresh assistant sibling, moves the branch leaf, and streams the reply. Assistant nodes and off-branch nodes are rejected (`400`/`409`), as is unchanged text. **Body:** `{ content, attachment_ids?, model?, provider? }`. Returns the SSE stream, starting with an `edit_message` event carrying the edited user entry.

### `POST /api/chats/{chat_id}/switch-branch`

Jump the visible branch to a sibling subtree (the target must share a parent with the current path node for that slot) and return the new path page. **Body:** `{ node_id, limit? }`. Returns `{ messages, next_before, leaf_node_id }`. Rejected with `409` while a run is active.

Chat reads return the active root→leaf path only; paging cursors are `"<depth>:<node_id>"` tokens over that path. Each message carries `node_id`, `parent_version_id`, `sibling_index`/`sibling_count`, and preview-only `siblings` entries for the branch switcher.

### Message versions

- `GET /api/chats/{chat_id}/messages/{message_id}/versions` — list a slot's versions (legacy/debug)
- `POST /messages/{message_id}/versions/{version_id}/activate` — compatibility shim over branch switching (prefer `switch-branch`)

### `POST /chats/{chat_id}/stop`

Cancel the in-progress run for a chat. This is the only request that stops generation; disconnecting a stream only detaches that client.

## Tasks — `/api/tasks`

### `PATCH /tasks/{task_id}`

Update a task's status, title, or detail.

**Body:** `{ status?, title?, detail? }`

## Files — `/api/files`

### `POST /api/uploads`

Upload a file. `file` (multipart) and optional `chat_id` form field. Uploads without a `chat_id` go to a temp directory and are moved into the per-chat uploads dir when attached.

### `GET /api/files/list?kind=outputs|uploads&chat_id=...`

List files in a chat's outputs or uploads directory.

### `GET /api/files/chats/{chat_id}/{kind}/{path}`

Serve a chat file (outputs or uploads). Active content (HTML, SVG, JS, XML) is served as `text/plain` with a restrictive CSP.

## Notes — `/api/notes`

CRUD for user notes: `GET`, `GET /{key}`, `POST`, `PATCH /{key}`, `DELETE /{key}`.

## Provider accounts — `/api/providers`

`GET /api/providers/accounts?provider=nim|openrouter` — list named API-key accounts. Each account returns `id`, `provider`, `label`, `set`, `key_hint`, `base_url`, `zdr`, `enabled`, `is_default`, `source` (`stored` or `legacy`), and `model_count`. Environment keys appear as read-only `legacy` accounts when a provider has no stored accounts.

`POST /api/providers/{provider}/accounts` — `{ label?, api_key, base_url?, zdr?, is_default?, enabled? }`. The first account for a provider becomes its default automatically. `zdr` is OpenRouter-only and adds `provider.zdr: true` to requests made with that key.

`PATCH /api/providers/accounts/{account_id}` — update `label`, replace `api_key`, `base_url`, `zdr`, `enabled`, or `is_default`.

`DELETE /api/providers/accounts/{account_id}` — remove a stored account. Models bound to it stay bound (and fail clearly) rather than silently falling back to another key.

`POST /api/providers/accounts/{account_id}/default` — make a stored, enabled account the provider default.

## Model catalog — `/api/models/catalog`

`GET /api/models/catalog` — list all catalog entries with `id`, `provider`, `model_id`, `name`, `enabled`, `is_default`, `source`, `account_id`, `account_label`, `account_missing`, `context_length`.

`POST /api/models/catalog` — `{ provider, model_id, name?, account_id? }` add a model manually (disabled by default).

`POST /api/models/catalog/sync` — fetch each account's model list and upsert it into the catalog. With no body, every configured account is synced; pass `{ "provider": "nim" }`, `{ "provider": "openrouter" }`, or `{ "account_id": "pa_…" }` to narrow it. OpenRouter uses `/models/user` (the key-scoped list) and falls back to `/models` only when unavailable. Discovered models are added disabled, existing enabled/default/account state is preserved, and new models are bound to the account that reported them. Results include per-account `accounts` detail.

`PATCH /api/models/catalog/{catalog_id}/toggle` — `{ enabled: boolean }` enable or disable a model. Disabling the current default picks a new default from the remaining enabled models.

`PATCH /api/models/catalog/{catalog_id}/default` — set the given enabled model as the default (clears the default flag on all others). Only enabled models can be the default.

`PATCH /api/models/catalog/{catalog_id}/account` — `{ account_id }` bind the model to a provider account; an empty string uses the provider default. The account must belong to the model's provider.

`DELETE /api/models/catalog/{catalog_id}` — remove a catalog entry.

## Custom models — `/api/models/custom`

`GET`, `POST { name, model_id }`, `DELETE /{model_id:path}`.

## Settings — `/api/settings`

### `GET /api/settings`

Snapshot: provider, providers (with their `accounts`), provider_accounts, models (full catalog with enabled/default/account flags), default_model, keys, user name, temperature, custom instructions, custom model ID, custom models, openrouter_routing (`order`, `only`, `ignore`, `allow_fallbacks`), sandbox status, paths, searxng URL, auth_required.

### `PUT /api/settings`

Update provider, user name, temperature, custom instructions, custom model ID, legacy API keys (written through to the provider's default account), and OpenRouter provider routing (`openrouter_provider_order`, `openrouter_provider_only`, `openrouter_provider_ignore`, `openrouter_allow_fallbacks`). The allowlist and blocklist are mutually exclusive; an empty string clears a list.

### `POST /api/settings/test`

Test a provider connection (hits `GET /models` on the provider base URL, using a catalog model for that provider). Pass `account_id` to test a specific key; otherwise the provider default is used.

### `GET /api/settings/openrouter/providers?account_id=...`

List the upstream providers OpenRouter can route to. Returns `{ ok, providers: [{ slug, name, headquarters }] }`; uses the given account or the default OpenRouter key (or works through a compatible proxy).

## Health — `/api/health`

Returns `{ ok, searxng, sandbox, version }`. The sandbox field reports availability and mode (`dedicated user ...` or `current user (development mode)`).

## Models — `/api/models`

Lists catalog entries with `id`, `provider`, `model_id`, `name`, `enabled`, `is_default`, `source`.

## SSE event types

| Event | Meaning |
|-------|---------|
| `user_message` | User message created; stream starting |
| `meta` | Provider/model/version info for the assistant message |
| `snapshot` | Full current answer/tool state for a reattaching client |
| `delta` | Assistant text delta |
| `reasoning` | Reasoning delta |
| `tool_call` | Model is calling a tool |
| `tool_result` | Tool result returned |
| `retry` | Provider retry in progress (backoff/wait) |
| `title` | Chat title generated (first turn) |
| `done` | Turn complete (`status` is `complete`, `error`, or `interrupted`) |
| `error` | Fatal error |
| `ping` | Keep-alive comment line (`: ping`), not a JSON event |
