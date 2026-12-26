#!/usr/bin/env node
/*
 * Copyright (C) 2026 Ellie Wells <elilovescomputers@gmail.com>
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

/**
 * Drive the in-page perf harness (web/src/perf.ts) over raw Chrome DevTools
 * Protocol against a real Android WebView.
 *
 * Deliberately dependency-free: only Node >= 22 built-ins (fetch + global
 * WebSocket), so it runs on any deployment — Playwright is *not* required.
 * Playwright would also work here, but assuming it exists would break the
 * "measure first" rule on machines that only have adb + a phone.
 *
 * Prerequisites (see TODO item 6):
 *   1. A debuggable build installed (WebView debugging socket appears).
 *      A release build gives no socket even though MainActivity enables
 *      WebContentsDebugging — Android only honours that for debuggable apps.
 *   2. `adb forward tcp:9222 localabstract:webview_devtools_remote_<pid>`
 *      and `adb reverse tcp:8849 tcp:8849` for the local test server.
 *   3. The local test server running (scripts/perf-fixture.py seeded).
 *
 * Usage:
 *   node scripts/perf-drive.mjs [--cdp http://127.0.0.1:9222]
 *                               [--server http://127.0.0.1:8849]
 *                               [--out results.json] [--no-restore]
 *
 * The script points the app at --server (the local test server reached via
 * adb reverse), enables nexus.perf, reloads, opens each fixture chat, and
 * runs: typing from an empty draft, typing with a long draft present, and
 * a driven scroll. It prints a JSON report and (unless --no-restore)
 * puts the app's previous server URL back and clears the perf flag.
 */

import { writeFileSync } from 'node:fs';

const args = process.argv.slice(2);
function flag(name, fallback) {
  const i = args.indexOf(name);
  return i >= 0 && args[i + 1] ? args[i + 1] : fallback;
}
const CDP_HTTP = flag('--cdp', 'http://127.0.0.1:9222');
const SERVER_URL = flag('--server', 'http://127.0.0.1:8849');
const OUT = flag('--out', '');
const RESTORE = !args.includes('--no-restore');

const CHATS = ['perf fixture — many short', 'perf fixture — few long'];
const TYPED_TEXT =
  'Measuring per-keystroke latency in a long chat on the phone while the ' +
  'composer auto-grows and the virtualizer keeps the thread mounted. ';
const LONG_DRAFT =
  'This draft is already long before typing begins, the way a pasted or ' +
  'dictated message looks after several paragraphs. '.repeat(24);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function connect() {
  const targets = await (await fetch(`${CDP_HTTP}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page' && t.webSocketDebuggerUrl);
  if (!page) throw new Error(`no page target at ${CDP_HTTP}/json/list`);
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.onopen = resolve;
    ws.onerror = (e) => reject(new Error(`CDP websocket error: ${e.message ?? e.type}`));
  });
  let nextId = 1;
  const pending = new Map();
  ws.onmessage = (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else resolve(msg.result);
    }
  };
  const send = (method, params = {}) =>
    new Promise((resolve, reject) => {
      const id = nextId++;
      pending.set(id, { resolve, reject });
      ws.send(JSON.stringify({ id, method, params }));
    });
  return { ws, send, page };
}

async function evaluate(send, expression) {
  const result = await send('Runtime.evaluate', {
    expression,
    awaitPromise: true,
    returnByValue: true,
  });
  if (result.exceptionDetails) {
    const text =
      result.exceptionDetails.exception?.description ??
      result.exceptionDetails.text ??
      'evaluation failed';
    throw new Error(text);
  }
  return result.result?.value;
}

async function poll(fn, { timeoutMs = 30000, intervalMs = 400, label = 'condition' } = {}) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const value = await fn();
      if (value) return value;
    } catch (error) {
      lastError = error; // target is navigating/reloading; keep waiting
    }
    await sleep(intervalMs);
  }
  throw new Error(`timed out waiting for ${label}${lastError ? `: ${lastError.message}` : ''}`);
}

async function main() {
  const { ws, send, page } = await connect();
  await send('Runtime.enable');
  const report = { server: SERVER_URL, target: page.url, chats: {} };

  // Remember what the app had saved so we can put it back afterwards.
  const original = await evaluate(
    send,
    `JSON.stringify({
       server: localStorage.getItem('nexus.server_url'),
       token: localStorage.getItem('nexus.session_token'),
       perf: localStorage.getItem('nexus.perf'),
     })`
  ).then((s) => JSON.parse(s));
  report.originalStorage = original;

  await evaluate(
    send,
    `(() => {
       localStorage.setItem('nexus.server_url', ${JSON.stringify(SERVER_URL)});
       localStorage.setItem('nexus.perf', '1');
       localStorage.removeItem('nexus.session_token');
       location.reload();
       return true;
     })()`
  );

  await poll(
    async () => evaluate(send, `typeof window.__nexusPerf !== 'undefined'`),
    { label: 'window.__nexusPerf after reload' }
  );
  await poll(
    async () =>
      evaluate(
        send,
        `Boolean(document.querySelector('textarea[aria-label="Message Nexus"]'))`
      ),
    { label: 'composer after boot' }
  );
  await sleep(1500); // settings/chats settle

  const openChat = async (title) => {
    await evaluate(
      send,
      `(() => {
         const leaves = [...document.querySelectorAll('.sidebar *')]
           .filter((el) => el.children.length === 0 && el.textContent.includes(${JSON.stringify(title)}))
           .sort((a, b) => a.textContent.length - b.textContent.length);
         const el = leaves[0];
         if (!el) throw new Error('fixture chat not found in sidebar: ' + ${JSON.stringify(title)});
         (el.closest('button, li, a, [role="button"]') || el).click();
         return true;
       })()`
    );
    await poll(
      async () => evaluate(send, `Boolean(document.querySelector('.chat-scroll'))`),
      { label: `chat view open for ${title}` }
    );
    await sleep(2000); // let the virtualizer measure and settle at the end
  };
  const ensureChatOpen = async (title) => {
    const open = await evaluate(send, `Boolean(document.querySelector('.chat-scroll'))`).catch(
      () => false
    );
    if (!open) await openChat(title);
  };

  for (const title of CHATS) {
    await openChat(title);

    const runScenario = async (parts) => {
      await evaluate(send, `window.__nexusPerf.reset()`);
      const out = {};
      for (const [name, expr] of Object.entries(parts)) {
        out[name] = await evaluate(send, expr);
      }
      out.snapshot = await evaluate(send, `window.__nexusPerf.snapshot()`);
      return out;
    };

    const typedFromEmpty = await runScenario({
      typeText: `window.__nexusPerf.typeText(${JSON.stringify(TYPED_TEXT.repeat(3))})`,
    });
    await evaluate(send, `window.__nexusPerf.clearDraft()`);

    // Real key events through the browser input pipeline (CDP), so the
    // keydown->paint collector in perf.ts measures genuine typing rather
    // than synthetic input events. Still not Gboard composition, but it
    // exercises default textarea handling + React onChange per key.
    await evaluate(send, `window.__nexusPerf.reset()`);
    await evaluate(
      send,
      `document.querySelector('textarea[aria-label="Message Nexus"]')?.focus()`
    );
    for (const char of TYPED_TEXT.repeat(2)) {
      await send('Input.dispatchKeyEvent', {
        type: 'keyDown',
        key: char,
        text: char,
        unmodifiedText: char,
      });
      await send('Input.dispatchKeyEvent', { type: 'keyUp', key: char });
    }
    await sleep(600);
    const realKeys = {
      snapshot: await evaluate(send, `window.__nexusPerf.snapshot()`),
    };
    await evaluate(send, `window.__nexusPerf.clearDraft()`);

    const typedLongDraft = await runScenario({
      setDraft: `window.__nexusPerf.setDraft(${JSON.stringify(LONG_DRAFT)})`,
      typeText: `window.__nexusPerf.typeText(${JSON.stringify(TYPED_TEXT)}, { append: true })`,
    });
    await evaluate(send, `window.__nexusPerf.clearDraft()`);

    await ensureChatOpen(title);
    const scroll = await runScenario({
      scrollDrive: `window.__nexusPerf.scrollDrive(24)`,
    });

    report.chats[title] = { typedFromEmpty, realKeys, typedLongDraft, scroll };
    console.error(`done: ${title}`);
  }

  if (RESTORE) {
    await evaluate(
      send,
      `(() => {
         const orig = ${JSON.stringify(original)};
         for (const [key, value] of Object.entries({
           'nexus.server_url': orig.server,
           'nexus.session_token': orig.token,
           'nexus.perf': orig.perf,
         })) {
           if (value === null || value === undefined) localStorage.removeItem(key);
           else localStorage.setItem(key, value);
         }
         location.reload();
         return true;
       })()`
    ).catch(() => {});
  }

  ws.close();
  const json = JSON.stringify(report, null, 2);
  if (OUT) writeFileSync(OUT, json + '\n');
  console.log(json);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
