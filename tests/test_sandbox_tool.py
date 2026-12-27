"""Tests for the sandbox tool precondition logic (no real Podman)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nexus.config import CONFIG
from nexus.tools.base import ToolContext
from nexus.tools import sandbox as sandbox_module


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(CONFIG, "home", home)
    for area in ("useruploads", "outputs", ".workspaces"):
        (home / area / "c").mkdir(parents=True)
    return ToolContext(chat_id="c", db=None)  # type: ignore[arg-type]


def _disable_podman(monkeypatch):
    monkeypatch.setattr(sandbox_module, "podman_command", lambda: None)
    monkeypatch.setattr(
        sandbox_module, "sandbox_status", lambda: {"available": False, "image": False}
    )


async def test_empty_command_rejected(ctx):
    result = await sandbox_module.run_sandbox(ctx, {"command": ""})
    assert result.ok is False
    assert "required" in result.content


async def test_command_too_large_rejected(ctx):
    result = await sandbox_module.run_sandbox(ctx, {"command": "x" * 500_000})
    assert result.ok is False
    assert "too large" in result.content


async def test_sandbox_disabled(ctx, monkeypatch):
    monkeypatch.setattr(CONFIG, "sandbox_enabled", False)
    result = await sandbox_module.run_sandbox(ctx, {"command": "echo hi"})
    assert result.ok is False
    assert "disabled" in result.content


async def test_private_ip_blocked(ctx, monkeypatch):
    monkeypatch.setattr(CONFIG, "sandbox_block_private_ips", True)
    result = await sandbox_module.run_sandbox(ctx, {"command": "curl http://10.0.0.1/"})
    assert result.ok is False
    assert "private" in result.content.lower()


async def test_network_recon_blocked(ctx, monkeypatch):
    monkeypatch.setattr(CONFIG, "sandbox_block_private_ips", True)
    result = await sandbox_module.run_sandbox(ctx, {"command": "ip route"})
    assert result.ok is False
    assert "reconnaissance" in result.content.lower()


async def test_no_podman_unavailable(ctx, monkeypatch):
    _disable_podman(monkeypatch)
    result = await sandbox_module.run_sandbox(ctx, {"command": "echo hi"})
    assert result.ok is False
    assert "unavailable" in result.content


async def test_image_missing_not_ready(ctx, monkeypatch):
    monkeypatch.setattr(
        sandbox_module, "podman_command", lambda: ["podman"]
    )
    monkeypatch.setattr(
        sandbox_module, "sandbox_status", lambda: _fake_status()
    )

    async def _fake_status():
        return {"available": False, "image": False}

    result = await sandbox_module.run_sandbox(ctx, {"command": "echo hi"})
    assert result.ok is False
    assert "not ready" in result.content


def test_podman_path_returns_none_when_missing(monkeypatch):
    monkeypatch.setattr(sandbox_module.shutil, "which", lambda name: None)
    assert sandbox_module.podman_path() is None


def test_sandbox_account_returns_none_for_unknown(monkeypatch):
    monkeypatch.setattr(CONFIG, "sandbox_account", "does-not-exist")
    assert sandbox_module.sandbox_account() is None


class _FakeDb:
    async def get_setting(self, key, default=""):
        return default


async def test_ctx_db_get_setting_default(ctx):
    ctx.db = _FakeDb()
    assert await ctx.db.get_setting("github_pat") == ""


def _build_argv(tmp_path, **overrides):
    kwargs = dict(
        prefix=["podman"],
        name="nexus-sbx-test",
        network_args=[],
        extra_env=[],
        workspace=tmp_path / "ws",
        uploads=tmp_path / "up",
        outputs=tmp_path / "out",
        uid=1000,
        gid=1000,
        scratch_dir="/workspace/.tmp/run-test",
        command_text="echo hi",
    )
    kwargs.update(overrides)
    return sandbox_module._build_podman_command(**kwargs)


def test_builder_puts_scratch_on_workspace_not_tmpfs(tmp_path):
    argv = _build_argv(tmp_path)

    def env_value(name):
        matches = [a for a in argv if a.startswith(f"{name}=")]
        assert matches, f"{name} not set in argv"
        return matches[0].split("=", 1)[1]

    assert env_value("TMPDIR") == "/workspace/.tmp/run-test"
    assert env_value("TMP") == "/workspace/.tmp/run-test"
    assert env_value("TEMP") == "/workspace/.tmp/run-test"
    assert env_value("XDG_CACHE_HOME") == "/workspace/.tmp/cache"
    assert env_value("MPLCONFIGDIR") == "/workspace/.tmp/matplotlib"
    assert env_value("PIP_NO_CACHE_DIR") == "1"
    assert env_value("HOME") == "/tmp"
    assert "/tmp:rw,nosuid,nodev,size=256m,mode=1777" in argv


def test_builder_tmpfs_size_from_config(tmp_path, monkeypatch):
    monkeypatch.setattr(CONFIG, "sandbox_tmpfs_size", "512m")
    argv = _build_argv(tmp_path)
    assert "/tmp:rw,nosuid,nodev,size=512m,mode=1777" in argv

    monkeypatch.setattr(CONFIG, "sandbox_tmpfs_size", "nonsense")
    argv = _build_argv(tmp_path)
    assert "/tmp:rw,nosuid,nodev,size=256m,mode=1777" in argv


@pytest.mark.parametrize(
    "command",
    [
        "cat /proc/mounts",
        "cat /proc/self/mounts",
        "cat /proc/1/mounts",
        "lsblk",
        "mount",
        "umount /workspace",
        "cat /proc/partitions",
    ],
)
def test_recon_patterns_blocked(command):
    assert sandbox_module._network_recon_patterns(command)


def test_df_is_not_blocked():
    assert sandbox_module._network_recon_patterns("df -h") == []


def test_snapshot_excludes_tmp(tmp_path):
    (tmp_path / ".tmp" / "run-x").mkdir(parents=True)
    (tmp_path / ".tmp" / "run-x" / "scratch").write_text("x")
    (tmp_path / "keep.txt").write_text("y")

    state = sandbox_module._snapshot(tmp_path, exclude_top=".tmp")

    assert any(str(p).endswith("keep.txt") for p in state)
    assert not any(".tmp" in p for p in state)


def _fake_run_ok(*_args, **_kwargs):
    return SimpleNamespace(returncode=0, stdout="podman version 5.0\n")


def test_status_runs_podman_from_root_dir(monkeypatch):
    """Podman must be invoked from / — sudo -u cannot chdir into the app
    user's 0700 home, so the inherited working directory breaks the
    dedicated wrapper with "cannot chdir" before podman even starts."""
    seen: list[dict[str, object]] = []

    def fake_run(args, **kwargs):
        seen.append({"args": args, "cwd": kwargs.get("cwd")})
        return SimpleNamespace(returncode=0, stdout="podman version 5.0\n")

    monkeypatch.setattr(sandbox_module, "podman_command", lambda: ["podman"])
    monkeypatch.setattr(sandbox_module, "sandbox_account", lambda: None)
    monkeypatch.setattr("subprocess.run", fake_run)

    status = sandbox_module._sandbox_status_uncached()

    assert status["isolation"] == "development"
    assert len(seen) == 2  # `image exists` probe + `--version`
    assert {tuple(c["args"][:2]) for c in seen} == {("podman", "image"), ("podman", "--version")}
    assert all(c["cwd"] == "/" for c in seen)


class _FakeProc:
    def __init__(self) -> None:
        self.returncode = 0

    async def communicate(self):
        return b"hello\n", b""

    def kill(self) -> None:
        pass

    async def wait(self) -> None:
        return None


async def test_run_sandbox_invokes_podman_from_root_dir(ctx, monkeypatch):
    monkeypatch.setattr(sandbox_module, "podman_command", lambda: ["podman"])

    async def fake_status():
        return {"available": True, "image": True}

    monkeypatch.setattr(sandbox_module, "sandbox_status", fake_status)
    ctx.db = _FakeDb()
    seen: dict[str, object] = {}

    async def fake_exec(*args, **kwargs):
        seen["args"] = args
        seen["cwd"] = kwargs.get("cwd")
        return _FakeProc()

    monkeypatch.setattr(sandbox_module.asyncio, "create_subprocess_exec", fake_exec)

    result = await sandbox_module.run_sandbox(ctx, {"command": "echo hi"})

    assert result.ok is True
    assert seen["cwd"] == "/"
    assert seen["args"][0] == "podman"


def test_status_dedicated_mode(monkeypatch):
    monkeypatch.setattr(
        sandbox_module,
        "podman_command",
        lambda: ["sudo", "-n", "-u", "sandbox", "/usr/local/bin/nexus-sandbox-podman"],
    )
    monkeypatch.setattr(
        sandbox_module,
        "sandbox_account",
        lambda: SimpleNamespace(pw_name="sandbox", pw_uid=999, pw_gid=999),
    )
    monkeypatch.setattr("subprocess.run", _fake_run_ok)

    status = sandbox_module._sandbox_status_uncached()

    assert status["isolation"] == "dedicated"
    assert status["storage_capped"] is True
    assert status["warning"] is None


def test_status_partial_mode_warns(monkeypatch):
    monkeypatch.setattr(sandbox_module, "podman_command", lambda: ["podman"])
    monkeypatch.setattr(
        sandbox_module,
        "sandbox_account",
        lambda: SimpleNamespace(pw_name="sandbox", pw_uid=999, pw_gid=999),
    )
    monkeypatch.setattr("subprocess.run", _fake_run_ok)

    status = sandbox_module._sandbox_status_uncached()

    assert status["isolation"] == "partial"
    assert status["storage_capped"] is False
    assert "wrapper" in status["warning"]


def test_status_development_mode_warns(monkeypatch):
    monkeypatch.setattr(sandbox_module, "podman_command", lambda: ["podman"])
    monkeypatch.setattr(sandbox_module, "sandbox_account", lambda: None)
    monkeypatch.setattr("subprocess.run", _fake_run_ok)

    status = sandbox_module._sandbox_status_uncached()

    assert status["isolation"] == "development"
    assert "host" in status["warning"]
