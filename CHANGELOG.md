# Changelog

All notable changes to Nexus are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/), and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- **Omnimodal reading via OpenRouter:** `read_file` and user attachments now compare the file's MIME type against the model's listed `input_modalities` (from OpenRouter's model metadata) and attach audio (`input_audio`), video (`video_url`), and PDF (`file`) content natively in OpenRouter's global format, which OpenRouter converts per upstream host. Models without the listed modality get a clear sandbox/transcription hint instead of a generic "binary data" refusal. Per-file and per-turn media payload caps (`ASSISTANT_MEDIA_MAX_FILE_MB`, `ASSISTANT_MEDIA_MAX_TOTAL_MB`, `ASSISTANT_MEDIA_MAX_ITEMS_PER_TURN`) bound the request size. The system prompt advertises audio/video reading only when the resolved model lists that modality on OpenRouter (images/PDFs stay permanent), so capable models use `read_file` instead of dissecting media with Python.
- **Reversible sandbox host setup:** `scripts/setup-sandbox-user.sh` records every artifact it creates in `/var/lib/nexus-sandbox/manifest`, supports `--dry-run` (no root, no changes) and `--adopt-existing`, and no longer installs the host nftables guard by default (pass `--with-firewall` to opt in). New `scripts/teardown-sandbox-user.sh` removes exactly the recorded artifacts — dry-run unless `--yes`, data kept unless `--purge-data` — and refuses to touch pre-existing users/files it did not create.
- **Background-safe runs:** assistant turns now belong to the backend instead of the HTTP request. Locking the phone, backgrounding the Android app, closing the tab, or losing the network only detaches the client; generation continues and the UI reattaches when it returns.
- Run replay API: `GET /api/chats/{chat_id}/runs/{message_id}/stream?after=<seq>` replays logged events and then follows live ones. A zero or stale cursor returns a `snapshot` with the full current answer, reasoning, tool timeline, duration, and version info. `GET /api/chats/{chat_id}` now includes `active_run` (`message_id`, `seq`, `status`) so a reload can reattach.
- Progress is saved every couple of seconds and at tool boundaries while a turn streams. The active version is marked `streaming` until the final status (`complete`, `error`, or `interrupted`), and orphaned `streaming` versions become `interrupted` on startup so a backend restart leaves a coherent, continuable reply.
- Frontend reconnect: the app listens for `visibilitychange`, `online`, Capacitor `appStateChange`, and `resume`, refetches the chat tail, and reattaches with its last sequence number. A dropped stream shows **Reconnecting…** instead of failing the message with `_No response._`.
- Interrupted replies show a banner with **Continue** in `MessageView`.
- Tests: `tests/test_runs.py` plus route coverage for `active_run`, replay, disconnect-not-cancel, and registry-backed streaming.
- **Provider accounts (multiple API keys):** each provider can now hold several named keys, each with its own label, base URL, enabled/default state, and optional OpenRouter **Require ZDR** flag. Catalog models can be bound to a specific account (empty = provider default), so a confidential ZDR workspace key and a separate non-ZDR key for models like Muse Spark 1.3 Contributor never get mixed. Models bound to a disabled or deleted account fail with a clear error instead of silently falling back to another key. Existing single-key settings migrate into a default account automatically, and environment keys still work as read-only fallback accounts.
- Per-account model sync: OpenRouter's key-scoped `/models/user` list is preferred, discovered models are bound to the key that reported them, and sync never removes models while an account sync failed. Provider metadata (context length, modalities, supported parameters) is stored with each catalog entry.
- API: `GET/POST/PATCH/DELETE /api/providers/...` account endpoints, `PATCH /api/models/catalog/{id}/account`, and per-account options on model sync and connection tests.
- OpenRouter provider routing: prefer, allowlist, or block upstream providers (and control fallbacks) per request from **Settings → Provider**. The UI can load OpenRouter's current provider list; choices are stored in the encrypted settings table and sent as OpenRouter's `provider` request object.
- LaTeX maths rendering in chat and file previews via KaTeX (`remark-math` + `rehype-katex`): `$…$` inline, `$$…$$` display, plus automatic normalisation of the `\(…\)` / `\[…\]` delimiters many models emit. Code fences and inline code are left untouched, and prose dollar amounts such as `$5 and $10` stay text. Display equations scroll horizontally on narrow screens.
- Model catalog (`model_catalog` table) so any model on NVIDIA NIM or OpenRouter can be used; Nemotron 3.5 Super VL seeded as enabled + default on NIM and enabled on OpenRouter.
- `GET /api/models/catalog`, `POST /api/models/catalog/sync` (NVIDIA NIM and OpenRouter `/models`), `PATCH /api/models/catalog/{id}/toggle`, `PATCH /api/models/catalog/{id}/default`, `DELETE /api/models/catalog/{id}`.
- `GET /api/settings` returns the full catalog plus `default_model`; `POST /api/settings/test` uses the provider's default enabled model.
- Mid-conversation model switching: `POST /chats/{id}/regenerate` and `POST /messages` accept `model`/`provider` override; the picker keys models by `provider:model_id` so NIM and OpenRouter copies of the same model are separate entries; per-message model/provider is persisted and shown in message captions; quota failures (`code: "quota"`) are classified on the SSE `error` event.
- `POST /chats/{id}/messages/{message_id}/continue` — continue a reply that hit the provider's output token limit.
- Output-token-limit continuation: when a provider stops at `finish_reason: "length"`, the partial answer is kept, truncated tool calls are dropped, and an opencode-style continuation message is injected (up to `output_limit_continuations`, default 2); `done` carries `truncated`, `continuations`, `finish_reason`; truncated messages show a badge and Continue button.
- System prompt now guides the model to use KaTeX (`$…$` for inline maths, `$$…$$` for display), never wrap maths in backtick code blocks, and write literal pricing as `\$` outside math spans so dollars render as plain `$` instead of being swallowed into equations.
- **Tree branching for edits and regeneration:** conversations are now stored as a tree of version nodes (`parent_version_id`, `depth`, `chats.active_leaf_version_id`); the visible transcript and model context are exactly the active root→leaf path. Editing any of your messages inline rewinds to that point, creates a sibling branch, and regenerates the reply (side effects like tasks, files, sandbox and email actions are not undone). Regenerate is leaf-only, assistant replies can't be edited, and a `< n/m >` branch switcher (with source/model/preview menu) jumps between branches at any level, landing where you left each subtree. Every generation uses the composer-selected model; regenerates/edits no longer re-point the chat's stored model. Legacy databases are backfilled once on startup. Tests: `tests/test_tree_branching.py` plus updated version/route suites.

### Changed
- Inline message editor no longer shows the rewind-count and tool side-effect notices; sending an edit still rewinds to that message on a new branch.
- **Provider-native reasoning continuation:** reasoning is now captured and replayed the way each model family requires instead of as one flattened text blob. Each streamed step's scalar reasoning field (`reasoning_content`/`reasoning`/`reasoning_text`) and structured `reasoning_details` (OpenRouter `reasoning.text`/`reasoning.summary`/`reasoning.encrypted`, incl. Claude signatures and opaque encrypted blobs) are stored verbatim per step (new encrypted `reasoning_steps` column) and echoed on the same assistant message as their tool calls — intra-turn and on later turns — with original tool-call ids and step grouping preserved. Native details replay only to the provider/model that produced them; a DeepSeek target reconstructs `reasoning_content` from readable text, and any other model switch falls back to the previous labelled-text digest. This fixes DeepSeek thinking+tools 400s, Claude signed-thinking tool loops, and silent reasoning loss on encrypted-only models (GPT, Muse, Gemini signatures). Detail accumulation and replay gating follow OpenCode's OpenAI Chat protocol/session handling and LibreChat's DeepSeek/Google replay (both MIT). Tests: `tests/test_reasoning_replay.py`. Pre-existing conversations keep the legacy replay.
- Message editing moved from the composer (last user message only, always via a separate regenerate call) to an inline editor on any user message that resubmits in place as a new branch; the retired `PATCH /messages/{id}`, `POST …/versions` create, and `DELETE /messages/{id}/after` endpoints are gone. Chat history paging now cursors over the active branch path instead of `(seq, id)`, and inactive branches' contents are no longer decrypted or sent on chat load.
- **Email moved from Zurchin to OpenEmail.** `src/nexus/integrations/openemail.py` uses OpenEmail's REST API: conversation threads, server-parsed message bodies, junk and SPF/DKIM/DMARC verdicts, per-recipient delivery results, and server-derived thread replies with `X-Delivery-Id` idempotency. Settings now take an OpenEmail mailbox app password (`oemp_…`); the mailbox id is optional and discovered by **Test connection**. `email_read` gained an optional `folder` so threads in spam or trash can be read.
- **Email replies send immediately.** The draft/approval workflow and `email_reply_mode` setting are gone; `email_reply` drops the `message_id` parameter and always answers the newest inbound message in a thread. The reply-only containment boundary is unchanged: OpenEmail derives the recipient, and Nexus still refuses threads with no inbound message and messages flagged as junk.
- Long conversations open on the newest 24 messages. Older messages load as you scroll up, and the chat renders only the messages near the viewport.
- `providers.py` is now a declarative provider registry with named accounts instead of two global key settings. Provider/model resolution can never pair a model with the wrong provider or silently swap API keys; requests use the model's bound account or the provider default.
- `resolve_provider` now takes an explicit provider + API model id; the hardcoded Nemotron registry (`CuratedModel`/`MODELS`) is removed.
- Chats persist both `model` and `provider`; composer dropdown shows only enabled models.
- Settings panel now manages the model catalog (search, enable, default star) instead of a single curated model.
- Android launch splash now uses the full app icon (rounded panel + N mark) at a comfortable size through the Android 12 splash API; legacy splash images were regenerated on the branded gradient.
- Responsive header/sidebar chrome: one filled/unfilled sidebar toggle icon, a single new-chat action per layout, the Nexus logo in the collapsed desktop topbar, and logo-as-home behavior. Removed the duplicated topbar search button, the topbar message-count subtitle, and the composer hint line.
- Sidebar collapse now animates its layout width alongside the slide, using a fixed-width inner panel so its contents are not squeezed. The tasks/files sheet gets a matching closing animation.
- Mobile composer now inserts a newline on Return instead of sending, so Gboard and other Android IMEs can write multi-line messages. Sending on touch-first devices happens only through the send button (which shows `enterKeyHint="enter"`); desktop keeps Enter-to-send with Shift+Enter for newlines. Touchscreen laptops that still have a fine pointer keep the desktop behaviour.

### Fixed
- OpenRouter "All providers have been ignored" / workspace-guardrail failures on models with few endpoints (e.g. Muse Ember: Meta blacklisted + Google Vertex behind Safety Retention) are retried once without the sticky `session_id`; privacy constraints (`zdr`/`only`/`ignore`) are never stripped, so a genuinely ineligible provider set still surfaces the same error instead of silently routing around your settings. When the failed request carried audio/video/file input, the error now also explains that modality support varies per endpoint (the model-level list is the union across providers), so the eligible endpoints under your guardrails may simply not accept that input.
- Sandbox `pip install` no longer fails with `No space left on device` while `/workspace` has space: per-call `TMPDIR` now lives on the writable workspace bind mount (`/workspace/.tmp/run-…`, cleaned up after the call) instead of the 256 MB RAM-backed `/tmp` tmpfs, which pip/tempfile previously exhausted unpacking large wheels. `/tmp` size is configurable (`ASSISTANT_SANDBOX_TMPFS_SIZE`); `/proc/mounts`-style recon patterns are blocked (the old regex's word boundary silently never matched before `/`); and sandbox status now reports `partial`/`development` isolation with a warning instead of silently falling back to host-filesystem storage.
- Signed/encrypted reasoning no longer replays blindly across OpenRouter upstream hosts behind one slug (e.g. Muse Ember served by Google Vertex one turn and Meta the next): the actual upstream host is recorded per reasoning step, opaque details replay natively only when routing pins that host, portable reasoning replays across same-family models, and a reasoning-worded HTTP 400 is retried once with opaque details stripped instead of poisoning every later turn. Chats whose model demonstrably uses encrypted/signed reasoning (detected from captured steps — OpenRouter's catalog has no such flag) also send `session_id=chat_id` for sticky routing to the origin host; open-reasoning models send none and keep default price/speed provider mixing.
- A truncated model tool call no longer poisons the rest of the turn. Malformed tool-call arguments are replaced with `{}` in the replayed history (the tool result still reports the JSON error so the model can self-correct), and the provider client retries exactly once with sanitized arguments when an HTTP 400 answers a history known to contain unparseable arguments — other 400s stay terminal. Provider failures now also preserve OpenRouter's `error.metadata.raw` upstream reason on the error event and log a warning with the chat, status, and provider/account, instead of reducing every upstream failure to "Provider returned error" with nothing in the journal.
- Stopping a reply from the Android app now actually cancels the turn. The stop request used a bare relative URL, so it went to the WebView's `localhost` origin instead of the configured Nexus server; the backend-owned run kept generating and reconnected clients saw it continue. All stop calls now go through the authenticated, server-aware API helper, and a failed stop resumes the stream instead of pretending the turn ended. Adding or removing a custom model now reports failures instead of silently doing nothing.
- Choosing a model whose provider or bound account has no usable key no longer fails silently. The composer only offers enabled models backed by an enabled provider/account and falls back to a usable default instead of an unusable catalog default. A hard API error (for example `400 No API key configured for OpenRouter`) is now shown inline on the reply and stops immediately, instead of being retried as a dropped connection and then leaving an empty bubble. Catalog entries left enabled after their provider's last key was removed are now automatically disabled (on startup and when settings load or an account changes), so the locked toggle shows the real "off" state instead of an enabled model that cannot be switched off.
- Continuing after a stop, a manual **Continue**, or a tool-budget handoff no longer makes the model restart the task. `build_context` now replays each earlier turn's reasoning, tool calls, and tool results (including a readable fallback for older rows that only have the UI summary), and the persisted goal/task list is included in the system prompt. The tool-budget handoff prompt also asks for an explicit done/remaining/next-step answer instead of a vague promise, so the next turn continues instead of duplicating searches, file reads, and commands.
- Existing databases now upgrade in place instead of failing at startup with `sqlite3.OperationalError: no such column: account_id`. The new `_migrate_schema` step adds `model_catalog.account_id`, `metadata_json`, and `context_length` first, then creates the account index. Column-dependent indexes no longer live in the initial `SCHEMA` script, which runs before migrations on old databases.
- Chat replies no longer send a model id to the wrong provider (e.g. the seeded NIM Nemotron slug to OpenRouter, which failed with `HTTP 400: … is not a valid model ID`). Provider and model are now resolved as one consistent pair: a mismatched model is replaced with the selected provider's default, and new chats store the catalog default pair instead of a hardcoded NIM fallback.
- Sidebar collapse on desktop snapped the main content instead of animating.
- Tasks/files panel disappeared instantly when closed instead of sliding out.
- Chat auto-scrolling no longer fights manual scrolling: the thread follows new output only while you are at (or near) the bottom, and a floating "Jump to latest" pill appears when you scroll up. Late-loading images and layout changes keep the view pinned when you are reading the newest message.
- Attachments with colliding filenames (clipboard screenshots are all `image.png`) are now given a unique name when moved into a chat, so a later upload can no longer overwrite an earlier image.

### Removed
- Hardcoded curated model registry in `providers.py`.
- Duplicate topbar search and new-chat buttons, the topbar message-count subtitle, and the composer "Enter to send" hint.
- Zurchin email client (`src/nexus/integrations/zurchin.py`), the `email_reply_mode` setting, the `GET /api/settings/email/inboxes` endpoint, and the approval UI for email drafts.

## [0.1.0] — 2026-11-20

Current release. Highlights:

### Added
- **Message editing & regeneration with version history** — every edit or regenerate appends a new version to a message instead of overwriting it. The user can switch between versions with a `VersionSwitcher` UI component. New database tables `message_versions` and the `messages.active_version_id` column, with automatic migration for pre-existing databases. Endpoints: `GET /chats/{id}/messages/{id}/versions`, `POST .../versions`, `POST .../versions/{id}/activate`.
- **429 retry & rate-limit handling** — `src/nexus/retry.py` with jittered exponential backoff, provider `Retry-After` / `retry-after-ms` / HTTP-date honoring, terminal classification for auth failures and quota exhaustion, cancellation-interruptible waits, and an SSE `retry` event surfaced in the UI.
- **Native visual reading (images & PDFs)** — `read_file` renders images and PDF pages as native visual content for vision-capable models; PDFs also return their extracted text layer. Powered by `src/nexus/media.py` (pypdfium2 + Pillow) with per-image size budgets and page caps.
- **Custom models** — any OpenAI-compatible model ID routes through OpenRouter; stored per-user in the `custom_models` table.
- **User notes** — durable key/value memory (`note_list/get/set/delete` tools + `/api/notes` endpoints), used in the system prompt.
- **Settings redesign** — collapsible category cards, mobile bottom sheet, App Settings card, provider cards with API keys and test connection.
- **Mobile gestures** — swipe-from-anywhere to open/close the chats sidebar with drag-follow tracking and directional flick threshold.
- **Clipboard** — copy code blocks and messages with a legacy fallback for plain-HTTP LAN origins.
- **File upload refactor** — temp-directory uploads moved into per-chat dirs on attach; legacy file:// links still served.
- **Rebrand** — "Assistant" → "Nexus" across code, UI, and docs.
- **License** — changed to Apache 2.0.

### Changed
- Edit-message flow overhauled to match ChatGPT/DeepSeek/LibreChat style (single atomic version-creation action, no duplicate sibling messages).
- Sidebar positioning switched from `margin-left` to `transform: translateX()` for touch tracking.
- Settings open as a bottom sheet on phones (≤900px) instead of a centered modal.

### Fixed
- Clipboard copy on insecure plain-HTTP LAN origins.
- Sidebar flicks and drag-follow gesture stability.
- Edit-message duplicates and race conditions (editing made a single atomic action).
- User message action buttons positioning and visibility.
- Code block language label showing `hljs`.
- Legacy uploads visibility in the sandbox.

### Removed
- Hover message menu (reverted to Copy+Edit for user messages).

## [0.0.1] — 2026-11 (initial development)

### Added
- Initial commit: self-hosted Assistant with Nemotron 3.5 VL Super.
- Streaming chat, tool use, web search (SearXNG), web fetch, file tools, code sandbox.
- SQLite storage with Fernet at-rest encryption.
- Optional password login, single FastAPI process serving a React UI.
- Edit message, chat title generation, output file serving.
- 0.0.0.0 host binding documentation for remote access.
