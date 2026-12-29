"""Unit tests for browser snapshot formatting, egress guard, and registry."""

from __future__ import annotations

import time

import pytest

from nexus import browser_container, browser_sessions
from nexus.browser_sessions import (
    BrowserSession,
    SessionRegistry,
    SnapshotNode,
    check_egress,
    format_snapshot,
    validate_open_url,
)
from nexus.config import CONFIG


@pytest.fixture(autouse=True)
def _clear_caches(monkeypatch):
    browser_sessions._DNS_CACHE.clear()
    monkeypatch.setattr(browser_container, "_STATUS_CACHE", None)


def _tree() -> list[SnapshotNode]:
    return [
        SnapshotNode(
            role="generic",
            ref="e2",
            children=[
                SnapshotNode(role="heading", name="Rendered by JavaScript", ref="e3"),
                SnapshotNode(role="button", name="Reveal", ref="e4"),
                SnapshotNode(
                    role="generic",
                    ref="e5",
                    children=[
                        SnapshotNode(role="text", name="Name"),
                        SnapshotNode(role="textbox", name="Name", ref="e6"),
                    ],
                ),
                SnapshotNode(role="link", name="Static link", ref="e7"),
            ],
        )
    ]


def test_format_snapshot_basic():
    result = format_snapshot(_tree(), generation=3)
    assert not result.truncated
    assert result.generation == 3
    assert '- heading "Rendered by JavaScript" [level=1]' not in result.text  # no level in our nodes
    assert '- heading "Rendered by JavaScript" [ref=e3]' in result.text
    assert '- button "Reveal" [ref=e4]' in result.text
    assert "- textbox \"Name\" [ref=e6]" in result.text
    assert "- text: Name" in result.text


def test_format_snapshot_depth():
    result = format_snapshot(_tree(), max_depth=0)
    assert result.text.strip().startswith("- generic [ref=e2] …")
    assert "Reveal" not in result.text
    # depth=1 expands the root's children but not grandchildren containers
    shallow = format_snapshot(_tree(), max_depth=1)
    assert "Reveal" in shallow.text
    assert "textbox" not in shallow.text


def test_format_snapshot_target_subtree():
    result = format_snapshot(_tree(), target_ref="e5")
    assert "textbox" in result.text
    assert "heading" not in result.text


def test_format_snapshot_target_missing_raises():
    with pytest.raises(browser_sessions.BrowserError, match="not in the current snapshot"):
        format_snapshot(_tree(), target_ref="e99")


def test_format_snapshot_find():
    result = format_snapshot(_tree(), find="reveal")
    assert "e4" in result.text
    assert "textbox" not in result.text


def test_format_snapshot_find_regex_and_no_match():
    result = format_snapshot(_tree(), find_regex=r"(?i)stat.*link")
    assert "e7" in result.text
    none = format_snapshot(_tree(), find="does-not-exist")
    assert "No match" in none.text


def test_format_snapshot_truncates_with_footer():
    big = [
        SnapshotNode(role="generic", ref="e1", children=[
            SnapshotNode(role="text", name="x" * 5000),
            SnapshotNode(role="button", name="B", ref="e2"),
        ])
    ]
    result = format_snapshot(big, max_chars=300)
    assert result.truncated
    assert len(result.text) <= 300
    assert "truncated" in result.text
    assert result.total_chars > 300


def test_aria_json_nodes_assign_aria_refs():
    session = BrowserSession(session_id="s1", chat_id="c1")
    data = [
        {
            "role": "generic",
            "ref": "e2",
            "children": [
                {"role": "button", "name": "Reveal", "ref": "e4"},
                {"role": "paragraph", "ref": "e8", "text": "API: fixture-data"},
                "loose text",
            ],
        }
    ]
    roots = session._aria_json_nodes(data)
    assert session.refs["e4"].selector == "aria-ref=e4"
    rendered = format_snapshot(roots).text
    assert '- button "Reveal" [ref=e4]' in rendered
    assert "- text: API: fixture-data" in rendered
    assert "- text: loose text" in rendered


# --- egress guard ------------------------------------------------------------


def _fake_resolver(mapping):
    def resolve(host, port):
        return mapping[host]
    return resolve


async def test_egress_allows_public(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    monkeypatch.setattr(
        browser_sessions, "_resolve_all", _fake_resolver({"example.com": ["93.184.216.34"]})
    )
    ok, _ = await check_egress("https://example.com/page")
    assert ok


async def test_egress_blocks_private_hostname(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    monkeypatch.setattr(
        browser_sessions, "_resolve_all", _fake_resolver({"evil.example": ["10.0.0.5"]})
    )
    ok, reason = await check_egress("http://evil.example/")
    assert not ok and "Private" in reason


async def test_egress_blocks_mixed_answers(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    monkeypatch.setattr(
        browser_sessions,
        "_resolve_all",
        _fake_resolver({"mixed.example": ["93.184.216.34", "192.168.1.1"]}),
    )
    ok, _ = await check_egress("http://mixed.example/")
    assert not ok


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8848/",
        "http://router.local/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data",
        "https://user:pass@example.com/",
        "file:///etc/passwd",
        "data:text/html,hi",
    ],
)
async def test_egress_blocks_unsafe_urls(monkeypatch, url):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    ok, _ = await check_egress(url)
    assert not ok


async def test_egress_test_origin_escape_hatch(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    monkeypatch.setattr(CONFIG, "browser_allow_private_for_tests", True)
    monkeypatch.setattr(CONFIG, "browser_test_origins", "http://127.0.0.1:51999")
    ok, _ = await check_egress("http://127.0.0.1:51999/js")
    assert ok  # PYTEST_CURRENT_TEST is set by pytest
    blocked, _ = await check_egress("http://127.0.0.1:52000/secret")
    assert not blocked


async def test_validate_open_url(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_block_private_egress", True)
    assert await validate_open_url("http://127.0.0.1:9/secret") is not None
    assert await validate_open_url("ftp://example.com/") is not None
    assert await validate_open_url("") is not None
    monkeypatch.setattr(
        browser_sessions, "_resolve_all", _fake_resolver({"example.com": ["93.184.216.34"]})
    )
    assert await validate_open_url("https://example.com/") is None


# --- container argv ------------------------------------------------------------


def test_browser_podman_calls_run_from_root_dir(monkeypatch):
    """Podman must run from / — sudo -u cannot chdir into a 0700 home
    (mirrors the sandbox fix in tools/sandbox.py)."""
    from types import SimpleNamespace

    seen: list[dict] = []

    def fake_run(args, **kwargs):
        seen.append({"args": args, "cwd": kwargs.get("cwd")})
        return SimpleNamespace(returncode=0, stdout="running\n", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert browser_container._image_exists(["podman"]) is True
    assert browser_container._container_state(["podman"]) == "running"
    browser_container._run_sync(["podman"], ["ps"])
    assert seen and all(c["cwd"] == "/" for c in seen)


def test_browser_container_argv_hardening(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_cdp_port", 9223)
    monkeypatch.setattr(CONFIG, "browser_no_sandbox", False)
    argv = browser_container._build_browser_command(["podman"], uid=1001, gid=1001)
    joined = " ".join(argv)
    assert "127.0.0.1:9223:9223" in joined  # loopback-only publish
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--read-only" in argv
    assert "--restart=no" in argv
    assert not any(a in argv for a in ("-v", "--mount"))
    assert argv[-1] == CONFIG.browser_image
    assert "NEXUS_BROWSER_NO_SANDBOX" not in joined


def test_browser_container_argv_no_sandbox(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_no_sandbox", True)
    argv = browser_container._build_browser_command(["podman"])
    assert "NEXUS_BROWSER_NO_SANDBOX=1" in " ".join(argv)


def test_browser_podman_command_uses_separate_storage(monkeypatch, tmp_path):
    """The browser must not share the code sandbox's Podman storage."""
    from types import SimpleNamespace

    fake_account = SimpleNamespace(
        pw_name="sandbox", pw_uid=1001, pw_gid=1003, pw_dir="/srv/nexus-sandbox"
    )
    monkeypatch.setattr(CONFIG, "browser_storage_run_root", None)

    # Dedicated mode: sudo/wrapper prefix + browser root under sandbox home.
    monkeypatch.setattr(CONFIG, "browser_storage_root", "~/br/storage")
    monkeypatch.setattr(
        browser_container,
        "podman_command",
        lambda: ["/usr/bin/sudo", "-n", "-u", "sandbox", "/usr/local/bin/nexus-sandbox-podman"],
    )
    monkeypatch.setattr(browser_container, "sandbox_account", lambda: fake_account)
    prefix = browser_container.browser_podman_command()
    assert prefix[prefix.index("--root") + 1] == "/srv/nexus-sandbox/br/storage"
    assert prefix[prefix.index("--runroot") + 1] == "/run/user/1001/nexus-browser-containers"
    assert "--storage-driver" not in prefix  # dedicated mode: Podman default

    # Development mode: current user's podman, browser root, sandbox driver.
    monkeypatch.setattr(CONFIG, "browser_storage_root", str(tmp_path / "bstorage"))
    monkeypatch.setattr(CONFIG, "browser_storage_run_root", str(tmp_path / "brun"))
    monkeypatch.setattr(
        browser_container,
        "podman_command",
        lambda: ["podman", "--root", "/x/sandbox-storage", "--storage-driver", "vfs"],
    )
    monkeypatch.setattr(browser_container, "sandbox_account", lambda: None)
    prefix = browser_container.browser_podman_command()
    assert prefix[prefix.index("--root") + 1] == str(tmp_path / "bstorage")
    assert prefix[prefix.index("--storage-driver") + 1] == CONFIG.sandbox_storage_driver
    assert "/x/sandbox-storage" not in prefix


def test_container_state_uses_container_inspect(monkeypatch):
    """Bare `inspect` resolves to the same-named image; force containers."""
    from types import SimpleNamespace

    seen: list[list[str]] = []

    def fake_run(args, **kwargs):
        seen.append(list(args))
        return SimpleNamespace(returncode=0, stdout="exited\n", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    assert browser_container._container_state(["podman"]) == "exited"
    assert seen and "container" in seen[0] and seen[0].index("container") < seen[0].index("inspect")


def _patch_ensure_common(monkeypatch, cdp_answers):
    answers = iter(cdp_answers)

    async def fake_cdp(timeout: float = 3.0):
        return next(answers, {"Browser": "fake"})

    monkeypatch.setattr(CONFIG, "browser_enabled", True)
    monkeypatch.setattr(browser_container, "_CDP_WAIT_S", 0.05)
    monkeypatch.setattr(browser_container, "_CDP_POLL_S", 0.01)
    monkeypatch.setattr(browser_container, "_cdp_healthy", fake_cdp)
    monkeypatch.setattr(browser_container, "browser_podman_command", lambda: ["podman"])
    monkeypatch.setattr(browser_container, "_image_exists", lambda prefix: True)
    monkeypatch.setattr(browser_container, "sandbox_account", lambda: None)


async def test_ensure_recovers_from_name_in_use_orphan(monkeypatch):
    """Regression: name taken by a container inspect cannot see (orphaned
    storage record) must be cleared with rm -f and retried, not fail every
    subsequent browser_open with 'Browser unavailable'."""
    _patch_ensure_common(monkeypatch, [None, None, {"Browser": "fake"}])
    monkeypatch.setattr(browser_container, "_container_state", lambda prefix: None)
    calls: list[list[str]] = []

    def fake_run_sync(prefix, args, timeout=30.0):
        calls.append(list(args))
        if args[0] == "run" and sum(1 for c in calls if c[0] == "run") == 1:
            raise browser_container.BrowserUnavailable(
                'Error: creating container storage: the container name '
                '"nexus-browser" is already in use by 385a1f9e. You have to '
                "remove that container to be able to reuse that name"
            )
        return "cid"

    monkeypatch.setattr(browser_container, "_run_sync", fake_run_sync)
    result = await browser_container.ensure_browser_container()
    assert result == {"Browser": "fake"}
    assert sum(1 for c in calls if c[0] == "run") == 2
    assert any(c[0] == "rm" for c in calls)


async def test_ensure_recreates_exited_container(monkeypatch):
    """A stopped container is recreated fresh, not `podman start`ed stale."""
    _patch_ensure_common(monkeypatch, [None, None, {"Browser": "fake"}])
    monkeypatch.setattr(browser_container, "_container_state", lambda prefix: "exited")
    calls: list[str] = []
    monkeypatch.setattr(
        browser_container, "_remove_container_sync", lambda prefix: calls.append("rm")
    )
    monkeypatch.setattr(
        browser_container,
        "_create_container_sync",
        lambda prefix, uid, gid: calls.append("run"),
    )
    result = await browser_container.ensure_browser_container()
    assert result == {"Browser": "fake"}
    assert calls == ["rm", "run"]


async def test_ensure_recreates_wedged_running_container(monkeypatch):
    """Running container whose CDP never answers is recreated once."""
    _patch_ensure_common(monkeypatch, [])
    monkeypatch.setattr(browser_container, "_container_state", lambda prefix: "running")
    calls: list[str] = []
    state = {"recreated": False}

    async def fake_cdp(timeout: float = 3.0):
        return {"Browser": "fake"} if state["recreated"] else None

    def fake_create(prefix, uid, gid):
        calls.append("run")
        state["recreated"] = True

    monkeypatch.setattr(browser_container, "_cdp_healthy", fake_cdp)
    monkeypatch.setattr(
        browser_container, "_remove_container_sync", lambda prefix: calls.append("rm")
    )
    monkeypatch.setattr(browser_container, "_create_container_sync", fake_create)
    result = await browser_container.ensure_browser_container()
    assert result == {"Browser": "fake"}
    assert calls == ["rm", "run"]


async def test_browser_status_disabled(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_enabled", False)
    status = await browser_container.browser_status()
    assert status["available"] is False
    assert status["enabled"] is False
    assert "ASSISTANT_BROWSER_ENABLED" in status["detail"]


# --- registry (fake sessions) ---------------------------------------------------


async def _fake_factory(chat_id, session_id):
    return BrowserSession(session_id=session_id, chat_id=chat_id)


async def test_registry_cap_ownership_expiry(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_max_sessions", 1)
    monkeypatch.setattr(CONFIG, "browser_idle_ttl_s", 100)
    registry = SessionRegistry(session_factory=_fake_factory)
    first = await registry.create("chat-a", "http://example.com")
    with pytest.raises(browser_sessions.BrowserError, match="Browser busy"):
        await registry.create("chat-a", "http://example.com")
    with pytest.raises(browser_sessions.BrowserError, match="different chat"):
        await registry.get(first.session_id, "chat-b")
    got = await registry.get(first.session_id, "chat-a")
    assert got is first
    first.last_used = time.monotonic() - 1000
    with pytest.raises(browser_sessions.BrowserError, match="expired"):
        await registry.get(first.session_id, "chat-a")
    assert len(registry) == 0


async def test_registry_close_idempotent(monkeypatch):
    monkeypatch.setattr(CONFIG, "browser_max_sessions", 2)
    registry = SessionRegistry(session_factory=_fake_factory)
    session = await registry.create("chat-a", "http://example.com")
    assert await registry.close(session.session_id, "chat-a") is True
    assert session.closed is True
    assert await registry.close(session.session_id, "chat-a") is False
