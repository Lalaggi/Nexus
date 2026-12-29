# Configuration

All Nexus settings use the `ASSISTANT_` prefix and are read from `.env` (or the environment). Copy `.env.example` to `.env` and fill in what you use. All settings are optional except at least one provider key. Available models are managed in the model catalog (database-backed) rather than environment variables; Nemotron 3.5 Super VL is seeded as enabled + default on NIM and enabled on OpenRouter.

Settings are loaded by [`src/nexus/config.py`](../src/nexus/config.py) using pydantic-settings.

## Provider

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_PROVIDER` | `auto` | `auto` (prefer NIM, then OpenRouter), `nim`, or `openrouter` |
| `ASSISTANT_NVIDIA_API_KEY` | empty | Fallback NIM API key. Also honored via `NVIDIA_API_KEY` / `NIM_API_KEY` env vars |
| `ASSISTANT_OPENROUTER_API_KEY` | empty | Fallback OpenRouter API key. Also honored via `OPENROUTER_API_KEY` env var |
| `ASSISTANT_NIM_BASE_URL` | empty | Endpoint override (proxies, self-hosted NIM, local test servers) |
| `ASSISTANT_OPENROUTER_BASE_URL` | empty | Endpoint override |

### Provider accounts (multiple API keys)

Each provider can have any number of named **accounts** (API keys/connections), managed in
**Settings → Provider**. Accounts are stored in the `provider_accounts` table with the key
encrypted at rest. Each account can have its own label, base URL, enabled state, default flag, and
(for OpenRouter) a **Require ZDR** flag that adds `provider.zdr: true` to requests made with that
key.

This is the recommended way to separate confidential and non-confidential traffic. For example:

- a confidential OpenRouter workspace key with ZDR enforced, set as the provider default; and
- a second, non-ZDR OpenRouter key used only for models that reject ZDR (such as a Muse Spark
  contributor model).

Models are bound to an account in the catalog. An empty binding means “use the provider's
default account”; a non-empty binding pins that model to that exact key. A model bound to a
disabled or deleted account fails with a clear error instead of silently falling back to another
key, so deleting a ZDR account cannot move confidential traffic to a non-ZDR account.

Environment keys remain supported as a fallback. If a provider has no stored accounts, the
`ASSISTANT_*_API_KEY`/`NVIDIA_API_KEY`/`OPENROUTER_API_KEY` value appears as a read-only
“from environment” account. On first start, an old `nim_api_key`/`openrouter_api_key` database
setting is migrated into a real default account automatically.

## Server

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_HOST` | `127.0.0.1` | Bind address. Use `0.0.0.0` for LAN/Tailscale access (requires password + HTTPS) |
| `ASSISTANT_PORT` | `8848` | HTTP port |
| `ASSISTANT_PASSWORD` | empty | Optional login. Leave empty for loopback-only, no-login setup |
| `ASSISTANT_COOKIE_SECURE` | `false` | Set to `true` when serving over HTTPS through a reverse proxy |
| `ASSISTANT_CORS_ORIGINS` | `*` | Comma-separated origins allowed to call the API |

## Database & encryption

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_HOME` | `/home/nexus` | Home directory for uploads/outputs/workspaces |
| `ASSISTANT_DATA_DIR` | `./data` | Directory for `nexus.db` |
| `ASSISTANT_ENCRYPTION_KEY` | empty | Fernet key or passphrase. Leave empty to generate a key at `~/.config/nexus/secret.key` |
| `ASSISTANT_SECRET_KEY_FILE` | `~/.config/nexus/secret.key` | Location of the generated encryption key |

Sensitive chat content, notes, tasks, upload metadata, and stored API keys are encrypted at rest with Fernet (AES-128-CBC + HMAC). **Back up the encryption key**: without it, the encrypted database cannot be recovered.

`data/`, `*.db`, `.env`, and key files are gitignored.

## Files & sandbox

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_SANDBOX_ACCOUNT` | `sandbox` | Dedicated host account |
| `ASSISTANT_SANDBOX_IMAGE` | `localhost/nexus-code-sandbox:latest` | Podman image name |
| `ASSISTANT_SANDBOX_PODMAN_WRAPPER` | `/usr/local/bin/nexus-sandbox-podman` | Root-owned Podman wrapper |
| `ASSISTANT_SANDBOX_MEMORY` | `768m` | Container memory limit |
| `ASSISTANT_SANDBOX_CPUS` | `1.0` | Container CPU limit |
| `ASSISTANT_SANDBOX_TIMEOUT` | `90` | Per-call command timeout (seconds) |
| `ASSISTANT_SANDBOX_NETWORK` | `true` | Allow public internet in containers |
| `ASSISTANT_SANDBOX_DNS` | `1.1.1.1,9.9.9.9` | Resolvers used in containers |

### Headless browser (`browser_*` tools)

The browser runs in its own long-lived container (`browser/Containerfile`, built by `./scripts/build-browser.sh`), separate from the code sandbox. All of these are off/optional until `ASSISTANT_BROWSER_ENABLED=true`.

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_BROWSER_ENABLED` | `false` | Register `browser_*` tools and allow the container to start |
| `ASSISTANT_BROWSER_IMAGE` | `localhost/nexus-browser:latest` | Browser Podman image name |
| `ASSISTANT_BROWSER_STORAGE_ROOT` | `~/.local/share/nexus-browser-containers/storage` | Browser container's **own** Podman storage, separate from the code sandbox's (`~` = sandbox account's home in dedicated mode, yours in development mode) |
| `ASSISTANT_BROWSER_STORAGE_RUN_ROOT` | `/run/user/<uid>/nexus-browser-containers` | Browser storage runroot (usually unnecessary) |
| `ASSISTANT_BROWSER_CDP_PORT` | `9223` | **Loopback** host port publishing the container's CDP. Anyone who can reach it owns the browser — never bind it beyond loopback |
| `ASSISTANT_BROWSER_MEMORY` / `ASSISTANT_BROWSER_CPUS` | `2g` / `1.0` | Browser container limits |
| `ASSISTANT_BROWSER_MAX_SESSIONS` | `2` | Concurrent ephemeral browser contexts |
| `ASSISTANT_BROWSER_IDLE_TTL_S` | `1200` | Close idle sessions after this many seconds |
| `ASSISTANT_BROWSER_NAV_TIMEOUT_S` | `30` | Navigation/action timeout ceiling |
| `ASSISTANT_BROWSER_SNAPSHOT_MAX_CHARS` | `12000` | Returned-snapshot character cap |
| `ASSISTANT_BROWSER_BLOCK_PRIVATE_EGRESS` | `true` | Per-request egress guard (private/loopback blocked). Leave on |
| `ASSISTANT_BROWSER_NO_SANDBOX` | `false` | Pass `--no-sandbox` to Chromium in its container. Needed only where the kernel forbids nested unprivileged user namespaces (Chromium otherwise dies in its zygote); the container remains the isolation boundary |

## Search

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_SEARXNG_URL` | `http://127.0.0.1:8888` | Local SearXNG instance |

## Model behavior

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_TEMPERATURE` | `0.6` | Sampling temperature (0–1.5 in the UI) |
| `ASSISTANT_MAX_TOKENS` | `8192` | Max completion tokens per turn |
| `ASSISTANT_MAX_TOOL_STEPS` | `50` | Max tool-calling steps per turn |
| `ASSISTANT_OUTPUT_LIMIT_CONTINUATIONS` | `2` | How many times to continue after a provider stops at its output cap (`finish_reason: "length"`); set to `0` to disable continuation |
| `ASSISTANT_MAX_TOOL_OUTPUT_CHARS` | `80000` | Tool output kept in the live prompt per turn; older results collapse to stubs |
| `ASSISTANT_TOOL_RESULT_KEEP_RECENT` | `3` | Newest tool results kept whole; older ones elided |
| `ASSISTANT_HISTORY_REASONING_CHARS` | `20000` | Reasoning replayed from each earlier assistant turn |
| `ASSISTANT_HISTORY_TOOL_OUTPUT_CHARS` | `20000` | Tool output replayed from each earlier tool call |

## OpenRouter provider routing

OpenRouter routes each request to one of several upstream providers. These settings let you prefer
or block specific providers. They are stored in the encrypted `settings` table and managed in
**Settings → Provider → OpenRouter provider routing**. Account-level options (notably **Require
ZDR**) are merged on top of these defaults for requests made with that account.

| Setting | Notes |
|---------|-------|
| Allow only these providers | Comma-separated provider slugs (e.g. `anthropic, openai`). Sent as OpenRouter's `provider.only`. |
| Block these providers | Comma-separated provider slugs. Sent as `provider.ignore`. Mutually exclusive with the allowlist. |
| Preferred order | Optional ordered list. Sent as `provider.order`; OpenRouter tries these providers first. |
| Allow fallbacks | When off, sends `provider.allow_fallbacks: false` so OpenRouter will not fall back to another provider. |

Use **Load provider list** in the UI to fetch the current provider slugs from OpenRouter's
`/providers` endpoint. Leave both lists empty to let OpenRouter choose automatically.

## Provider and model selection

The model catalog pairs every model with the provider that serves it and, optionally, the account
that should serve it. NIM and OpenRouter use different ids for the same model, so Nexus always
resolves the provider and model together:

- The **default model** in Settings → Models supplies both the provider and the model id.
- A model's **account binding** selects its API key. Empty means the provider's default account.
  This is what keeps a confidential model on a ZDR key while another model uses a non-ZDR key.
- If a request names a model that belongs to a different provider (for example a chat saved before
  the default changed), Nexus uses the requested provider's default model instead of sending the
  foreign id, which providers reject with `HTTP 400`.
- A missing or `auto` provider is inferred from the selected model's catalog entry.
- Model sync runs once per account. OpenRouter's `/models/user` endpoint reports only the models
  that key can use, so newly discovered models are bound to the account that reported them.

Existing conversations are repaired on their next turn, so no manual cleanup is needed.

## Provider retry policy

Rate limits and temporary outages back off with jitter; a provider `Retry-After` hint can raise each wait, capped at `retry_after_max`. Timed-out attempts get a smaller budget because each one already waited minutes.

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_RETRY_MAX_ATTEMPTS` | `10` | Max attempts per request |
| `ASSISTANT_RETRY_BASE_DELAY` | `2.0` | Base delay in seconds |
| `ASSISTANT_RETRY_MAX_DELAY` | `10.0` | Max delay per gap |
| `ASSISTANT_RETRY_AFTER_MAX` | `900.0` | Max provider-requested delay (seconds) |
| `ASSISTANT_RETRY_JITTER` | `0.2` | Multiplicative jitter (±) |
| `ASSISTANT_RETRY_TIMEOUT_ATTEMPTS` | `3` | Timeout budget for timed-out attempts |

## Native visual reading

Images and PDF pages opened with `read_file` are sent to vision-capable models as image parts. Set `VISION_ENABLED=false` for text-only.

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_VISION_ENABLED` | `true` | Send images/PDFs as native visual content |
| `ASSISTANT_VISION_MAX_PAGES` | `4` | Max PDF pages rendered |
| `ASSISTANT_VISION_MAX_DIMENSION` | `1600` | Max image dimension |
| `ASSISTANT_VISION_MAX_TOTAL_MB` | `6` | Total image payload budget (MB) |
| `ASSISTANT_VISION_MAX_FILE_MB` | `100` | Max single file size (MB) |
| `ASSISTANT_VISION_MAX_IMAGES_PER_TURN` | `8` | Max images per turn |

## Names

| Variable | Default | Notes |
|----------|---------|-------|
| `ASSISTANT_USER_NAME` | `Ellie` | Name used in the system prompt |
| `ASSISTANT_ASSISTANT_NAME` | `Nexus` | Assistant name used in the system prompt |
| `ASSISTANT_ASSISTANT_EMAIL` | blank | Assistant's email address, shown in the Email system-prompt section when set. The address discovered by **Email → Test connection** takes precedence. |
| `ASSISTANT_GITLAB_ACCOUNT` | blank | GitLab account name, shown in the Identity system-prompt section when set |
| `ASSISTANT_GITHUB_ACCOUNT` | blank | GitHub account name, shown in the Identity system-prompt section when set |

## Integrations — Email

Nexus can read mail from its own inbox and reply to existing threads. Credentials are stored
encrypted in the database (never in `.env`) and are managed through **Settings → Integrations → Email**.

| Setting | Notes |
|---------|-------|
| OpenEmail app password | Mailbox-scoped app password (`oemp_…`) with send scope. Write-only in the UI; only a hint is shown back. |
| Mailbox ID | Optional for a mailbox app password; **Test connection** discovers it via `whoami`. Required for an account API key (`oek_…`). |
| Reply signature | Optional text appended to replies. |

Email is **read and reply only**: Nexus cannot start a new thread or write to an arbitrary address.
The recipient is always derived by OpenEmail from the conversation being answered, and replies send
immediately. OpenEmail parses message bodies; each message carries its junk verdict and SPF/DKIM/DMARC
results, and Nexus never auto-replies to a message flagged as junk.

OpenEmail accounts start in a sandbox that can only send to verified recipients. Replies to arbitrary
inbound senders fail with `recipient_not_verified` until production access is approved at
`app.open.email/billing/production-access`.

These values live in the encrypted `settings` table in `nexus.db` (at-rest Fernet encryption), are shared
across all chats, and are never committed because `data/` and `*.db` are gitignored.
