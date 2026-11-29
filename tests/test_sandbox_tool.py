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
