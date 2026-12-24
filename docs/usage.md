# Usage

Nexus is a streaming chat interface backed by a tool-using model. This guide covers the model, the built-in tools, files and links, and the visible goal/task system.

## Interface

The chrome adapts to the available width, but each control appears only once.

- **Desktop (≥901px), sidebar open:** the topbar starts with a filled sidebar toggle, then the chat title; Tasks and Files sit on the right. Search and chat refresh live in the sidebar header, and New chat is the sidebar button.
- **Desktop, sidebar closed:** the topbar starts with the Nexus logo, followed by a pill containing the outlined sidebar toggle and New chat. Clicking the logo also returns to the new-chat/home screen.
- **Mobile (≤900px), sidebar closed:** the topbar pill contains only the outlined sidebar toggle. Tasks, Files, and New chat stay in the topbar actions.
- **Mobile, sidebar open:** the drawer header shows the filled sidebar toggle beside search and refresh; the covered topbar does not render a second toggle.

The sidebar toggle's small left pane is filled while the sidebar is open and outlined while it is closed. Both the sidebar and the tasks/files panel animate closed instead of snapping shut.

## The model

Nexus is model-agnostic: any model on NVIDIA NIM or OpenRouter can be used. Models live in a searchable catalog in Settings; **Nemotron 3.5 VL Super** (NVIDIA, 120B vision-language, 1M-token context, native tool calling) is **enabled and set as default by default**, so a fresh instance works out of the box with either a NIM key or an OpenRouter key.

Each provider can hold several named API keys in Settings → Provider. Give each key a label (for example “Work ZDR” and “Muse non-ZDR”), choose which one is the provider default, and bind individual catalog models to a specific key with the account dropdown on each model row. OpenRouter keys can additionally require ZDR. A model bound to a disabled or removed key fails clearly instead of silently using a different key.

In Settings you can search the catalog by name or model ID, enable the models you want to use, and mark one as the default (filled star). Models are shown in a flat list: the default model is always at the top, enabled models are alphabetical beneath it, and a "Show all models" button reveals disabled models in alphabetical order — regardless of which provider they come from. The pretty model name is shown in each row, and the raw API model ID is never renamed. Only Nemotron 3.5 Super VL is enabled by default (on both NIM and OpenRouter); every other discovered model is added disabled. Only enabled models appear in the message composer dropdown, and clicking the filled star makes that model the default. Custom model IDs can be added manually for providers without a public model list (e.g. NIM).

The default provider preference (`auto`, `nim`, or `openrouter`) still applies: `auto` prefers NIM then OpenRouter.

## Built-in tools

The model chooses which tools to call. Each tool returns structured output that the model reads directly. Full tool schemas: [tools.md](./tools.md).

| Tool | What it does |
|------|--------------|
| `web_search` | Live web search through a local SearXNG instance. Returns titles, URLs, snippets, and engines. |
| `web_fetch` | Read a public page as Markdown. Only public http(s) URLs; blocks private/loopback/link-local addresses (DNS-rebinding safe). |
| `write_file` | Create or overwrite a UTF-8 file in this chat's outputs folder. Returns a `file://` markdown link. |
| `edit_file` | Replace exact `old_string` with `new_string` inside an existing file in outputs or `/workspace`. Preserves line endings; uploads are read-only. |
| `read_file` | Read a text file from outputs, uploads, or workspace. Images and PDFs are rendered as native visual content; PDFs also return their text layer. |
| `list_files` | List this chat's uploads (read-only), outputs (writable), and workspace scratch files. |
| `sandbox` | Run a shell command in an isolated Linux container (Python, git, curl, Node, compiler). |
| `note_list` / `note_get` / `note_set` / `note_delete` | Read and save durable notes about the user (preferences, lasting facts). |
| `task_create` / `task_update` / `task_list` / `set_goal` | Manage the conversation's visible goal and task list. |
| `ask_questions` | Pause and ask structured clarifying questions (choices + free text) in an interactive card; the turn resumes with the answers as the next message. Used sparingly, only when a wrong guess would be costly. |

## Working style (system prompt)

The system prompt instructs the model to:

1. **Use tools instead of guessing.** For multi-step work, first `set_goal`, then create 2–6 concrete tasks. Keep exactly one task `in_progress`, update it as you go, and mark it done immediately when finished. Do not create tasks for simple one-shot questions.
2. **Never invent search results, file contents, or code output.** If a tool fails, say what failed and try a sensible alternative.
3. **Prefer primary sources.** Cite the URLs you actually used inline as `[!1](https://example.com)`, numbered sequentially starting from 1, placed immediately after each claim. Citations are collected automatically into clickable source bubbles beneath each reply — do not write a separate "Sources" section or footnotes. Do not cite URLs you did not fetch or see in results.
4. **For current information, search even if you think you know the answer.** Training data may be stale.
5. **Use Python for complex math.** Multi-step arithmetic, algebra, statistics, unit conversions, and financial calculations go in the sandbox, not in reasoning.
6. **Be concise by default.** Use Markdown structure only when it helps. Do not narrate every tool call.

## Files and links

- Uploads: `useruploads/` (model reads them at `/mnt/useruploads`)
- Outputs: `outputs/` (model writes them at `/mnt/outputs`)
- Per-chat scratch: `.workspaces/<chat-id>` (mounted at `/workspace`)

The model is instructed to produce `file://` links under `/mnt/outputs`. The frontend maps those to `/api/files/...`, and active content (HTML, SVG, XML, JavaScript) is served as `text/plain` with a sandbox CSP rather than rendered on the app origin.

Always link files exactly as:

```markdown
[Report.md](file:///mnt/outputs/Report.md)
```

Use the link returned by `write_file`. Never claim a file exists unless you actually wrote it.

## Rendering

Replies are rendered as GitHub-flavoured Markdown with syntax-highlighted code blocks, tables, and LaTeX maths. Maths uses KaTeX and accepts `$…$` for inline and `$$…$$` for display equations; the `\(…\)` and `\[…\]` delimiter styles that many models emit are normalised automatically. Fenced code blocks and inline code are never rewritten, so shell snippets containing `\(` or `\[` stay intact.

Use `$…$` for equations and `\$` for literal pricing outside math spans (for example `\$5.00` renders as `$5.00`). Dollar amounts written as prose (for example `$5 and $10`) are detected and left as text rather than being parsed as an equation. Never put `\$` inside a `$…$` span — it breaks equation detection; write pricing outside math instead. Long display equations scroll horizontally instead of overflowing the message column.

## Attachments and scrolling

Paste, drop, or attach up to ten files per message. Clipboard images are uploaded as soon as they are pasted, and each upload gets a unique name inside the chat, so pasting several screenshots that all share a generic clipboard filename never replaces an earlier attachment.

Long chats open at the latest messages. Older messages load automatically as you scroll up, and the thread keeps your place while they are added. The browser's Find command can only see messages near the viewport.

The chat follows streaming output only while you are at the bottom. If you scroll up to read, auto-scroll pauses and a **Jump to latest** button appears above the composer; click it (or scroll back down) to resume following. Sending a message always scrolls to the new turn.

## Branches (editing & regeneration)

Conversations form a tree, and you always see one branch of it. Editing one of your own messages (anywhere in the chat) rewrites it from that point: the conversation rewinds to the edited message and generates a fresh reply, while the original version and everything after it stay available on the other branch. Rewinding does not undo tasks, files, or emails that already happened.

**Regenerate** (on the latest reply) asks for another answer to the same prompt without changing it. Assistant replies can't be edited directly; regenerate instead.

Where a message has alternative branches, a small `< n / m >` control appears under it. Switching branches jumps to that branch's tip — where you left it — without contacting the model, and only the visible branch is ever sent as context. Branch actions are unavailable while a response is streaming.

Every generation uses the model currently selected in the composer. Reopening a chat restores the composer to the model last used in that chat, and each reply is labelled with the model that produced it.

## Model switching mid-conversation

You can change provider/model at any point in an existing chat without starting over — for example, when an OpenRouter daily free quota runs out, switch to NVIDIA NIM mid-chat.

- In the message composer, the model dropdown lists each enabled `(provider, model_id)` pair as a separate entry (e.g. "Nemotron 3.5 VL · NVIDIA" and "Nemotron 3.5 VL · OpenRouter"), so copies of the same model on different providers are distinguishable.
- The selected provider is sent with each message, so the request really goes to the chosen provider.
- Every assistant message records which model produced it; a caption below each Nexus reply shows the model and provider.
- If a chat's stored model is later disabled, a one-line notice appears in the composer and the default model is used instead.
- On a quota error (`402` / quota-exhausted), the SSE `error` event carries `code: "quota"` and the failing provider. The frontend can offer a "switch provider and retry" action.

## Output-token-limit continuation

When a provider stops generating because it hit its output token limit (`finish_reason: "length"`), Nexus no longer silently truncates the reply. Instead:

1. The partial answer is kept as-is.
2. Truncated tool calls are dropped (they may be half-serialised JSON and unsafe to execute).
3. An continuation message is injected asking the model to pick up where it left off — without apologising, recapping, or repeating itself.
4. This repeats up to `ASSISTANT_OUTPUT_LIMIT_CONTINUATIONS` (default 2) times using a separate counter that does not consume the tool-call budget.
5. After the cap, the message is marked truncated and shows a "Truncated" badge with a **Continue** button. Clicking Continue starts a normal run that appends to the same message.

Truncation state persists in the database and survives reloads. To avoid hitting the cap in the first place, the system prompt instructs the model to keep answers concise, split long deliverables into sections, and write long artefacts with `write_file` instead of printing them into chat.


## Settings

Settings live in the database (provider, API keys, user name, temperature, custom instructions, custom model ID, custom models, and the model catalog) and are editable in the Settings dialog. Environment variables provide defaults; database values override them per-instance.
