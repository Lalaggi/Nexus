"""Lifecycle for the long-lived Chromium container behind the browser tools."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path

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


def _expand_storage_root(raw: str, home: Path) -> Path:
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]
    if raw.startswith("/"):
        return Path(raw)
    return home / raw


def browser_podman_command() -> list[str] | None:
    """Podman prefix for the browser container, in its OWN storage.

    The browser is long-lived infrastructure owned by the app; the code
    sandbox is ephemeral containers driven by model code. Sharing one
    libpod database/storage with the sandbox let a sandbox-side divergence
    (container record lost from the DB while containers/storage kept the
    name, e.g. across an unclean reboot) permanently brick the browser,
    and sandbox storage maintenance could take the browser with it. The
    browser therefore gets a dedicated storage root/runroot under whichever
    account runs Podman (the sandbox account in dedicated mode, the current
    user in development mode), keeping the sandbox's graph-driver policy
    in each mode (Podman default in dedicated mode, the configured
    `sandbox_storage_driver` in development mode).
    """
    base = podman_command()
    if not base:
        return None
    account = sandbox_account()
    if base[0].endswith("sudo") and account is not None:
        root = _expand_storage_root(CONFIG.browser_storage_root, Path(account.pw_dir))
        runroot = (
            CONFIG.browser_storage_run_root
            or f"/run/user/{account.pw_uid}/nexus-browser-containers"
        )
        return [*base, "--root", str(root), "--runroot", runroot]
    root = _expand_storage_root(
        CONFIG.browser_storage_root, Path(os.path.expanduser("~"))
    )
    runroot = (
        CONFIG.browser_storage_run_root
        or f"/run/user/{os.getuid()}/nexus-browser-containers"
    )
    for directory in (root, Path(runroot)):
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # Podman will surface a clear error if it cannot use these.
    return [
        base[0],
        "--root",
        str(root),
        "--runroot",
        runroot,
        "--storage-driver",
        CONFIG.sandbox_storage_driver,
    ]


def _run_sync(prefix: list[str], args: list[str], timeout: float = 30.0) -> str:
    import subprocess

    try:
        completed = subprocess.run(
            [*prefix, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            cwd=_PODMAN_CWD,
        )
    except subprocess.TimeoutExpired as exc:
        raise BrowserUnavailable(
            f"podman {' '.join(args)} timed out after {timeout:g}s"
        ) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise BrowserUnavailable(detail or f"podman {' '.join(args)} failed")
    return completed.stdout.strip()


def _container_state(prefix: list[str]) -> str | None:
    """Return the container's status (`running`, `exited`, …) or None if absent.

    Uses `container inspect`, not bare `inspect`: bare inspect falls back to
    images when no container matches, and the image is named
    `localhost/nexus-browser:latest` — the same name — so an absent container
    template-errors on `.State` instead of cleanly reporting absence.
    """
    import subprocess

    try:
        completed = subprocess.run(
            [*prefix, "container", "inspect", "--format", "{{.State.Status}}", CONTAINER_NAME],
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


def _remove_container_sync(prefix: list[str]) -> None:
    """Best-effort `podman rm -f` of the browser container.

    A missing container is success here. This also clears the orphaned case
    where libpod's database lost the container row (seen after an unclean
    shutdown/reboot) but containers/storage still holds the name record:
    `ps`/`inspect` can't see such a container, yet `podman run --name` fails
    with "already in use", while `rm -f` still removes the storage record.
    """
    try:
        _run_sync(prefix, ["rm", "-f", CONTAINER_NAME], timeout=30.0)
    except Exception:
        pass


def _create_container_sync(prefix: list[str], uid: int, gid: int) -> None:
    """Create and start the browser container, recovering from a taken name.

    On "name already in use" (a container `inspect` could not see — see
    `_remove_container_sync` — or one created concurrently), remove the
    holder and retry once instead of failing every later attempt.
    """
    command = _build_browser_command(prefix, uid=uid, gid=gid)
    args = command[len(prefix):]
    try:
        _run_sync(prefix, args, timeout=60.0)
        return
    except BrowserUnavailable as exc:
        if "already in use" not in str(exc):
            raise BrowserUnavailable(f"Could not start the browser container: {exc}") from exc
        logger.warning(
            "Browser container name %r is taken by a container inspect cannot "
            "see; removing it and retrying",
            CONTAINER_NAME,
        )
    _remove_container_sync(prefix)
    try:
        _run_sync(prefix, args, timeout=60.0)
    except BrowserUnavailable as exc:
        raise BrowserUnavailable(f"Could not start the browser container: {exc}") from exc


# How long to wait for Chromium's CDP endpoint after (re)starting the
# container, and how often to poll. Module-level so tests can shrink them.
_CDP_WAIT_S = 30.0
_CDP_POLL_S = 0.5


async def _wait_for_cdp(timeout_s: float | None = None) -> dict | None:
    if timeout_s is None:
        timeout_s = _CDP_WAIT_S
    deadline = time.monotonic() + timeout_s
    while True:
        healthy = await _cdp_healthy()
        if healthy is not None:
            return healthy
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(min(_CDP_POLL_S, max(0.01, deadline - time.monotonic())))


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

    Self-healing: a non-running container is recreated fresh (never
    `podman start`ed with a stale config), a name held by an orphaned
    storage record is cleared and retried, and a running container whose
    CDP never answers is recreated once. Returns the CDP `/json/version`
    payload. Raises BrowserUnavailable with an actionable message when the
    feature is disabled, Podman/image is missing, or Chromium does not
    come up even after recreation.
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
        prefix = browser_podman_command()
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
        if state != "running":
            # Absent, exited, or uninspectable: create fresh instead of
            # `podman start`-ing a container whose config may predate the
            # current image/settings. The browser is stateless (no mounts,
            # tmpfs profile; sessions in a non-running container are already
            # dead), so recreating loses nothing. `_create_container_sync`
            # also recovers when the name is held by an orphaned storage
            # record that `inspect` cannot see.
            if state is not None:
                await asyncio.to_thread(_remove_container_sync, prefix)
            await asyncio.to_thread(_create_container_sync, prefix, uid, gid)
        healthy = await _wait_for_cdp()
        if healthy is not None:
            return healthy
        # Running (or just created) but CDP never answered: Chromium or its
        # forwarder inside is wedged. Recreate once from scratch rather than
        # failing every later browser_open until manual cleanup.
        logger.warning(
            "Browser CDP did not answer at %s; recreating the browser container",
            cdp_url(),
        )
        await asyncio.to_thread(_remove_container_sync, prefix)
        await asyncio.to_thread(_create_container_sync, prefix, uid, gid)
        healthy = await _wait_for_cdp()
        if healthy is not None:
            return healthy
        raise BrowserUnavailable(
            "The browser container started but Chromium's CDP endpoint did not "
            f"answer at {cdp_url()}. Check `podman logs {CONTAINER_NAME}` "
            "(through the browser storage prefix; see scripts/test-browser.sh)."
        )


async def stop_browser_container() -> None:
    """Remove the browser container (app shutdown / maintenance). Sessions die with it."""
    prefix = browser_podman_command()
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
    prefix = browser_podman_command()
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
