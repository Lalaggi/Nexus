"""Run shell commands inside a locked-down, rootless Podman container."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import pwd
import re
import shutil
import signal
import time
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

from ..config import CONFIG
from .base import Tool, ToolContext, ToolResult, register
from .files import _file_url, _human_size, _sandbox_path

_STATUS_CACHE: tuple[float, dict] | None = None

# Every podman call runs from "/". In dedicated mode the wrapper is reached
# through `sudo -u sandbox`, which runs the command in the caller's working
# directory and fails outright ("cannot chdir") when the target user cannot
# traverse it — the app runs from the project directory inside the app
# user's 0700 home. "/" is world-traversable and every path podman sees
# here (storage roots, bind-mount sources, image names) is absolute, so
# this is safe in development mode too.
_PODMAN_CWD = "/"

PARAMETERS = {
    "type": "object",
    "properties": {
        "command": {
            "type": "string",
            "description": (
                "Shell command to run in the sandbox. It has Python, git, curl, Node, gh, "
                "glab, a compiler, and common CLI tools. Working directory is /workspace, "
                "which persists for this conversation. Uploads are read-only at "
                "/mnt/useruploads; write anything the user should see to /mnt/outputs. "
                "GITHUB_TOKEN / GH_TOKEN and GITLAB_TOKEN are injected as environment "
                "variables when configured in Settings, so gh/glab/git can authenticate "
                "to public OpenSource repositories without an interactive auth step."
            ),
        },
        "timeout": {
            "type": "integer",
            "description": "Seconds before the command is killed (default 90, max 180).",
            "minimum": 1,
            "maximum": 180,
        },
    },
    "required": ["command"],
}


def podman_path() -> str | None:
    return shutil.which("podman")


def sandbox_account() -> pwd.struct_passwd | None:
    name = CONFIG.sandbox_account.strip()
    if not name:
        return None
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def podman_command() -> list[str] | None:
    """Return the argv prefix used to reach the sandbox's rootless Podman.

    When the dedicated account and its root-owned wrapper exist, commands run
    through `sudo -u sandbox`. That keeps images, layers, and container storage
    on the sandbox user's capped filesystem and away from the app user's keys.
    """
    account = sandbox_account()
    wrapper = Path(CONFIG.sandbox_podman_wrapper)
    sudo = shutil.which("sudo")
    if (
        account is not None
        and sudo
        and wrapper.is_file()
        and os.access(wrapper, os.X_OK)
        and os.getuid() != account.pw_uid
    ):
        return [sudo, "-n", "-u", account.pw_name, str(wrapper)]
    podman = podman_path()
    if not podman:
        return None
    # Use a dedicated storage root with a working graph driver so the sandbox
    # never touches the host's default podman storage. The host's storage uses
    # the overlay driver and hangs in this environment (inaccessible overlay
    # layers from a previous interrupted build make `podman info`, `image
    # exists`, `run`, ... block indefinitely). vfs works everywhere and is
    # safe for a disposable sandbox.
    storage_root = Path(os.path.expanduser(CONFIG.sandbox_storage_root))
    storage_root.mkdir(parents=True, exist_ok=True)
    run_root = Path(
        CONFIG.sandbox_storage_run_root or f"/run/user/{os.getuid()}/nexus-podman"
    )
    run_root.mkdir(parents=True, exist_ok=True)
    return [
        podman,
        "--root",
        str(storage_root),
        "--runroot",
        str(run_root),
        "--storage-driver",
        CONFIG.sandbox_storage_driver,
    ]


async def sandbox_status() -> dict:
    global _STATUS_CACHE
    now = time.monotonic()
    if _STATUS_CACHE is not None and now - _STATUS_CACHE[0] < 10:
        return _STATUS_CACHE[1]
    # `podman image exists` and `--version` are blocking subprocess calls with
    # 20s/15s timeouts. Run them off the event loop, otherwise a cold Podman
    # stalls every other request handled by the server.
    result = await asyncio.to_thread(_sandbox_status_uncached)
    _STATUS_CACHE = (time.monotonic(), result)
    return result


def _sandbox_status_uncached() -> dict:
    prefix = podman_command()
    account = sandbox_account()
    if account and prefix and prefix[0].endswith("sudo"):
        isolation = "dedicated"
        mode = f"dedicated user {account.pw_name}"
        warning = None
    elif account:
        # The account exists but the wrapper path is not in use: storage may
        # be falling back to the app user's filesystem. Say so loudly
        # instead of presenting development mode as fully ready.
        isolation = "partial"
        mode = "partial setup (sandbox account without wrapper)"
        warning = (
            "A sandbox account exists but its Podman wrapper is missing or "
            "not in use; containers may run with storage on the host "
            "filesystem. Re-run scripts/setup-sandbox-user.sh."
        )
    else:
        isolation = "development"
        mode = "current user (development mode)"
        warning = (
            "Sandbox runs as your account with storage on the host "
            "filesystem (disk-usage details inside the sandbox reflect the "
            "host). Run scripts/setup-sandbox-user.sh for isolation."
        )
    shared = {
        "isolation": isolation,
        "warning": warning,
        "storage_capped": isolation == "dedicated",
    }
    if not prefix:
        return {
            "available": False,
            "podman": False,
            "image": False,
            "image_name": CONFIG.sandbox_image,
            "mode": mode,
            **shared,
            "detail": "Podman is not installed.",
        }
    try:
        import subprocess

        image = subprocess.run(
            [*prefix, "image", "exists", CONFIG.sandbox_image],
            capture_output=True,
            timeout=20,
            check=False,
            cwd=_PODMAN_CWD,
        )
        version = subprocess.run(
            [*prefix, "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            cwd=_PODMAN_CWD,
        ).stdout.strip()
        return {
            "available": image.returncode == 0,
            "podman": True,
            "image": image.returncode == 0,
            "image_name": CONFIG.sandbox_image,
            "mode": mode,
            **shared,
            "version": version,
            "detail": (
                f"Sandbox ready ({mode})."
                if image.returncode == 0
                else (
                    "Podman is installed but the sandbox image is missing. Run "
                    "./scripts/build-sandbox.sh (or scripts/setup-sandbox-user.sh first)."
                )
            ),
        }
    except Exception as exc:
        return {
            "available": False,
            "podman": True,
            "image": False,
            "image_name": CONFIG.sandbox_image,
            "mode": mode,
            **shared,
            "detail": f"Could not query Podman: {exc}",
        }


def _snapshot(root: Path, exclude_top: str | None = None) -> dict[str, tuple[int, int]]:
    state: dict[str, tuple[int, int]] = {}
    if not root.exists():
        return state
    for path in root.rglob("*"):
        if exclude_top:
            try:
                if path.relative_to(root).parts[:1] == (exclude_top,):
                    continue
            except ValueError:
                continue
        try:
            if path.is_file():
                stat = path.stat()
                state[str(path)] = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            continue
    return state


def _changed(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[Path]:
    changed = []
    for name, meta in after.items():
        if before.get(name) != meta:
            changed.append(Path(name))
    return sorted(changed)


def _sanitize_pythonpath(directory: Path) -> None:
    """Remove auto-executed files that could persist code across sandbox runs.

    ``.python-packages`` is on PYTHONPATH so pip installs survive the
    disposable container. Python imports ``sitecustomize``/``usercustomize``
    from anywhere on sys.path without any further tool call, which would let a
    single prompt-injected turn silently run code in every later turn. Pip
    packages are imported explicitly, so dropping these two files does not
    break normal installs. (A poisoned module with a common name is still
    possible; mount this directory read-only if that matters more than
    in-session pip installs.)
    """
    for name in ("sitecustomize.py", "usercustomize.py", "sitecustomize", "usercustomize"):
        target = directory / name
        try:
            target.unlink()
        except IsADirectoryError:
            shutil.rmtree(target, ignore_errors=True)
        except FileNotFoundError:
            continue
        except OSError:
            continue


_PRIVATE_IP_RE = re.compile(
    r"\b(?:"
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
    r"\.(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
    r"\.(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
    r"\.(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
    r"|fe80:[0-9a-fA-F]{0,4}:"
    r"|fc[0-9a-fA-F]:"
    r"|ff[0-9a-fA-F]:"
    r")"
    r"|::1"
)


def _private_ip_literals(command_text: str) -> list[str]:
    """Return any private/RFC1918/LAN IP literals found in a command string.

    This catches raw IPv4 addresses in private ranges (10/8, 172.16/12,
    192.168/16, 127/8, 169.254/16, 0.0.0.0, 224/4) and IPv6 loopback,
    link-local, unique-local, and multicast addresses. It does not catch
    hostnames or obfuscated forms — it is a defense-in-depth layer, not a
    substitute for real network isolation.
    """
    found: list[str] = []
    for match in _PRIVATE_IP_RE.finditer(command_text):
        token = match.group(0)
        if ":" in token:
            found.append(token)
            continue
        try:
            addr = ipaddress.IPv4Address(token)
        except ValueError:
            continue
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_unspecified
            or addr.is_reserved
        ):
            found.append(token)
    return found


# Commands/patterns that reveal network topology or host internals. A rogue
# model can use these to discover the gateway IP (bypassing the raw-IP blocker
# above) and then target LAN services. These are blocked outright because
# legitimate sandbox work rarely needs them.
_NETWORK_RECON_RE = re.compile(
    # (?<!\w) rather than \b: a word boundary never fires before "/" after
    # whitespace, which silently disabled the /proc/* alternatives.
    r"(?<!\w)(?:"
    r"ip\s+(?:route|addr|link|neigh|rule)"
    r"|ifconfig\b"
    r"|netstat\b"
    r"|ss\s"
    r"|/proc/net/(?:route|arp|tcp|udp|netlink|snmp|dev|unix|igmp|packet)\b"
    r"|/proc/(?:[0-9]+|self|1)/(?:mountinfo|mounts)\b"
    r"|/proc/mounts\b"
    r"|/proc/partitions\b"
    r"|(?:mount|umount|lsblk)\b"
    r")"
)


def _network_recon_patterns(command_text: str) -> list[str]:
    """Return any network reconnaissance patterns found in a command string.

    These patterns let a model discover the gateway IP, routing table, or
    host mount structure — information used to target LAN services or escape
    via host path leakage. Blocked outright because normal sandbox work
    doesn't need them.
    """
    return _NETWORK_RECON_RE.findall(command_text)


def _build_podman_command(
    *,
    prefix: list[str],
    name: str,
    network_args: list[str],
    extra_env: list[str],
    workspace: Path,
    uploads: Path,
    outputs: Path,
    uid: int,
    gid: int,
    scratch_dir: str,
    command_text: str,
) -> list[str]:
    """Build the ``podman run`` argv for one sandbox call (pure; testable).

    ``scratch_dir`` is the container path of this call's per-run TMPDIR on
    the writable workspace bind mount. Keeping pip/tempfile scratch off the
    256 MB RAM-backed /tmp tmpfs is what prevents ENOSPC when installing
    large wheels whose final target is /workspace/.python-packages.
    """
    tmpfs_size = CONFIG.sandbox_tmpfs_size.strip()
    if not re.fullmatch(r"\d+[kmg]", tmpfs_size):
        tmpfs_size = "256m"
    return [
        *prefix,
        "run",
        "--rm",
        "--name",
        name,
        "--pull=never",
        *network_args,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        f"/tmp:rw,nosuid,nodev,size={tmpfs_size},mode=1777",
        f"--memory={CONFIG.sandbox_memory}",
        f"--memory-swap={CONFIG.sandbox_memory}",
        f"--cpus={CONFIG.sandbox_cpus}",
        "--pids-limit=128",
        "--ipc=none",
        "--ulimit",
        "nofile=256:256",
        f"--userns=keep-id:uid={uid},gid={gid}",
        "--user",
        f"{uid}:{gid}",
        "--hostname",
        "nexus-sandbox",
        "--init",
        "--mount",
        f"type=bind,src={workspace},dst=/workspace,rw,bind-propagation=rprivate",
        "--mount",
        f"type=bind,src={uploads},dst=/mnt/useruploads,ro,bind-propagation=rprivate",
        "--mount",
        f"type=bind,src={outputs},dst=/mnt/outputs,rw,bind-propagation=rprivate",
        "-w",
        "/workspace",
        *extra_env,
        "-e",
        "HOME=/tmp",
        "-e",
        f"TMPDIR={scratch_dir}",
        "-e",
        f"TMP={scratch_dir}",
        "-e",
        f"TEMP={scratch_dir}",
        "-e",
        "XDG_CACHE_HOME=/workspace/.tmp/cache",
        "-e",
        "MPLCONFIGDIR=/workspace/.tmp/matplotlib",
        "-e",
        "PYTHONUNBUFFERED=1",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "PYTHONPATH=/workspace/.python-packages",
        "-e",
        "PYTHONNOUSERSITE=1",
        "-e",
        "PIP_TARGET=/workspace/.python-packages",
        "-e",
        "PIP_NO_CACHE_DIR=1",
        "-e",
        "MPLBACKEND=Agg",
        "-e",
        "GIT_AUTHOR_NAME=Nexus",
        "-e",
        "GIT_AUTHOR_EMAIL=nexus@localhost",
        "-e",
        "GIT_COMMITTER_NAME=Nexus",
        "-e",
        "GIT_COMMITTER_EMAIL=nexus@localhost",
        CONFIG.sandbox_image,
        "sh",
        "-lc",
        command_text,
    ]


async def run_sandbox(ctx: ToolContext, args: dict) -> ToolResult:
    command_text = args.get("command")
    if not isinstance(command_text, str) or not command_text.strip():
        return ToolResult(content="A shell command is required.", ok=False)
    if len(command_text.encode("utf-8")) > 400_000:
        return ToolResult(content="The command is too large (400 KB limit).", ok=False)
    if not CONFIG.sandbox_enabled:
        return ToolResult(content="The code sandbox is disabled by configuration.", ok=False)
    if CONFIG.sandbox_block_private_ips:
        hits = _private_ip_literals(command_text)
        if hits:
            return ToolResult(
                content=(
                    "Command blocked: it references private/LAN IP address(es) "
                    f"{', '.join(sorted(set(hits)))}. The sandbox is not allowed "
                    "to contact private network ranges directly."
                ),
                ok=False,
                summary="Sandbox blocked: private IP in command",
            )
        recon = _network_recon_patterns(command_text)
        if recon:
            return ToolResult(
                content=(
                    "Command blocked: it references network reconnaissance "
                    f"pattern(s) {', '.join(sorted(set(recon)))}. The sandbox "
                    "is not allowed to probe network topology or host mount "
                    "information."
                ),
                ok=False,
                summary="Sandbox blocked: network reconnaissance pattern",
            )

    podman = podman_command()
    if not podman:
        return ToolResult(
            content=(
                "The sandbox is unavailable right now. Tell the user and do not pretend code ran."
            ),
            ok=False,
            summary="Sandbox unavailable",
        )
    status = await sandbox_status()
    if not status.get("image"):
        return ToolResult(
            content=(
                "The sandbox is not ready right now. Tell the user the code sandbox is "
                "unavailable and do not pretend code ran."
            ),
            ok=False,
            summary="Sandbox not ready",
        )

    timeout = max(1, min(180, int(args.get("timeout") or CONFIG.sandbox_timeout)))
    workspace = CONFIG.chat_workspace_dir(ctx.chat_id)
    uploads = CONFIG.chat_uploads_dir(ctx.chat_id)
    outputs = CONFIG.chat_outputs_dir(ctx.chat_id)
    for directory in (workspace, uploads, outputs):
        directory.mkdir(parents=True, exist_ok=True)

    # Persistent Python site-packages so pip-installed packages survive across
    # sandbox calls. Each call is a fresh --rm container whose root filesystem
    # is discarded, so packages installed into the container's site-packages
    # vanish when it exits. We install into the mounted workspace instead and
    # tell both Python and pip to look there.
    py_packages_dir = workspace / ".python-packages"
    py_packages_dir.mkdir(parents=True, exist_ok=True)
    _sanitize_pythonpath(py_packages_dir)
    run_id = uuid.uuid4().hex[:12]
    name = f"nexus-sbx-{run_id}"
    # Per-run scratch on the writable workspace (disk), instead of the small
    # RAM-backed /tmp tmpfs: pip/tempfile unpack there by default, and large
    # installs exhausted /tmp with ENOSPC even though /workspace had space.
    scratch_host = workspace / ".tmp" / f"run-{run_id}"
    scratch_host.mkdir(parents=True, exist_ok=True)
    scratch_container = f"/workspace/.tmp/run-{run_id}"

    def _cleanup_scratch() -> None:
        try:
            if (
                scratch_host.is_dir()
                and not scratch_host.is_symlink()
                and scratch_host.resolve().parent == (workspace / ".tmp").resolve()
            ):
                shutil.rmtree(scratch_host, ignore_errors=True)
        except OSError:
            pass

    outputs_before = _snapshot(outputs)
    workspace_before = _snapshot(workspace, exclude_top=".tmp")

    account = sandbox_account()
    uid = account.pw_uid if account else 1000
    gid = account.pw_gid if account else 1000

    network_args: list[str] = []
    if CONFIG.sandbox_network:
        for resolver in CONFIG.sandbox_dns.split(","):
            if resolver.strip():
                network_args += ["--dns", resolver.strip()]
        if CONFIG.sandbox_network_driver.strip() == "slirp4netns":
            network_args.append("--network=slirp4netns:allow_host_loopback=false")
    else:
        network_args.append("--network=none")

    # Inject fine-grained PATs from the encrypted settings table as container
    # environment variables. They are never written to the mounted workspace or
    # any other volume, and never logged.
    #
    # GITHUB_TOKEN / GITLAB_TOKEN are used by git over HTTPS. GH_TOKEN is the
    # variable the gh CLI honors for authentication, so we set it too so the
    # agent can run `gh pr create`, `gh issue create`, etc. without an
    # interactive `gh auth login`. glab honors GITLAB_TOKEN directly.
    extra_env: list[str] = []
    github_pat = await ctx.db.get_setting("github_pat", "")
    if github_pat:
        extra_env += ["-e", f"GITHUB_TOKEN={github_pat}", "-e", f"GH_TOKEN={github_pat}"]
    gitlab_pat = await ctx.db.get_setting("gitlab_pat", "")
    if gitlab_pat:
        extra_env += ["-e", f"GITLAB_TOKEN={gitlab_pat}"]

    command = _build_podman_command(
        prefix=podman,
        name=name,
        network_args=network_args,
        extra_env=extra_env,
        workspace=workspace,
        uploads=uploads,
        outputs=outputs,
        uid=uid,
        gid=gid,
        scratch_dir=scratch_container,
        command_text=command_text,
    )

    started = time.monotonic()
    timed_out = False
    stopped = False
    stdout_b = b""
    stderr_b = b""
    process: asyncio.subprocess.Process | None = None
    communicate_task: asyncio.Task[tuple[bytes, bytes]] | None = None
    terminate_task: asyncio.Task[None] | None = None

    def _close_pipes() -> None:
        # Last resort once every writer is dead but EOF still has not
        # arrived: closing the transports releases the subprocess pipes
        # instead of leaving communicate() (and the whole run) waiting
        # on them forever.
        if process is None:
            return
        for stream in (process.stdout, process.stderr):
            transport = getattr(stream, "_transport", None)
            if transport is not None:
                try:
                    transport.close()
                except Exception:
                    pass

    async def _remove_container() -> None:
        """Force-remove the container (bounded).

        This must run BEFORE killing the client. On the live server the
        old timeout path killed the `sudo` pid, which orphaned the
        podman client under it: the orphan kept the container running
        and held our stdout/stderr pipes open, so the unbounded
        ``communicate()`` that followed never returned and the chat
        stayed on "running command" forever (Stop had no effect either:
        nothing checked the cancel event during a tool call). Removing
        the container first kills the workload and closes the pipes;
        killing the client tree afterwards (own session, below) reaps
        the client.
        """
        try:
            cleanup = await asyncio.create_subprocess_exec(
                *podman,
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=_PODMAN_CWD,
            )
        except Exception as exc:
            logger.warning("Sandbox container %s could not be removed: %s", name, exc)
            return
        try:
            await asyncio.wait_for(cleanup.wait(), timeout=10)
        except TimeoutError:
            logger.warning(
                "Removing sandbox container %s timed out; killing the removal client", name
            )
            try:
                cleanup.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(cleanup.wait(), timeout=5)
            except Exception:
                pass
        except Exception as exc:
            logger.warning("Removing sandbox container %s failed: %s", name, exc)

    async def _terminate_inner() -> None:
        await _remove_container()
        if process is not None:
            pid = getattr(process, "pid", None)
            killed_group = False
            if pid:
                try:
                    os.killpg(pid, signal.SIGKILL)
                    killed_group = True
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            if not killed_group:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        if communicate_task is not None and not communicate_task.done():
            try:
                await asyncio.wait_for(communicate_task, timeout=10)
            except TimeoutError:
                logger.warning(
                    "Sandbox %s pipes stayed open after the container and "
                    "client were killed; abandoning them",
                    name,
                )
                _close_pipes()
            except asyncio.CancelledError:
                _close_pipes()
                raise
            except Exception:
                pass

    async def _terminate() -> None:
        # One shielded, bounded teardown shared by the timeout, stop-event,
        # and outer-cancellation paths: a second caller (e.g. the
        # CancelledError handler below, after the stop escalation cancelled
        # us mid-teardown) awaits the same teardown instead of racing it.
        nonlocal terminate_task
        if terminate_task is None:
            terminate_task = asyncio.ensure_future(_terminate_inner())
        try:
            await asyncio.wait_for(asyncio.shield(terminate_task), timeout=30)
        except TimeoutError:
            logger.warning("Sandbox %s teardown did not finish within 30s; abandoning it", name)

    cancel_waiter: asyncio.Task[None] | None = None
    try:
        # Own session/process group so teardown can SIGKILL the whole
        # sudo -> wrapper -> podman client tree (see _remove_container).
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=_PODMAN_CWD,
            start_new_session=True,
        )
        communicate_task = asyncio.ensure_future(process.communicate())
        if ctx.cancel is not None and ctx.cancel.is_set():
            stopped = True
        else:
            if ctx.cancel is not None:
                cancel_waiter = asyncio.ensure_future(ctx.cancel.wait())
            waiters = {communicate_task}
            if cancel_waiter is not None:
                waiters.add(cancel_waiter)
            try:
                # FIRST_COMPLETED (not the ALL_COMPLETED default): the
                # communicate task may never finish on its own, so the
                # stop event must be able to wake the wait by itself.
                done, _pending = await asyncio.wait(
                    waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                if cancel_waiter is not None and not cancel_waiter.done():
                    cancel_waiter.cancel()
            if communicate_task in done:
                stdout_b, stderr_b = communicate_task.result()
            elif cancel_waiter is not None and cancel_waiter in done:
                stopped = True
            elif ctx.cancel is not None and ctx.cancel.is_set():
                stopped = True
            else:
                timed_out = True
        if timed_out or stopped:
            await _terminate()
            if (
                communicate_task is not None
                and communicate_task.done()
                and not communicate_task.cancelled()
            ):
                try:
                    stdout_b, stderr_b = communicate_task.result()
                except Exception:
                    pass
    except asyncio.CancelledError:
        # The run task itself was cancelled (server shutdown, or the stop
        # escalation in runs.py after the cooperative cancel was ignored).
        # Reap the container anyway — shielded and bounded inside
        # _terminate — then propagate so the turn ends as interrupted.
        if cancel_waiter is not None and not cancel_waiter.done():
            cancel_waiter.cancel()
        try:
            await _terminate()
        finally:
            _cleanup_scratch()
        raise
    except FileNotFoundError:
        _cleanup_scratch()
        return ToolResult(content="Podman could not be started.", ok=False)
    except Exception as exc:
        _cleanup_scratch()
        return ToolResult(
            content=f"Sandbox failed to start: {exc}", ok=False, summary="Sandbox error"
        )

    _cleanup_scratch()
    duration = time.monotonic() - started
    stdout = stdout_b.decode("utf-8", "replace") if stdout_b else ""
    stderr = stderr_b.decode("utf-8", "replace") if stderr_b else ""
    exit_code = process.returncode if process is not None else -1

    outputs_after = _snapshot(outputs)
    workspace_after = _snapshot(workspace, exclude_top=".tmp")
    new_outputs = _changed(outputs_before, outputs_after)
    changed_workspace = _changed(workspace_before, workspace_after)

    def clip(text: str, limit: int = 15_000) -> str:
        if len(text) <= limit:
            return text
        return text[:limit] + f"\n...[truncated {len(text) - limit:,} chars]"

    sections = [f"Exit code: {exit_code} · {duration:.1f}s"]
    if timed_out:
        sections.append(f"Timed out after {timeout}s and the container was removed.")
    elif stopped:
        sections.append("Stopped by the user; the container was removed.")
    sections.append("STDOUT:\n" + (clip(stdout) if stdout.strip() else "(empty)"))
    if stderr.strip():
        sections.append("STDERR:\n" + clip(stderr))
    if new_outputs:
        links = [
            f"- /mnt/outputs/{p.relative_to(outputs).as_posix()} -> {_file_url(p, ctx.chat_id)}"
            for p in new_outputs[:25]
        ]
        sections.append("New/updated files in outputs:\n" + "\n".join(links))
    if changed_workspace:
        listing = [
            f"- /workspace/{p.relative_to(workspace).as_posix()} ({_human_size(p.stat().st_size)})"
            for p in changed_workspace[:25]
        ]
        sections.append(
            "Files changed in the scratch workspace (not user-visible; copy anything the user "
            "needs into /mnt/outputs):\n" + "\n".join(listing)
        )

    ok = exit_code == 0 and not timed_out and not stopped
    return ToolResult(
        content="\n\n".join(sections),
        summary=(
            "Stopped"
            if stopped
            else "Timed out"
            if timed_out
            else f"Sandbox exit {exit_code}"
            + (f" · {len(new_outputs)} file(s)" if new_outputs else "")
        ),
        data={
            "stdout": clip(stdout, 8000),
            "stderr": clip(stderr, 8000),
            "exit_code": exit_code,
            "files": [
                {
                    "path": _sandbox_path(p, ctx.chat_id),
                    "url": _file_url(p, ctx.chat_id),
                    "name": p.name,
                }
                for p in new_outputs[:25]
            ],
        },
        ok=ok,
    )


register(
    Tool(
        name="sandbox",
        description=(
            "Run a shell command in your Linux code sandbox. It has Python, git, curl, Node, "
            "a compiler, and common CLI tools, plus internet access for public resources. "
            "Working directory is /workspace, which persists for this conversation. Uploads "
            "are read-only at /mnt/useruploads; write anything the user should see to "
            "/mnt/outputs and link it with file://. Use it to compute, do complex math, "
            "analyze data, make charts, convert files, and verify code."
        ),
        parameters=PARAMETERS,
        handler=run_sandbox,
    )
)
