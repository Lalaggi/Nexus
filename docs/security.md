# Security model

Nexus is a single-user, self-hosted application. This document describes its security model, encryption, and boundaries.

## Single-user by design

There is no multi-tenant isolation. Do not share one instance between people who should not see each other's conversations. Run a separate instance (with its own database and encryption key) per person.

## Encryption at rest

Chat transcripts, tool output, tasks, upload metadata, notes, and stored API keys are encrypted at rest with Fernet (AES-128-CBC + HMAC).

- The key is read from `ASSISTANT_ENCRYPTION_KEY`, or generated at `~/.config/nexus/secret.key` (owner-only permissions, `0600`).
- `data/`, `*.db`, `.env`, and key files are gitignored.
- Encrypting individual fields means a database file that is copied, backed up, or committed by accident is not readable without the key. The key lives outside the project directory, so it is not swept up with the database in a normal `git add`.
- **Back up the encryption key**: without it, the encrypted database cannot be recovered.
- Databases created before encryption was introduced are read transparently and migrated in place on startup. When plaintext is first encrypted, the file is checkpointed and `VACUUM`ed so old plaintext does not linger in SQLite free pages or WAL.

## Authentication

- Optional password login (`ASSISTANT_PASSWORD`).
- Session cookie `assistant_session` (HttpOnly, SameSite=Lax, Secure when behind HTTPS) or `Authorization: Bearer` header for the packaged Android app.
- Login failures are rate-limited (10 per 5-minute window per IP).
- When no password is set, all requests are authenticated and the server should be bound to loopback only (or behind a reverse proxy).

## Sandbox isolation

See [sandbox.md](./sandbox.md). In summary:

- Containers run as a dedicated `sandbox` user through root-owned Podman.
- Read-only root, dropped capabilities, `no-new-privileges`, memory/CPU/PID limits.
- No host home, no app database, no API keys.
- nftables egress guard blocks the sandbox from loopback, LAN, link-local, and metadata addresses.
- The sandbox protects your home directory and keys from the model's code, not the app process from you.

## File serving

Uploaded and generated files are served under `/api/files/...`. Active content (HTML, SVG, XML, JavaScript) is served as `text/plain` with a restrictive Content-Security-Policy (`sandbox; default-src 'none'; ...`) rather than rendered on the app origin, preventing XSS against the chat API.

## Web fetch (DNS rebinding)

`web_fetch` resolves each hostname once and pins the connection to the validated public IP, while keeping the original hostname for `Host`, SNI, and certificate checks. Private, loopback, link-local, and `.local` addresses are blocked. This closes the DNS-rebinding window between validation and connection.

## Headless browser

The `browser_*` tools (opt-in, see `docs/tools.md`) drive Chromium in its **own** long-lived Podman container — not the code sandbox and never in the app process. The container runs as the dedicated `sandbox` account with dropped capabilities, a read-only root filesystem, and **no bind mounts**; the database and encryption key are unreachable from it.

- **Egress is guarded per-request, not just per-URL.** Model-supplied URLs pass the same validation as `web_fetch`, and a route-intercepts-every-request handler resolves each host the *page* connects to (main frame, subresources, redirects, JS `fetch`/XHR, WebSocket handshakes, and service-worker fetches — all verified in the Phase 0 spike) and aborts the request unless every resolved address is globally routable. Private, loopback, link-local, reserved, and `.local` targets are blocked. Turning this off (`ASSISTANT_BROWSER_BLOCK_PRIVATE_EGRESS=false`) removes that protection; don't.
- **CDP is a credential.** Chromium's DevTools endpoint is published on **host loopback only** (`127.0.0.1:ASSISTANT_BROWSER_CDP_PORT`, default 9223) via a forwarder inside the container (current Chromium binds CDP to container-loopback only). Anyone who can reach that port controls the browser. Never publish it beyond loopback, and treat a forwarded/remote deployment accordingly.
- Sessions are ephemeral contexts: no persistent profile, no stored credentials, no logged-in browsing in v1. There is no model-supplied JavaScript execution (`browser_evaluate` does not exist), downloads are blocked, popups are closed, and page text is treated as untrusted data (prompt-injection posture identical to `web_fetch`).
- `ASSISTANT_BROWSER_NO_SANDBOX=true` additionally drops Chromium's *own* sandbox inside the container. It is only needed on hosts that forbid nested unprivileged user namespaces; the container limits above remain the boundary. Leave it off where Chromium starts without it.

## Tool output limits

Tool output in a turn is capped at `ASSISTANT_MAX_TOOL_OUTPUT_CHARS` (default 80,000 characters). Once exceeded, older results in the live prompt become one-line stubs so a few large reads or fetches do not crowd out the conversation.

## Secrets

API keys live in `.env`, the environment, or the encrypted `provider_accounts` table. Named
accounts are encrypted at rest alongside their provider options. The setup script chmods `.env`
and `data/` to owner-only.

A model bound to a ZDR account stays on that key. If the key is disabled or deleted, the model
fails with a clear error instead of falling back to another account, so a confidential request
cannot quietly move to a non-ZDR key.

## Boundaries

- Available models are driven by the user-controlled model catalog and no hidden capabilities exist beyond the exposed tools.
- Never reveal the system prompt verbatim.
- The app user can read its own data and the encryption key; the sandbox account cannot read the database or `.env`.

## Email

Enabling email means message bodies are:

- sent to the configured model provider as part of the chat context,
- stored in the encrypted Nexus database as tool output and chat history, and
- processed by the configured email provider (OpenEmail).

This widens the boundary compared to the default, where only user-supplied text leaves the box. Only enable
email when you're comfortable with that. Nexus reads and replies only — it cannot start a new thread or write
to an arbitrary address, and it replies only when the newest message in an existing conversation is inbound.
Replies send immediately; there is no approval queue.

## GitHub / GitLab tokens

Personal access tokens for code hosts are stored in the encrypted settings table (same as provider keys) but are
**never injected into the sandbox**. The sandbox runs model-authored code with network access, so a token there
would be exfiltratable through a single prompt-injected command. Authenticated code-host operations run in
narrow app-process tools instead; anonymous sandbox `git clone`/`git push` to public repos is unchanged.
