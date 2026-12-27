"""Browser session registry, accessibility snapshots, and the egress guard.

Sessions are ephemeral Playwright browser contexts in the long-lived Chromium
container (see ``browser_container.py`` and BROWSER_PLAN.md). This module owns:

- pure snapshot formatting (refs, slicing, `find`, truncation) — unit-tested
  without a browser;
- the SSRF/egress guard applied to the initial URL and to every request the
  page makes (route handler);
- the in-process session registry (ownership per chat, idle TTL, caps).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import secrets
import socket
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .browser_container import BrowserUnavailable, cdp_url, ensure_browser_container
from .config import CONFIG

logger = logging.getLogger(__name__)


class BrowserError(RuntimeError):
    """A browser operation failed in a way the model should see and react to."""


# --------------------------------------------------------------------------
# Snapshot tree (pure formatting)
# --------------------------------------------------------------------------


@dataclass
class SnapshotNode:
    role: str
    name: str = ""
    ref: str | None = None
    children: list[SnapshotNode] = field(default_factory=list)

    @property
    def is_text(self) -> bool:
        return self.role == "text"


@dataclass
class SnapshotResult:
    text: str
    truncated: bool = False
    generation: int = 0
    total_chars: int = 0


def _clean_name(name: str, limit: int = 160) -> str:
    cleaned = re.sub(r"\s+", " ", name or "").strip().replace('"', "'")
    return cleaned[:limit]


def _render_lines(
    nodes: list[SnapshotNode], depth: int, max_depth: int | None, out: list[str]
) -> None:
    for node in nodes:
        indent = "  " * depth
        if node.is_text:
            out.append(f"{indent}- text: {_clean_name(node.name, 300)}")
        else:
            label = f"- {node.role}"
            if node.name:
                label += f' "{_clean_name(node.name)}"'
            if node.ref:
                label += f" [ref={node.ref}]"
            if max_depth is not None and depth >= max_depth and node.children:
                label += " …"
                out.append(indent + label)
                continue
            out.append(indent + label)
        _render_lines(node.children, depth + 1, max_depth, out)


def _pruned(nodes: list[SnapshotNode]) -> list[SnapshotNode]:
    """Drop ref-less leaf/structure-only nodes, promoting their children.

    First line of defence against the snapshot cap: keeps anything the model
    can act on (has a ref) plus the text it needs to read, in tree order.
    """
    kept: list[SnapshotNode] = []
    for node in nodes:
        children = _pruned(node.children)
        if node.ref or node.is_text or not children:
            kept.append(SnapshotNode(node.role, node.name, node.ref, children))
        else:
            kept.extend(children)
    return kept


def _find_ref(nodes: list[SnapshotNode], ref: str) -> SnapshotNode | None:
    for node in nodes:
        if node.ref == ref:
            return node
        found = _find_ref(node.children, ref)
        if found is not None:
            return found
    return None


def _find_matches(
    nodes: list[SnapshotNode],
    needle: str | None,
    pattern: re.Pattern[str] | None,
    path: list[SnapshotNode],
    out: list[tuple[list[SnapshotNode], SnapshotNode]],
) -> None:
    for node in nodes:
        haystack = f"{node.role} {node.name}"
        matched = (
            pattern.search(haystack) is not None
            if pattern is not None
            else needle is not None and needle.lower() in haystack.lower()
        )
        if matched and len(out) < 20:
            out.append((list(path), node))
        _find_matches(node.children, needle, pattern, [*path, node], out)


def format_snapshot(
    roots: list[SnapshotNode],
    *,
    generation: int = 0,
    max_chars: int | None = None,
    max_depth: int | None = None,
    target_ref: str | None = None,
    find: str | None = None,
    find_regex: str | None = None,
) -> SnapshotResult:
    """Render a snapshot tree the way the model sees it (pure; testable)."""
    max_chars = max_chars if max_chars is not None else CONFIG.browser_snapshot_max_chars

    if target_ref:
        subtree = _find_ref(roots, target_ref)
        if subtree is None:
            raise BrowserError(
                f"Ref {target_ref} is not in the current snapshot. "
                "Call browser_snapshot again to see the current refs."
            )
        roots = [subtree]

    if find is not None or find_regex is not None:
        pattern = None
        if find_regex is not None:
            try:
                pattern = re.compile(find_regex)
            except re.error as exc:
                raise BrowserError(f"Invalid find regex: {exc}") from exc
        matches: list[tuple[list[SnapshotNode], SnapshotNode]] = []
        _find_matches(roots, find, pattern, [], matches)
        lines: list[str] = []
        if not matches:
            label = find_regex if find_regex is not None else find
            lines.append(f"No match for {label!r} in the current snapshot.")
        for path, node in matches:
            crumbs = " > ".join(
                f"{p.role} [ref={p.ref}]" if p.ref else p.role for p in path if p.role != "text"
            )
            if crumbs:
                lines.append(f"- {crumbs}:")
            single: list[str] = []
            _render_lines([node], 1 if crumbs else 0, max_depth, single)
            lines.extend(single)
        text = "\n".join(lines)
        return SnapshotResult(text=text, generation=generation, total_chars=len(text))

    lines = []
    _render_lines(roots, 0, max_depth, lines)
    text = "\n".join(lines)
    if len(text) > max_chars:
        pruned_lines: list[str] = []
        _render_lines(_pruned(roots), 0, max_depth, pruned_lines)
        pruned = "\n".join(pruned_lines)
        if len(pruned) < len(text):
            text = pruned
    if len(text) <= max_chars:
        return SnapshotResult(text=text, generation=generation, total_chars=len(text))
    footer = (
        "\n… [snapshot truncated; call browser_snapshot with find= or target= "
        "(a ref) or depth= to see the rest]"
    )
    budget = max(0, max_chars - len(footer))
    cut = text[:budget]
    newline = cut.rfind("\n")
    if newline > budget // 2:
        cut = cut[:newline]
    return SnapshotResult(
        text=cut + footer, truncated=True, generation=generation, total_chars=len(text)
    )


# --------------------------------------------------------------------------
# Egress guard (SSRF layers 1-2)
# --------------------------------------------------------------------------

_DNS_CACHE: dict[str, tuple[float, bool]] = {}
_DNS_TTL = 30.0


def _resolve_all(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%")[0]
        if address not in addresses:
            addresses.append(address)
    return addresses


def _origin_of(url: str) -> str:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    default = 443 if scheme in {"https", "wss"} else 80
    try:
        port = parsed.port or default
    except ValueError:
        port = default
    return f"{scheme}://{host}:{port}"


def _test_origins() -> set[str]:
    """Fixture origins allowed private targets — pytest + explicit opt-in only."""
    if not CONFIG.browser_allow_private_for_tests:
        return set()
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return set()
    return {part.strip() for part in CONFIG.browser_test_origins.split(",") if part.strip()}


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


async def check_egress(url: str) -> tuple[bool, str]:
    """Decide whether a request to `url` may leave the browser.

    Allows only http/https/ws/wss to globally routable addresses; aborts
    private, loopback, link-local, reserved, and `.local` targets. The DNS
    answer is checked with the strict rule that *every* resolved address
    must be global, so a mixed public+private answer is blocked.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https", "ws", "wss"}:
        return False, f"Blocked scheme {scheme or '(none)'} (only http/https/ws/wss)."
    if parsed.username or parsed.password:
        return False, "URLs with embedded credentials are blocked."
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "URL has no host."
    if _origin_of(url) in _test_origins():
        return True, ""
    if not CONFIG.browser_block_private_egress:
        return True, ""
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False, "Local addresses are blocked."
    default_port = 443 if scheme in {"https", "wss"} else 80
    try:
        port = parsed.port or default_port
    except ValueError:
        return False, "Invalid port in URL."
    literal = _ip_literal(host)
    if literal is not None:
        return (True, "") if literal.is_global else (False, "Private addresses are blocked.")
    cache_key = f"{host}:{port}"
    cached = _DNS_CACHE.get(cache_key)
    if cached is not None and cached[0] > time.monotonic():
        return (True, "") if cached[1] else (False, "Private addresses are blocked.")
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except UnicodeError:
        return False, "Invalid hostname."
    try:
        addresses = await asyncio.to_thread(_resolve_all, host_ascii, port)
    except OSError:
        return False, "Could not resolve that host."
    ok = bool(addresses) and all(_ip_literal(a) is not None and _ip_literal(a).is_global for a in addresses)  # type: ignore[union-attr]
    _DNS_CACHE[cache_key] = (time.monotonic() + _DNS_TTL, ok)
    return (True, "") if ok else (False, "Private addresses are blocked.")


async def validate_open_url(url: str) -> str | None:
    """Validate a model-supplied navigation URL; return an error or None."""
    if not url or not isinstance(url, str):
        return "A URL is required."
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "Only absolute http(s) URLs are allowed."
    allowed, reason = await check_egress(url.strip())
    if not allowed:
        return f"Blocked URL {url!r}: {reason}"
    return None


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------

# Roles that never need a ref of their own (structure/text only).
_NO_REF_ROLES = {"none", "presentation", "inlineTextBox", "StaticText"}
# Structural roles whose ref-less subtrees are flattened during pruning are
# handled by format_snapshot; here we simply never assign them refs.
_STRUCTURAL_ROLES = {"generic", "none", "presentation"}


@dataclass
class _RefSpec:
    selector: str | None = None
    role: str | None = None
    name: str | None = None
    nth: int = 0


@dataclass
class BrowserSession:
    session_id: str
    chat_id: str
    context: object = None
    page: object = None
    created_at: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    generation: int = 0
    snapshot_url: str = ""
    refs: dict[str, _RefSpec] = field(default_factory=dict)
    tree: list[SnapshotNode] = field(default_factory=list)
    dialog_events: deque = field(default_factory=lambda: deque(maxlen=20))
    blocked_requests: list[str] = field(default_factory=list)
    popup_count: int = 0
    closed: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def touch(self) -> None:
        self.last_used = time.monotonic()

    @property
    def url(self) -> str:
        return str(getattr(self.page, "url", "") or "")

    async def title(self) -> str:
        try:
            return str(await self.page.title())  # type: ignore[union-attr]
        except Exception:
            return ""

    def invalidate_refs(self) -> None:
        self.generation += 1
        self.refs = {}
        self.tree = []
        self.snapshot_url = ""

    def _locator(self, ref: str):
        spec = self.refs.get(ref)
        if spec is None:
            raise BrowserError(
                f"Ref {ref} not found in the current snapshot (generation "
                f"{self.generation}). Call browser_snapshot again, then use a "
                "fresh ref."
            )
        if self.snapshot_url and self.url and self.url != self.snapshot_url:
            raise BrowserError(
                f"Ref {ref} belongs to an earlier page ({self.snapshot_url}); "
                f"the browser is now at {self.url}. Call browser_snapshot again."
            )
        page = self.page
        if spec.selector:
            return page.locator(spec.selector)  # type: ignore[union-attr]
        locator = page.get_by_role(spec.role, name=spec.name) if spec.name else page.get_by_role(spec.role)  # type: ignore[union-attr]
        return locator.nth(spec.nth)

    async def resolve_ref(self, ref: str):
        """Locator for `ref`, failing fast if the ref is stale.

        Without this check, acting on a ref whose element was replaced since
        the snapshot (e.g. an autocomplete re-render) hangs until the
        navigation timeout. `count()` is a cheap probe; aria-ref locators
        resolve to 0 when the element is gone.
        """
        locator = self._locator(ref)
        try:
            count = await locator.count()
        except Exception as exc:
            raise BrowserError(f"Could not resolve ref {ref}: {exc}") from exc
        if count == 0:
            raise BrowserError(
                f"Ref {ref} no longer matches any element on the page (it was "
                "replaced since the snapshot). Call browser_snapshot again, "
                "then use a fresh ref."
            )
        return locator

    async def take_snapshot(self) -> None:
        """Capture a fresh accessibility snapshot, assigning refs (generation++).

        Retries a few times: right after a navigation the aria tree can be
        momentarily empty (page still settling / restoring), and a transient
        empty snapshot must not brick the session.
        """
        self.generation += 1
        last_exc: Exception | None = None
        for _attempt in range(3):
            self.refs = {}
            self.tree = []
            try:
                self.snapshot_url = self.url
            except Exception:
                self.snapshot_url = ""
            try:
                self.tree = await self._snapshot_via_aria()
                self.touch()
                return
            except Exception as exc:
                last_exc = exc
                await asyncio.sleep(0.3)
        # Fallback: same aria snapshot scoped to <body> (works in some states
        # where the page-level call fails). NOTE: page.accessibility was
        # removed in Playwright 1.66 — do not resurrect that path.
        try:
            self.refs = {}
            self.tree = await self._snapshot_via_locator()
            self.touch()
            return
        except Exception:
            raise BrowserError(f"Snapshot failed: {last_exc}") from last_exc

    async def _snapshot_via_aria(self) -> list[SnapshotNode]:
        """Snapshot via Playwright's AI-mode aria snapshot (refs built in).

        `page.aria_snapshot_json(mode="ai")` returns the same tree as
        Playwright MCP's snapshot, with `aria-ref=<ref>` locators resolving
        each ref. (Spike finding: stamping refs onto AX backendDOMNodeIds via
        CDP DOM.setAttributeValue failed on current Chromium — backend ids
        from Accessibility.getFullAXTree are not resolvable that way.)
        """
        data = await self.page.aria_snapshot_json(mode="ai")  # type: ignore[union-attr]
        roots = self._aria_json_nodes(data)
        if not roots:
            # about:blank (e.g. navigate back past the first page) legitimately
            # has an empty tree — report it as a blank page, not a failure.
            if self.url in {"", "about:blank"}:
                return [
                    SnapshotNode(
                        role="document",
                        name="Blank page (about:blank) — nothing loaded here",
                    )
                ]
            raise BrowserError("Empty aria snapshot")
        return roots

    async def _snapshot_via_locator(self) -> list[SnapshotNode]:
        data = await self.page.locator("body").aria_snapshot_json(mode="ai")  # type: ignore[union-attr]
        roots = self._aria_json_nodes(data)
        if not roots:
            raise BrowserError("Empty aria snapshot (body locator)")
        return roots

    def _aria_json_nodes(self, data) -> list[SnapshotNode]:
        nodes: list[SnapshotNode] = []
        if isinstance(data, list):
            for item in data:
                nodes.extend(self._aria_json_nodes(item))
            return nodes
        if isinstance(data, str):
            return [SnapshotNode(role="text", name=data)]
        if not isinstance(data, dict):
            return nodes
        role = str(data.get("role") or "generic")
        name = str(data.get("name") or "")
        ref = data.get("ref")
        ref = str(ref) if ref else None
        children: list[SnapshotNode] = []
        for child in data.get("children") or []:
            children.extend(self._aria_json_nodes(child))
        text = data.get("text")
        if text and not children:
            children.append(SnapshotNode(role="text", name=str(text)))
        node = SnapshotNode(role=role, name=name, ref=ref, children=children)
        if ref:
            self.refs[ref] = _RefSpec(selector=f"aria-ref={ref}", role=role, name=name or None)
        return [node]


class _Driver:
    """Owns the Playwright connection to the Chromium container."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()

    async def _connect(self):
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            await ensure_browser_container()
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(cdp_url())
            except Exception as exc:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None
                raise BrowserUnavailable(
                    f"Could not connect to the browser at {cdp_url()}: {exc}"
                ) from exc
            return self._browser

    async def new_page_for(self, session: BrowserSession):
        browser = await self._connect()
        nav_ms = max(1, CONFIG.browser_nav_timeout_s) * 1000
        try:
            context = await browser.new_context(
                accept_downloads=False,
                viewport={"width": 1280, "height": 900},
                locale="en-US",
            )
        except Exception as exc:
            raise BrowserUnavailable(
                f"The connected Chromium refused a new browser context: {exc}"
            ) from exc
        session.context = context

        async def route_handler(route) -> None:
            url = route.request.url
            allowed, reason = await check_egress(url)
            if allowed:
                await route.continue_()
            else:
                session.blocked_requests.append(f"{url} ({reason})")
                await route.abort()

        await context.route("**/*", route_handler)

        route_web_socket = getattr(context, "route_web_socket", None)
        if route_web_socket is not None:
            async def ws_handler(ws_route) -> None:
                # Python API: `.url` property + sync connect_to_server(),
                # which auto-forwards messages in both directions.
                allowed, reason = await check_egress(ws_route.url)
                if not allowed:
                    session.blocked_requests.append(
                        f"{ws_route.url} ({reason}; websocket)"
                    )
                    await ws_route.close()
                    return
                ws_route.connect_to_server()

            try:
                await route_web_socket("**/*", ws_handler)
            except Exception:
                logger.debug("route_web_socket unavailable", exc_info=True)

        def on_dialog(dialog) -> None:
            session.dialog_events.append(str(getattr(dialog, "message", "")))
            try:
                asyncio.get_running_loop().create_task(dialog.dismiss())
            except RuntimeError:
                pass

        def on_page(new_page) -> None:
            if session.page is not None and new_page is session.page:
                return
            # The context "page" event also fires for the session's own first
            # page (created right after this handler is registered, before
            # session.page is assigned) — that one is ours, never a popup.
            if session.page is None and not getattr(session, "_seen_main_page", False):
                session._seen_main_page = True
                return
            session.popup_count += 1
            try:
                asyncio.get_running_loop().create_task(new_page.close())
            except RuntimeError:
                pass

        context.on("page", on_page)
        page = await context.new_page()
        session.page = page
        page.on("dialog", on_dialog)
        # NB: in the Python API these two setters are synchronous.
        page.set_default_timeout(nav_ms)
        page.set_default_navigation_timeout(nav_ms)
        return context, page

    async def stop(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None


class SessionRegistry:
    """In-process sessions keyed by unguessable id, owned by their chat."""

    def __init__(self, driver: _Driver | None = None, session_factory=None) -> None:
        self._driver = driver or _Driver()
        self._session_factory = session_factory
        self._sessions: dict[str, BrowserSession] = {}

    def __len__(self) -> int:
        return len(self._sessions)

    async def reap_expired(self) -> int:
        now = time.monotonic()
        ttl = max(1, CONFIG.browser_idle_ttl_s)
        expired = [
            sid
            for sid, session in self._sessions.items()
            if now - session.last_used > ttl
        ]
        for sid in expired:
            session = self._sessions.pop(sid, None)
            if session is not None:
                await self._close_session(session)
        return len(expired)

    async def _close_session(self, session: BrowserSession) -> None:
        if session.closed:
            return
        session.closed = True
        try:
            if session.context is not None:
                await session.context.close()
            elif session.page is not None:
                await session.page.close()
        except Exception:
            pass

    async def create(
        self,
        chat_id: str,
        url: str,
        *,
        wait_until: str = "load",
    ) -> BrowserSession:
        await self.reap_expired()
        cap = max(1, CONFIG.browser_max_sessions)
        if len(self._sessions) >= cap:
            raise BrowserError(
                f"Browser busy: {len(self._sessions)} session(s) already open "
                f"(limit {cap}). Close one with browser_close or wait for it "
                "to expire."
            )
        session_id = secrets.token_urlsafe(18)
        if self._session_factory is not None:
            session = await self._session_factory(chat_id, session_id)
            self._sessions[session_id] = session
            return session
        session = BrowserSession(session_id=session_id, chat_id=chat_id)
        try:
            await self._driver.new_page_for(session)
            timeout_ms = max(1, CONFIG.browser_nav_timeout_s) * 1000
            try:
                await session.page.goto(url, wait_until=wait_until, timeout=timeout_ms)  # type: ignore[union-attr]
            except Exception as exc:
                # A timed-out load with usable content is still a session;
                # a fully blank page is an error the model should retry.
                current_url = session.url
                if current_url in {"", "about:blank"}:
                    raise BrowserError(f"Could not load {url}: {exc}") from exc
                logger.info("browser goto timed out but page has content: %s", exc)
            session.snapshot_url = session.url
            await session.take_snapshot()
        except Exception:
            await self._close_session(session)
            raise
        self._sessions[session_id] = session
        return session

    async def get(self, session_id: str, chat_id: str) -> BrowserSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise BrowserError(
                f"Unknown browser session {session_id!r}. Open a page with "
                "browser_open first (sessions expire after "
                f"{CONFIG.browser_idle_ttl_s}s idle)."
            )
        ttl = max(1, CONFIG.browser_idle_ttl_s)
        if time.monotonic() - session.last_used > ttl:
            self._sessions.pop(session_id, None)
            await self._close_session(session)
            raise BrowserError(f"Browser session {session_id!r} expired after being idle.")
        if session.chat_id != chat_id:
            raise BrowserError("That browser session belongs to a different chat.")
        session.touch()
        return session

    async def close(self, session_id: str, chat_id: str) -> bool:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        if session.chat_id != chat_id:
            self._sessions[session_id] = session
            raise BrowserError("That browser session belongs to a different chat.")
        await self._close_session(session)
        return True

    async def close_all(self) -> None:
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            await self._close_session(session)
        await self._driver.stop()


SESSIONS = SessionRegistry()
