"""Integration tests for the browser tools against a real Chromium container.

Gated: skipped unless NEXUS_BROWSER_INTEGRATION=1 (needs the browser image,
see scripts/build-browser.sh). Fixtures are served locally — no live-internet
tests. The fixture server binds 0.0.0.0 because the container reaches the
host via host.containers.internal (its gateway), never via loopback.

Run with:
    NEXUS_BROWSER_INTEGRATION=1 ASSISTANT_BROWSER_NO_SANDBOX=true \
        uv run pytest tests/test_browser_integration.py -q
(Add ASSISTANT_BROWSER_NO_SANDBOX=true only on hosts whose kernel policy
forbids nested unprivileged user namespaces; Chromium's zygote dies there.)
"""

from __future__ import annotations

import os
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nexus.browser_sessions import SESSIONS
from nexus.config import CONFIG
from nexus.tools import browser as browser_module
from nexus.tools.base import ToolContext

pytestmark = pytest.mark.skipif(
    os.environ.get("NEXUS_BROWSER_INTEGRATION") != "1",
    reason="set NEXUS_BROWSER_INTEGRATION=1 and build the browser image first",
)

SECRET = "TOPSECRET_PRIVATE_FIXTURE"

JS_PAGE = """<!doctype html><html><head><title>JS Fixture</title></head>
<body><div id="app"></div>
<script>
const app = document.getElementById('app');
app.innerHTML = '<h1>Rendered by JavaScript</h1>'
  + '<button id="reveal">Reveal</button>'
  + '<p id="hidden" hidden>Click secret revealed</p>'
  + '<label>Name <input id="name" type="text"></label>';
document.getElementById('reveal').addEventListener('click', () => {
  document.getElementById('hidden').hidden = false;
});
fetch('/api/data').then(r => r.text()).then(t => {
  const p = document.createElement('p'); p.textContent = 'API: ' + t; app.appendChild(p);
});
</script></body></html>"""

FORM_PAGE = """<!doctype html><html><head><title>Form Fixture</title></head><body>
<h1>Signup</h1>
<form id="f">
<label>Name <input id="name" type="text"></label>
<label>Email <input id="email" type="text"></label>
<label>Colour <select id="colour"><option value="r">Red</option><option value="g">Green</option></select></label>
<button id="save" type="button">Save</button>
</form>
<p id="out"></p>
<script>
document.getElementById('save').addEventListener('click', () => {
  document.getElementById('out').textContent =
    'Saved ' + document.getElementById('name').value + ' / ' +
    document.getElementById('email').value + ' / ' + document.getElementById('colour').value;
});
</script></body></html>"""

SCROLL_PAGE = """<!doctype html><html><head><title>Scroll Fixture</title></head>
<body><h1>Feed</h1><div id="feed"></div>
<style>.item{height:200px}</style>
<script>
let n = 0;
function add(){ for(let i=0;i<5;i++){ n++; const d=document.createElement('div'); d.className='item'; d.textContent='Item '+n; document.getElementById('feed').appendChild(d);} }
add();
window.addEventListener('scroll', () => {
  if (window.innerHeight + window.scrollY >= document.body.offsetHeight - 50) add();
});
</script></body></html>"""

FETCH_PRIVATE_PAGE = """<!doctype html><html><head><title>Fetch Private</title></head><body>
<p id="out">pending</p>
<script>
fetch('http://127.0.0.1:PORT/secret')
  .then(r => r.text())
  .then(t => { document.getElementById('out').textContent = 'FETCHED:' + t; })
  .catch(() => { document.getElementById('out').textContent = 'fetch failed'; });
</script></body></html>"""


class _Handler(BaseHTTPRequestHandler):
    secret_hits = 0

    def log_message(self, *args):
        pass

    def _send(self, body, ctype="text/html"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        port = self.server.server_port
        if self.path == "/secret":
            type(self).secret_hits += 1
            self._send(SECRET, "text/plain")
        elif self.path == "/redirect-private":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/secret")
            self.end_headers()
        elif self.path == "/api/data":
            self._send("fixture-data", "text/plain")
        elif self.path == "/js":
            self._send(JS_PAGE)
        elif self.path == "/form":
            self._send(FORM_PAGE)
        elif self.path == "/scroll":
            self._send(SCROLL_PAGE)
        elif self.path == "/fetch-private":
            self._send(FETCH_PRIVATE_PAGE.replace("PORT", str(port)))
        else:
            self.send_response(404)
            self.end_headers()


def _ref_for(snapshot_text: str, role: str, name: str) -> str:
    match = re.search(
        rf'- {re.escape(role)} "{re.escape(name)}" \[ref=(e\d+)\]', snapshot_text
    )
    assert match, f"no ref for {role} {name!r} in:\n{snapshot_text}"
    return match.group(1)


@pytest.fixture(scope="module")
def fixture_origin():
    server = ThreadingHTTPServer(("0.0.0.0", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://host.containers.internal:{server.server_port}", _Handler
    server.shutdown()


@pytest.fixture
def browser_env(monkeypatch, fixture_origin):
    origin, _handler = fixture_origin
    monkeypatch.setattr(CONFIG, "browser_enabled", True)
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    monkeypatch.setattr(CONFIG, "browser_allow_private_for_tests", True)
    monkeypatch.setattr(CONFIG, "browser_test_origins", origin)
    monkeypatch.setattr(CONFIG, "browser_max_sessions", 2)
    # Keep Chromium's sandbox unless the host env asked to drop it.
    monkeypatch.setattr(
        CONFIG,
        "browser_no_sandbox",
        os.environ.get("ASSISTANT_BROWSER_NO_SANDBOX", "").lower() in {"1", "true"},
    )
    yield origin
    # Sessions are closed by the tests; reap anything left (next test is fresh).
    import asyncio

    asyncio.run(SESSIONS.close_all())


@pytest.fixture
def ctx():
    return ToolContext(chat_id=f"it-{uuid.uuid4().hex[:8]}", db=None)  # type: ignore[arg-type]


async def test_js_render_snapshot_click_fill_and_read(ctx, browser_env):
    origin = browser_env
    opened = await browser_module.browser_open(ctx, {"url": f"{origin}/js"})
    assert opened.ok, opened.content
    sid = opened.data["session_id"]
    assert "Rendered by JavaScript" in opened.content
    assert "API: fixture-data" in opened.content

    snap = await browser_module.browser_snapshot(ctx, {"session_id": sid})
    reveal_ref = _ref_for(snap.content, "button", "Reveal")
    name_ref = _ref_for(snap.content, "textbox", "Name")

    clicked = await browser_module.browser_click(
        ctx, {"session_id": sid, "ref": reveal_ref}
    )
    assert clicked.ok, clicked.content
    waited = await browser_module.browser_wait_for(
        ctx, {"session_id": sid, "text": "Click secret revealed", "timeout_s": 5}
    )
    assert waited.ok, waited.content

    filled = await browser_module.browser_fill(
        ctx, {"session_id": sid, "ref": name_ref, "text": "Ada"}
    )
    assert filled.ok, filled.content

    read = await browser_module.browser_read_page(ctx, {"session_id": sid})
    assert read.ok, read.content
    assert "Click secret revealed" in read.content

    closed = await browser_module.browser_close(ctx, {"session_id": sid})
    assert closed.ok


async def test_form_batch_fill_select_and_submit(ctx, browser_env):
    origin = browser_env
    opened = await browser_module.browser_open(ctx, {"url": f"{origin}/form"})
    assert opened.ok, opened.content
    sid = opened.data["session_id"]
    snap = await browser_module.browser_snapshot(ctx, {"session_id": sid})
    name_ref = _ref_for(snap.content, "textbox", "Name")
    email_ref = _ref_for(snap.content, "textbox", "Email")
    colour_ref = _ref_for(snap.content, "combobox", "Colour")
    save_ref = _ref_for(snap.content, "button", "Save")

    selected = await browser_module.browser_select_option(
        ctx, {"session_id": sid, "ref": colour_ref, "value": "g"}
    )
    assert selected.ok, selected.content
    batch = await browser_module.browser_fill_form(
        ctx,
        {
            "session_id": sid,
            "fields": [
                {"ref": name_ref, "value": "Ada"},
                {"ref": email_ref, "value": "ada@example.com"},
            ],
        },
    )
    assert batch.ok, batch.content
    clicked = await browser_module.browser_click(
        ctx, {"session_id": sid, "ref": save_ref}
    )
    assert clicked.ok, clicked.content
    read = await browser_module.browser_read_page(ctx, {"session_id": sid})
    assert "Saved Ada / ada@example.com / g" in read.content
    await browser_module.browser_close(ctx, {"session_id": sid})


async def test_scroll_lazy_content(ctx, browser_env):
    origin = browser_env
    opened = await browser_module.browser_open(ctx, {"url": f"{origin}/scroll"})
    assert opened.ok, opened.content
    sid = opened.data["session_id"]
    read = await browser_module.browser_read_page(ctx, {"session_id": sid})
    assert "Item 1" in read.content
    assert "Item 20" not in read.content
    for _ in range(3):
        scrolled = await browser_module.browser_scroll(
            ctx, {"session_id": sid, "direction": "down", "pages": 3}
        )
        assert scrolled.ok, scrolled.content
    read = await browser_module.browser_read_page(ctx, {"session_id": sid})
    assert "Item 16" in read.content
    await browser_module.browser_close(ctx, {"session_id": sid})


async def test_navigate_back_forward_and_no_history(ctx, browser_env):
    origin = browser_env
    opened = await browser_module.browser_open(ctx, {"url": f"{origin}/js"})
    assert opened.ok, opened.content
    sid = opened.data["session_id"]

    # Back from the first loaded page lands on the initial about:blank entry
    # (real browser history semantics) — snapshot must still succeed.
    back0 = await browser_module.browser_navigate(ctx, {"session_id": sid, "action": "back"})
    assert back0.ok, back0.content
    assert back0.data["url"] == "about:blank", back0.data
    snap = await browser_module.browser_snapshot(ctx, {"session_id": sid})
    assert snap.ok and "Blank page" in snap.content, snap.content
    fwd0 = await browser_module.browser_navigate(ctx, {"session_id": sid, "action": "forward"})
    assert fwd0.ok and fwd0.data["url"].endswith("/js"), fwd0.content

    # Visit a second page, then go back and forward again.
    nav = await browser_module.browser_navigate(
        ctx, {"session_id": sid, "action": "url", "url": f"{origin}/form"}
    )
    assert nav.ok and "/form" in nav.data["url"], nav.content
    back = await browser_module.browser_navigate(ctx, {"session_id": sid, "action": "back"})
    assert back.ok, back.content
    assert back.data["url"].endswith("/js"), back.data
    fwd = await browser_module.browser_navigate(ctx, {"session_id": sid, "action": "forward"})
    assert fwd.ok and fwd.data["url"].endswith("/form"), fwd.content

    # Session is still fully usable after history navigation.
    snap = await browser_module.browser_snapshot(ctx, {"session_id": sid})
    assert snap.ok, snap.content
    read = await browser_module.browser_read_page(ctx, {"session_id": sid})
    assert read.ok and "Signup" in read.content

    await browser_module.browser_close(ctx, {"session_id": sid})


async def test_private_targets_blocked(ctx, browser_env, fixture_origin):
    origin, handler = fixture_origin
    handler.secret_hits = 0

    # Direct open of a loopback URL is rejected by validation.
    direct = await browser_module.browser_open(
        ctx, {"url": f"http://127.0.0.1:{origin.rsplit(':', 1)[1]}/secret"}
    )
    assert direct.ok is False
    assert handler.secret_hits == 0

    # Redirect to a non-allowlisted loopback origin is blocked by the guard.
    redirected = await browser_module.browser_open(
        ctx, {"url": f"{origin}/redirect-private"}
    )
    assert SECRET not in redirected.content
    assert handler.secret_hits == 0
    if redirected.ok:
        await browser_module.browser_close(
            ctx, {"session_id": redirected.data["session_id"]}
        )

    # Page JS fetching a private target is blocked per-request.
    fetched = await browser_module.browser_open(ctx, {"url": f"{origin}/fetch-private"})
    assert fetched.ok, fetched.content
    sid = fetched.data["session_id"]
    await browser_module.browser_wait_for(
        ctx, {"session_id": sid, "text": "fetch failed", "timeout_s": 5}
    )
    read = await browser_module.browser_read_page(ctx, {"session_id": sid})
    assert "fetch failed" in read.content
    assert SECRET not in read.content
    assert handler.secret_hits == 0
    await browser_module.browser_close(ctx, {"session_id": sid})
