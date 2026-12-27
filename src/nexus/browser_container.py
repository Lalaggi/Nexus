"""Lifecycle for the long-lived Chromium container behind the browser tools."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from .config import CONFIG
from .tools.sandbox import podman_command, sandbox_account

logger = logging.getLogger(__name__)

CONTAINER_NAME = "nexus-browser"
# Chromium binds CDP to container-loopback (9222); the image runs a tiny
# forwarder on container port 9223 (browser/cdp_forwarder.py) that Podman
# publishes on host loopback.
_CONTAINER_PORT = 9223
_STATUS_CACHE: tuple[float, dict] | None = None
_ENSURE_LOCK = asyncio.Lock()


class BrowserUnavailable(RuntimeError):
    """The browser container cannot be started or reached."""


def cdp_url() -> str:
    return f"http://127.0.0.1:{CONFIG.browser_cdp_port}"


def _build_browser_command(
    prefix: list[str],
    *,
    name: str = CONTAINER_NAME,
    image: str | None = None,
    uid: int = 1000,
    gid: int = 1000,
) -> list[str]:
    """Build the ``podman run -d`` argv for the browser container (pure; testable).

    Mirrors the sandbox hardening flags, adjusted for a long-lived browser:
    no bind mounts at all, CDP published on loopback only, tmpfs sized for a
    Chromium profile plus page scratch. DNS resolvers match the sandbox's.
    """
    network_args: list[str] = []
    for resolver in CONFIG.sandbox_dns.split(","):
        if resolver.strip():
            network_args += ["--dns", resolver.strip()]
    return [
        *prefix,
        "run",
        "-d",
        "--name",
        name,
        "--pull=never",
        *network_args,
        "--restart=no",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=512m,mode=1777",
        f"--memory={CONFIG.browser_memory}",
        f"--memory-swap={CONFIG.browser_memory}",
        f"--cpus={CONFIG.browser_cpus}",
        "--pids-limit=256",
        "--ulimit",
        "nofile=512:512",
        f"--userns=keep-id:uid={uid},gid={gid}",
        "--user",
        f"{uid}:{gid}",
        "--hostname",
        "nexus-browser",
        "--init",
        "-p",
        f"127.0.0.1:{CONFIG.browser_cdp_port}:{_CONTAINER_PORT}",
        "-e",
        "HOME=/tmp",
        "-e",
        "XDG_CACHE_HOME=/tmp/.cache",
        *(
            ["-e", "NEXUS_BROWSER_NO_SANDBOX=1"]
            if CONFIG.browser_no_sandbox
            else []
        ),
        image or CONFIG.browser_image,
    ]


# Every podman call runs from "/": in dedicated mode `sudo -u sandbox` runs
# the wrapper in the caller's working directory and fails with "cannot
# chdir" when the sandbox account cannot traverse it (the app lives in the
# app user's 0700 home). Same fix as tools/sandbox.py (_PODMAN_CWD); all
# paths podman sees here are absolute, so this is safe in dev mode too.
_PODMAN_CWD = "/"


def _run_sync(prefix: list[str], args: list[str], timeout: float = 30.0) -> str:
    import subprocess

    completed = subprocess.run(
        [*prefix, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        cwd=_PODMAN_CWD,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise BrowserUnavailable(detail or f"podman {' '.join(args)} failed")
    return completed.stdout.strip()


def _container_state(prefix: list[str]) -> str | None:
    """Return the container's status (`running`, `exited`, …) or None if absent."""
    import subprocess

    try:
        completed = subprocess.run(
            [*prefix, "inspect", "--format", "{{.State.Status}}", CONTAINER_NAME],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            cwd=_PODMAN_CWD,
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _image_exists(prefix: list[str]) -> bool:
    import subprocess

    try:
        completed = subprocess.run(
            [*prefix, "image", "exists", CONFIG.browser_image],
            capture_output=True,
            timeout=20,
            check=False,
            cwd=_PODMAN_CWD,
        )
    except Exception:
        return False
    return completed.returncode == 0


async def _cdp_healthy(timeout: float = 3.0) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(f"{cdp_url()}/json/version")
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else None
    except Exception:
        return None


async def ensure_browser_container() -> dict:
    """Start (or reuse) the browser container and confirm CDP answers.

    Returns the CDP `/json/version` payload. Raises BrowserUnavailable with
    an actionable message when the feature is disabled, Podman/image is
    missing, or Chromium does not come up.
    """
    if not CONFIG.browser_enabled:
        raise BrowserUnavailable(
            "The browser tools are disabled (ASSISTANT_BROWSER_ENABLED is false)."
        )
    healthy = await _cdp_healthy()
    if healthy is not None:
        return healthy
    async with _ENSURE_LOCK:
        healthy = await _cdp_healthy()
        if healthy is not None:
            return healthy
        prefix = podman_command()
        if not prefix:
            raise BrowserUnavailable("Podman is not installed, so the browser cannot start.")
        if not await asyncio.to_thread(_image_exists, prefix):
            raise BrowserUnavailable(
                "The browser image is missing. Run ./scripts/build-browser.sh first."
            )
        account = sandbox_account()
        uid = account.pw_uid if account else 1000
        gid = account.pw_gid if account else 1000
        state = await asyncio.to_thread(_container_state, prefix)
        try:
            if state is None:
                command = _build_browser_command(prefix, uid=uid, gid=gid)
                await asyncio.to_thread(_run_sync, prefix, command[len(prefix) :], 60.0)
            elif state != "running":
                await asyncio.to_thread(_run_sync, prefix, ["start", CONTAINER_NAME], 30.0)
        except BrowserUnavailable as exc:
            raise BrowserUnavailable(f"Could not start the browser container: {exc}") from exc
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            healthy = await _cdp_healthy()
            if healthy is not None:
                return healthy
            await asyncio.sleep(0.5)
        raise BrowserUnavailable(
            "The browser container started but Chromium's CDP endpoint did not "
            f"answer at {cdp_url()}. Check `podman logs {CONTAINER_NAME}`."
        )


async def stop_browser_container() -> None:
    """Remove the browser container (app shutdown / maintenance). Sessions die with it."""
    prefix = podman_command()
    if not prefix:
        return
    try:
        await asyncio.to_thread(_run_sync, prefix, ["rm", "-f", CONTAINER_NAME], 30.0)
    except Exception:  # best effort — a missing container is success here
        pass


async def browser_status() -> dict:
    """Health snapshot for Settings → Stats, mirroring `sandbox_status`'s shape."""
    global _STATUS_CACHE
    now = time.monotonic()
    if _STATUS_CACHE is not None and now - _STATUS_CACHE[0] < 10:
        return _STATUS_CACHE[1]
    result = await asyncio.to_thread(_browser_status_uncached)
    _STATUS_CACHE = (time.monotonic(), result)
    return result


def _browser_status_uncached() -> dict:
    shared = {
        "image_name": CONFIG.browser_image,
        "cdp_port": CONFIG.browser_cdp_port,
        "enabled": CONFIG.browser_enabled,
    }
    if not CONFIG.browser_enabled:
        return {
            "available": False,
            "podman": False,
            "image": False,
            "running": False,
            "mode": "disabled",
            **shared,
            "detail": (
                "Browser tools are disabled. Set ASSISTANT_BROWSER_ENABLED=true "
                "and run ./scripts/build-browser.sh to enable them."
            ),
        }
    prefix = podman_command()
    account = sandbox_account()
    if account and prefix and prefix[0].endswith("sudo"):
        isolation = "dedicated"
        mode = f"dedicated user {account.pw_name}"
    elif prefix:
        mode = "current user (development mode)"
        isolation = "development"
    else:
        mode = "unavailable"
        isolation = "development"
    base = {"mode": mode, "isolation": isolation, "warning": None, **shared}
    if not prefix:
        return {
            "available": False,
            "podman": False,
            "image": False,
            "running": False,
            **base,
            "detail": "Podman is not installed.",
        }
    try:
        image = _image_exists(prefix)
        running = _container_state(prefix) == "running"
        return {
            "available": image,
            "podman": True,
            "image": image,
            "running": running,
            **base,
            "detail": (
                f"Browser ready ({mode}); Chromium {'is running' if running else 'starts on first use'}."
                if image
                else "Podman is installed but the browser image is missing. "
                "Run ./scripts/build-browser.sh."
            ),
        }
    except Exception as exc:
        return {
            "available": False,
            "podman": True,
            "image": False,
            "running": False,
            **base,
            "detail": f"Could not query Podman: {exc}",
        }
