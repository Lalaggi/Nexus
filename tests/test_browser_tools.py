"""Tests for browser_* handler validation and actions (fake page, no browser)."""

from __future__ import annotations

import pytest

from nexus.config import CONFIG
from nexus.prompt import system_prompt
from nexus.tools import browser as browser_module
from nexus.tools.base import ToolContext
from nexus.browser_sessions import BrowserSession, SessionRegistry, _RefSpec


@pytest.fixture
def ctx():
    return ToolContext(chat_id="c", db=None)  # type: ignore[arg-type]


@pytest.fixture
def empty_registry(monkeypatch):
    registry = SessionRegistry(session_factory=None)
    monkeypatch.setattr(browser_module, "SESSIONS", registry)
    return registry


async def test_open_blocks_private_url(ctx, monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    result = await browser_module.browser_open(ctx, {"url": "http://127.0.0.1:9/secret"})
    assert result.ok is False
    assert "Blocked" in result.content


async def test_open_requires_url(ctx):
    result = await browser_module.browser_open(ctx, {"url": ""})
    assert result.ok is False


async def test_snapshot_unknown_session(ctx, empty_registry):
    result = await browser_module.browser_snapshot(ctx, {"session_id": "nope"})
    assert result.ok is False
    assert "Unknown browser session" in result.content


async def test_read_page_rejects_section_and_query(ctx, empty_registry):
    result = await browser_module.browser_read_page(
        ctx, {"session_id": "x", "section": "A", "query": "B"}
    )
    assert result.ok is False
    assert "either section or query" in result.content


async def test_click_requires_ref(ctx, empty_registry):
    result = await browser_module.browser_click(ctx, {"session_id": "x"})
    assert result.ok is False
    assert "ref is required" in result.content


async def test_close_unknown_session_is_idempotent_ok(ctx, empty_registry):
    result = await browser_module.browser_close(ctx, {"session_id": "ghost"})
    assert result.ok is True
    assert "already closed" in result.content


async def test_wait_for_requires_exactly_one_target(ctx, empty_registry):
    result = await browser_module.browser_wait_for(
        ctx, {"session_id": "x", "text": "hi", "ref": "e1"}
    )
    assert result.ok is False


# --- fake page actions --------------------------------------------------------


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    async def count(self):
        # Selectors in `page.gone` simulate elements replaced since snapshot.
        return 0 if self.selector in self.page.gone else 1

    async def click(self, timeout=None):
        self.page.calls.append(("click", self.selector))

    async def fill(self, text, timeout=None):
        self.page.calls.append(("fill", self.selector, text))

    async def press(self, key, timeout=None):
        self.page.calls.append(("press", key))

    async def press_sequentially(self, text, timeout=None):
        self.page.calls.append(("type", self.selector, text))

    async def select_option(self, timeout=None, **kwargs):
        self.page.calls.append(("select", self.selector, kwargs))

    async def scroll_into_view_if_needed(self, timeout=None):
        self.page.calls.append(("scroll_into_view", self.selector))

    async def wait_for(self, state=None, timeout=None):
        self.page.calls.append(("wait_for", self.selector, state))


class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def press(self, key, timeout=None):
        self.page.calls.append(("key", key))


class FakePage:
    url = "http://example.com/form"

    def __init__(self):
        self.calls: list = []
        self.gone: set[str] = set()
        self.keyboard = FakeKeyboard(self)

    def locator(self, selector):
        return FakeLocator(self, selector)

    async def title(self):
        return "Form"


class FakeRegistry:
    def __init__(self, session):
        self._session = session

    async def reap_expired(self):
        return 0

    async def get(self, session_id, chat_id):
        return self._session


def _fake_session(monkeypatch):
    page = FakePage()
    session = BrowserSession(session_id="sess1", chat_id="c", page=page)
    session.snapshot_url = page.url
    session.refs = {
        "e4": _RefSpec(selector="aria-ref=e4", role="button", name="Reveal"),
        "e6": _RefSpec(selector="aria-ref=e6", role="textbox", name="Name"),
    }
    monkeypatch.setattr(browser_module, "SESSIONS", FakeRegistry(session))
    return page


async def test_click_handler_with_fake_page(ctx, monkeypatch):
    page = _fake_session(monkeypatch)
    result = await browser_module.browser_click(ctx, {"session_id": "sess1", "ref": "e4"})
    assert result.ok is True
    assert "Clicked e4" in result.content
    assert ("click", "aria-ref=e4") in page.calls
    assert result.data["session_id"] == "sess1"


async def test_click_stale_ref_errors(ctx, monkeypatch):
    _fake_session(monkeypatch)
    result = await browser_module.browser_click(ctx, {"session_id": "sess1", "ref": "e99"})
    assert result.ok is False
    assert "not found in the current snapshot" in result.content


async def test_fill_handler_submit(ctx, monkeypatch):
    page = _fake_session(monkeypatch)
    result = await browser_module.browser_fill(
        ctx, {"session_id": "sess1", "ref": "e6", "text": "Ada", "submit": True}
    )
    assert result.ok is True
    assert ("fill", "aria-ref=e6", "Ada") in page.calls
    assert ("press", "Enter") in page.calls


async def test_fill_form_partial_failure(ctx, monkeypatch):
    _fake_session(monkeypatch)
    result = await browser_module.browser_fill_form(
        ctx,
        {
            "session_id": "sess1",
            "fields": [
                {"ref": "e6", "value": "Ada"},
                {"ref": "e99", "value": "x"},
            ],
        },
    )
    assert result.ok is False
    assert "e6: ok" in result.content
    assert "e99:" in result.content


async def test_click_replaced_ref_fails_fast(ctx, monkeypatch):
    page = _fake_session(monkeypatch)
    page.gone.add("aria-ref=e4")  # element replaced since the snapshot
    result = await browser_module.browser_click(ctx, {"session_id": "sess1", "ref": "e4"})
    assert result.ok is False
    assert "no longer matches" in result.content
    assert page.calls == []


async def test_press_key_handler(ctx, monkeypatch):
    page = _fake_session(monkeypatch)
    result = await browser_module.browser_press_key(
        ctx, {"session_id": "sess1", "key": "Escape"}
    )
    assert result.ok is True
    assert ("key", "Escape") in page.calls


# --- prompt gating --------------------------------------------------------------


def test_prompt_includes_browser_only_when_enabled(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_enabled", True)
    enabled = system_prompt()
    assert "Headless browser" in enabled
    assert "browser_open" in enabled
    monkeypatch.setattr(CONFIG, "browser_enabled", False)
    disabled = system_prompt()
    assert "Headless browser" not in disabled
    assert "browser_open" not in disabled
