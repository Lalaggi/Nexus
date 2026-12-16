# Anonymous (ghost) chat mode plan

**Status:** proposed, not implemented.
**Scope:** a ghost-icon toggle on the new-chat page that starts a chat which
(1) never appears in history, (2) is discarded on page reload / when you
navigate away, and (3) runs without the user-notes and identity systems.
**Recommended approach:** a server-side `ephemeral` flag on the chat row
(Option A below), not a stateless rewrite.

---

## 1. What exists today (why the design looks the way it does)

### 1.1 One chat turn, end to end

1. `App.tsx` `send()` — if there is no active chat, it first `POST /api/chats`
   (`send` in `web/src/App.tsx`), prepends the new chat to the sidebar list,
   and pushes `?c=<chat_id>` into the URL. It then posts the message to
   `/api/chats/{id}/messages`.
2. `routes/chats.py::send_message` creates the user + assistant branch nodes
   in SQLite, registers a backend-owned run (`runs.py`), and SSE-streams it.
   The run survives disconnects: progress is persisted to the DB every ~2s
   and at tool boundaries (`Run._maybe_persist`), and the client reattaches
   with `GET .../runs/{message_id}/stream?after=<seq>`.
3. `agent.run_turn` rebuilds context from the DB path
   (`build_context(db.path_nodes(...))`), reads global settings, builds the
   system prompt, streams from the provider, executes tool calls
   (`tools/base.py::execute`), persists the finished message, and generates
   a chat title on the first turn.
4. Files, uploads, sandbox workspace, and tasks are all scoped per `chat_id`:
   `data/home/useruploads/{chat_id}/`, `outputs/{chat_id}/`,
   `.workspaces/{chat_id}/`, plus `tasks`/`uploads` rows FK'd to the chat.

**Consequence:** everything in Nexus assumes a real, persisted chat row.
Branching/regenerate/edit, reconnect-after-freeze, attachments, tasks, and
file panels all hang off that row. That is the main constraint on "not saved".

### 1.2 Where identity / personalisation enters a turn

All of it is injected in `agent.run_turn` (`src/nexus/agent.py`, the
`system_prompt(...)` call) and in the tool schemas:

| Surface | Source | Injected via |
|---|---|---|
| User notes (read) | `user_notes` table (`db.list_notes`) | `prompt.py` "User notes" section |
| User notes (write) | `note_list/get/set/delete` tools (`tools/notes.py`) | offered to every model call |
| Custom instructions | `settings.custom_instructions` | `prompt.py` "Custom instructions" section |
| User's name | `CONFIG.user_name` (env) | opening line: "You are talking with {user_name}" |
| Agent email identity | `settings.email_*` + `CONFIG.assistant_email` | `prompt.py` "Email (agent-owned…)" section |
| Agent email tools | `email_list/read/reply` (`tools/email.py`) | offered to every model call |
| Agent GitHub/GitLab identity | `CONFIG.github_account` / `gitlab_account` | `prompt.py` "Identity" section |
| UI greeting | `settings.user_name` | `Welcome.tsx` ("Welcome {userName}") |

Notes are the only write-capable item: an ordinary chat can silently add a
note mid-conversation. Anonymous mode must block both reading *and* writing.

Sandbox git is not a concern: the sandbox hard-codes
`GIT_AUTHOR_NAME=Nexus` / `nexus@localhost`, not the GitHub/GitLab accounts.

---

## 2. Threat model — what "anonymous" means here (and doesn't)

Anonymous mode protects against **Nexus's own memory**: the model is not told
your notes, custom instructions, name, or the agent's email/code-host
identities for these turns, nothing new is learned into notes, and the
conversation does not join your history.

It does **not** hide anything from:

- the model provider (NIM/OpenRouter still receive the full prompt and
  attachments — that is how the chat works at all),
- the network/server logs (timestamps, request sizes, as today),
- a backup of `data/` taken *while* the anonymous chat is open (Option A,
  below — the chat exists in the encrypted DB until it is purged).

If "never touch disk, even encrypted" becomes a hard requirement, that is
Option B (§3.2) — a much bigger change. Decide before coding (§8).

---

## 3. Options considered

### 3.1 Option A — ephemeral chat row (recommended)

Add `chats.ephemeral INTEGER NOT NULL DEFAULT 0`. An anonymous chat is a
normal chat with the flag set:

- `list_chats` excludes ephemeral chats → never in the sidebar/history.
- The frontend never writes its id to the URL (`?c=`) or any storage, so a
  reload cannot reopen it — the reloaded page boots to the landing screen.
- The chat is **deleted** (rows + upload/output/workspace dirs) when the
  user navigates away, exits via the ghost button, fires `pagehide`
  (reload/close on web), or when the server next starts (startup sweep —
  any ephemeral chat found at startup is necessarily orphaned, since runs
  don't survive a restart).
- Mode is derived **server-side from the chat row on every turn**, so
  send/regenerate/edit-resend/continue/branch-switch all inherit it with no
  client flag to forget or spoof. The flag is immutable after creation
  (`ChatPatch` has no ephemeral field).

Everything else — streaming, reconnect, branches, attachments, vision,
tasks, files, sandbox — works unchanged, because it already keys off
`chat_id`. This is also why the identity gating lives in `run_turn` reading
the chat row, not in request bodies.

Cost: the transcript exists briefly in the encrypted DB and per-chat dirs
until purge. `secure_delete=ON` is already set, so purged rows don't linger
in freed pages (WAL frames aside).

### 3.2 Option B — stateless, never persisted (rejected for v1)

A new endpoint that takes the whole transcript from the client each turn,
runs with `Run(db=None)` (progress persistence already no-ops without a DB),
and invents a throwaway `chat_id` for tools. Rejected for v1 because:

- `run_turn` is DB-coupled throughout (`build_context` from `path_nodes`,
  `get_message`/`get_message_version`/`sibling_entries` for meta,
  `update_message` at the end) — context would need a second code path.
- Task tools FK to a real chat row; uploads are DB rows + files moved into
  the chat dir by `_prepare_attachments`.
- Branching, regenerate, edit-resend, and reconnect-after-WebView-freeze
  would all have to be reimplemented client-side; losing the freeze/reconnect
  story is a real regression on Android.
- Roughly 3–5× the work of Option A for a guarantee (never-on-disk) that
  still doesn't cover provider-side retention.

Revisit only if Option A's brief on-disk existence is unacceptable.

### 3.3 Client-only hiding (rejected)

Create a normal chat but hide it in the UI. Leaks into history on any other
client, survives reloads via `?c=`, still injects notes/identity, and still
needs a server flag for the prompt/tool gating anyway. Strictly worse than A.

---

## 4. Behaviour spec

### 4.1 Entering and exiting

- **Ghost button** (`Ghost` icon, already in the installed lucide-react) in
  `.topbar-actions` (top-right, alongside Tasks/Files). Visible always; its
  *effect* depends on state:
  - On the landing/new-chat screen: toggles "pending anonymous" for the next
    chat. Draft text and staged attachments are kept either way.
  - In a normal chat: confirms ("Start a new anonymous chat? The current
    chat stays in your history."), then `resetToNew()` + pending-anonymous.
  - In an anonymous chat: the button is active (`is-active` styling, same as
    Tasks) with an "Anonymous — not saved" pill next to the title. Clicking
    it confirms if there are messages ("Discard this anonymous chat? It
    cannot be recovered.") and deletes the chat.
- **No conversion either way.** A normal chat cannot become anonymous (its
  first turn already injected identity and may have written notes), and an
  anonymous chat cannot be "saved" into history (that would break the
  promise the mode makes). Neither button exists in v1.
- **Navigating away discards.** Selecting a saved chat in the sidebar, "New
  chat", or Android back (`resetToNew` via `backHandlerRef`) from an
  anonymous chat deletes it. Sidebar-selection and ghost-exit confirm first
  when messages exist; Android back discards silently (platform convention).
- **Reload/close discards (web).** A `pagehide` listener fires a
  `keepalive` DELETE. Native (`IS_NATIVE`) gets no `pagehide` cleanup —
  `pagehide` can fire when the WebView freezes in the background, which
  would delete a chat the user is about to resume — so native relies on
  exit/navigation + the startup sweep, and orphaned rows stay invisible
  (excluded from `list_chats`) until the server next starts.
- While streaming, `loadChat` is already blocked ("Stop the current response
  first"); ghost-exit during streaming stops + deletes (the DELETE route
  already does `cancel_chat_and_wait` server-side).

### 4.2 What still works inside an anonymous chat

Everything chat-scoped, all of it dying with the chat: web search/fetch,
file write/read/list, sandbox (workspace + outputs deleted on purge),
attachments incl. vision, tasks/goal panel, branch switching,
regenerate/edit-resend/continue, model picker. Title generation is skipped —
the title stays "Anonymous chat" (no extra provider call spent describing a
chat that is about to be deleted, and no title event for the sidebar to eat).

### 4.3 What is disabled (the identity surface from §1.2)

Read **and** write, enforced at three layers (defence in depth):

1. **Prompt** — `system_prompt(..., anonymous=True)` omits the User notes,
   Custom instructions, Email, and Identity sections entirely (not even the
   "no notes yet" variant), drops the `note_*` bullet from the Tools list,
   and replaces "You are talking with {user_name}" with a generic line.
2. **Schemas** — `run_turn` passes an enabled-set to `tools/base.schemas()`
   excluding `note_list/get/set/delete` and `email_list/read/reply`, so the
   model is never offered them.
3. **Execution** — `ToolContext` gains `anonymous: bool`; `execute()` rejects
   blocked tools for anonymous contexts even if a call somehow arrives.
   The blocked set lives in `tools/base.py` as the single source of truth
   (`ANONYMOUS_BLOCKED_TOOLS`), imported by `agent.py` for the schema filter.

`Welcome.tsx` gets an `anonymous` prop: "Anonymous chat" + a line explaining
nothing is saved and the model doesn't have your notes/instructions, instead
of "Welcome {userName}".

---

## 5. Implementation steps

### Phase 1 — backend flag, prompt and tool gating (no UI)

1. `src/nexus/db.py`
   - `SCHEMA`: add `ephemeral INTEGER NOT NULL DEFAULT 0` to `chats`.
   - `_migrate_schema`: add `"ephemeral": "INTEGER NOT NULL DEFAULT 0"` to the
     existing `chats` `_ensure_columns` call (existing DBs get the column,
     defaulting to normal chats).
   - `create_chat(..., ephemeral: bool = False)` inserts the flag; normalize
     `row["ephemeral"] = bool(...)` in `get_chat`/`list_chats` rows.
   - `list_chats`: add `WHERE c.ephemeral = 0`.
   - `list_ephemeral_chat_ids()` helper for the sweep.
2. `src/nexus/routes/chats.py`
   - `ChatCreate.ephemeral: bool = False`; pass through in `create_chat`
     (default title "Anonymous chat" when ephemeral and no title given).
   - Extract the body of `DELETE /chats/{id}` (cancel run → `db.delete_chat`
     → rmtree workspace/outputs/uploads) into `_purge_chat(db, registry,
     chat_id)`; the route and the sweep both call it.
3. `src/nexus/prompt.py` — `system_prompt(..., anonymous: bool = False)` as in
   §4.3. Existing callers/tests unaffected (default preserves today's text).
4. `src/nexus/agent.py` — in `run_turn`, after fetching the chat:
   `anonymous = bool(chat.get("ephemeral"))`. If anonymous: skip the
   `list_notes`/`get_setting` reads and pass empty notes/custom/email/
   github/gitlab; filter `schemas(enabled=...)`; `ToolContext(...,
   anonymous=True)`; skip title generation.
5. `src/nexus/tools/base.py` — `ANONYMOUS_BLOCKED_TOOLS` +
   `ToolContext.anonymous` + rejection in `execute()`.
6. `src/nexus/main.py` — in `lifespan`, after `db.connect()`, purge any
   ephemeral chats (log the count). At startup the run registry is empty, so
   no live chat can be swept by this.

### Phase 2 — frontend

7. `web/src/types.ts` — `Chat.ephemeral?: boolean`.
8. `web/src/App.tsx`
   - State: `anonPending` (pre-chat toggle); effective anonymous =
     `activeChat?.ephemeral ?? anonPending`.
   - Ghost button in `.topbar-actions` + "Anonymous — not saved" pill in
     `.topbar-title`. Behaviour per §4.1.
   - `send()`: creation body gains `ephemeral`; when anonymous, skip the
     sidebar prepend and the `?c=` pushState (push `/` instead so a reload
     lands on the new-chat page). Once created, `activeChat.ephemeral` (also
     echoed back in the `user_message` event's chat) is the source of truth.
   - `discardEphemeralChat(id)` helper (fire-and-forget DELETE via `api()`),
     called from: ghost-exit, `loadChat` when leaving an ephemeral chat,
     `resetToNew` when leaving one. Guard against double-delete
     (`resetToNew` is also reached from `deleteChat`).
   - `pagehide` effect (web only): `keepalive` DELETE for the active
     ephemeral chat — helper in `web/src/api.ts` using `fetch(..., {
     keepalive: true, headers: authHeaders() })` (`sendBeacon` can't set the
     native bearer header; cookie auth covers web).
   - Nothing is written to `localStorage`/`sessionStorage` for anonymous
     state — it lives only in React state and the server-side row.
9. `web/src/components/Welcome.tsx` — `anonymous` prop + copy (§4.3).
10. `web/src/styles.css` — `.anon-pill`; reuse `.icon-btn.is-active` for the
    ghost's active state. Check the mobile topbar (`max-width: 900px`) still
    fits: ghost + tasks + files + new-chat buttons.

### Phase 3 — docs and tracking (per `AGENTS.md` standards)

11. `docs/usage.md` (anonymous mode, incl. the threat-model caveats),
    `docs/architecture.md` (ephemeral flag + purge triggers),
    `README.md` feature bullet, `CHANGELOG.md` Unreleased entry,
    `COMPLETED.md` entry, remove/add `TODO.md` item, one line in
    `AGENTS.md` chat-flow section.

---

## 6. Test plan

Backend (`uv run pytest`), new `tests/test_anonymous_chat.py` following the
ASGI-transport pattern in `tests/test_chats_routes.py`:

- Create with `ephemeral: true` → flag round-trips on `get_chat`; plain
  create defaults to `False`.
- `GET /api/chats` excludes ephemeral chats, includes normal ones.
- Migration: a DB created from the old schema (no column) gains `ephemeral`
  defaulting to 0 via `_migrate_schema`.
- `system_prompt(anonymous=True, notes=[...], custom_instructions="...",
  github_account="...", email_configured=True)` contains none of: the note
  key/value, the custom instructions, the user name, the GitHub handle, the
  email address, or `note_list`. Normal prompt still contains them
  (regression-cover alongside `tests/test_prompt.py`).
- Tool gating: `schemas(enabled=all − ANONYMOUS_BLOCKED_TOOLS)` excludes
  `note_*`/`email_*` but keeps `sandbox`/`web_search`; `execute("note_set",
  ..., ctx)` with `ctx.anonymous` returns `ok=False` and writes nothing;
  same call with a normal ctx succeeds.
- Purge/sweep: create ephemeral + normal chats → run the sweep helper →
  ephemeral row and its per-chat dirs gone, normal chat untouched.
  `DELETE /api/chats/{ephemeral_id}` behaves identically.
- If the existing run harness in `tests/test_harness_hardening.py` /
  `test_agent_context.py` makes it cheap: a mocked-provider turn on an
  ephemeral chat asserts no title event and no `user_notes` read. Otherwise
  the prompt/tool units above cover the gating.

Frontend (no unit tests exist yet — TODO item 6): manual QA matrix —
toggle on landing → send → absent from sidebar, no `?c=` in URL → reload
(web) lands on landing and the row is gone in SQLite → sidebar-select a
saved chat discards it → ghost-exit mid-stream → Android back button →
regenerate/edit/model-switch inside an anonymous chat → upload + download a
file inside one → Tasks panel. Plus `npx tsc --noEmit` and
`npm --prefix web run build`.

---

## 7. Files touched (summary)

| File | Change |
|---|---|
| `src/nexus/db.py` | column + migration, create/list/sweep helpers |
| `src/nexus/routes/chats.py` | `ChatCreate.ephemeral`, `_purge_chat` |
| `src/nexus/main.py` | startup sweep in lifespan |
| `src/nexus/prompt.py` | `anonymous` param, section/tool-list gating |
| `src/nexus/agent.py` | read flag from chat row; skip reads; schema filter; skip title |
| `src/nexus/tools/base.py` | blocked-tool set, `ToolContext.anonymous`, `execute` guard |
| `web/src/App.tsx` | ghost button/pill, send/load/reset/pagehide wiring |
| `web/src/api.ts` | keepalive delete helper |
| `web/src/types.ts`, `Welcome.tsx`, `styles.css` | flag type, anonymous landing, pill style |
| docs + root tracking files | usage/architecture/README/CHANGELOG/COMPLETED/TODO/AGENTS |

---

## 8. Decisions needed before coding

1. **On-disk existence (Option A vs B).** Recommended: A (encrypted row,
   deleted on exit/reload/startup). B only if "never persisted, even
   encrypted, even briefly" is a hard requirement.
2. **Identity scope.** Recommended list to disable: user notes (read+write),
   custom instructions, user name in the prompt, agent email section +
   `email_*` tools, GitHub/GitLab identity section. (`git` authorship in the
   sandbox is already generic.) Confirm GitHub/GitLab + email count as
   "identity systems" for this purpose, or scope it to user-side identity
   only.
3. **Tools kept.** Recommended: search/fetch/files/sandbox/tasks stay on,
   with all effects scoped to the ephemeral chat and deleted with it.
   Confirm nothing should be read-only in anonymous mode.
4. **Discard confirmations.** Recommended: confirm on ghost-exit and on
   sidebar-navigation away (when messages exist); silent on Android back and
   on reload. Confirm that's the friction level wanted.
