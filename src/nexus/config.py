"""Runtime configuration and filesystem layout."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ASSISTANT_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = 8848
    data_dir: Path = PROJECT_ROOT / "data"
    home: Path | None = None

    searxng_url: str = "http://127.0.0.1:8888"
    sandbox_image: str = "localhost/nexus-code-sandbox:latest"
    sandbox_enabled: bool = True
    sandbox_memory: str = "768m"
    sandbox_cpus: str = "1.0"
    sandbox_timeout: int = 90
    sandbox_account: str = "sandbox"
    sandbox_podman_wrapper: str = "/usr/local/bin/nexus-sandbox-podman"
    # Graph driver for the sandbox's dedicated podman storage. The host's
    # default storage uses the overlay driver, which hangs in environments
    # where unprivileged overlay mounts are blocked (inaccessible overlay
    # layers from an interrupted build make every podman command block).
    # vfs works everywhere and is safe for a disposable sandbox, at the cost
    # of slower image builds and larger disk usage.
    sandbox_storage_driver: str = "vfs"
    # Dedicated storage root for the sandbox's podman storage. Separate from
    # the host's default ~/.local/share/containers/storage so the sandbox
    # never touches (and is never blocked by) the host's storage.
    sandbox_storage_root: str = "~/.local/share/nexus-containers/storage"
    # Dedicated run root for the sandbox's podman containers.
    sandbox_storage_run_root: str | None = None
    sandbox_network: bool = True
    sandbox_dns: str = "1.1.1.1,9.9.9.9"
    # Rootless network driver override; empty = Podman default (pasta on
    # modern hosts). "slirp4netns" pins that backend with host loopback off.
    sandbox_network_driver: str = ""
    sandbox_block_private_ips: bool = True

    # Headless browser (`browser_*` tools, see BROWSER_PLAN.md). The browser
    # itself runs in its own long-lived Podman container (browser/Containerfile);
    # this process only holds the Playwright client and talks CDP over a
    # loopback-published port. Off by default: registering the tools and
    # starting the container are both opt-in.
    browser_enabled: bool = False
    browser_image: str = "localhost/nexus-browser:latest"
    # The browser container runs in its OWN Podman storage, separate from
    # the code sandbox's. It is long-lived app infrastructure; the sandbox
    # is ephemeral model-driven containers. Sharing one libpod
    # database/storage let a sandbox-side divergence (container record lost
    # from the DB while storage kept the name) permanently brick the
    # browser. A leading "~" expands against the sandbox account's home in
    # dedicated mode, the current user's home in development mode.
    browser_storage_root: str = "~/.local/share/nexus-browser-containers/storage"
    browser_storage_run_root: str | None = None
    browser_cdp_port: int = 9223
    browser_memory: str = "2g"
    browser_cpus: str = "1.0"
    browser_max_sessions: int = 2
    browser_idle_ttl_s: int = 1200
    browser_nav_timeout_s: int = 30
    browser_snapshot_max_chars: int = 12_000
    browser_block_private_egress: bool = True
    # Pass --no-sandbox to Chromium inside its container. Needed on hosts
    # whose kernel/AppArmor policy forbids nested unprivileged user
    # namespaces (Chromium then dies in its zygote). The container remains
    # the isolation boundary (dropped caps, read-only root, no mounts,
    # dedicated user), but Chromium's own sandbox is defence-in-depth —
    # leave off unless the browser fails to start.
    browser_no_sandbox: bool = False
    # Test-only escape hatch: allow private/loopback targets ONLY for the
    # exact fixture origins in browser_test_origins, and only under pytest
    # (PYTEST_CURRENT_TEST set). Both must be set; production is unaffected.
    browser_allow_private_for_tests: bool = False
    browser_test_origins: str = ""

    max_tool_steps: int = 50
    # Total characters of tool output kept in one turn's model context. The
    # newest results stay intact; older ones collapse to one-line stubs so a
    # few large reads/fetches cannot crowd out the actual conversation.
    max_tool_output_chars: int = 80_000
    tool_result_keep_recent: int = 3
    # How much of an earlier turn's reasoning and tool output is replayed when
    # the next turn rebuilds context. This is what stops the model from
    # restarting completed research after a stop, a tool-budget handoff, or a
    # manual "continue": it can see the commands it ran and what they returned.
    history_reasoning_chars: int = 20_000
    history_tool_output_chars: int = 20_000
    max_search_results: int = 6
    max_upload_mb: int = 50
    # Native visual reading: images and PDF pages are rendered and sent to
    # vision-capable models as image parts. Text-only models fall back to text.
    vision_enabled: bool = True
    vision_max_pages: int = 4
    vision_max_dimension: int = 1600
    vision_max_total_mb: float = 6.0
    vision_max_file_mb: int = 100
    vision_max_images_per_turn: int = 8
    # Native audio/video/file parts read by read_file or attached to a user
    # turn. Base64 inflates files by ~33% in the JSON body, so these cap the
    # payload a single turn/history window can carry (uploads allow 50 MB).
    media_max_file_mb: int = 20
    media_max_total_mb: float = 25.0
    media_max_items_per_turn: int = 4
    # Sandbox /tmp tmpfs size (RAM-backed; counts against sandbox_memory).
    # Scratch belongs on /workspace (TMPDIR), so this stays small by default.
    sandbox_tmpfs_size: str = "256m"
    user_name: str = "Ellie"
    assistant_name: str = "Nexus"
    assistant_email: str = ""
    gitlab_account: str = ""
    github_account: str = ""
    password: str = ""
    cookie_secure: bool = False
    # Comma-separated origins allowed to call the API from a packaged app.
    # The Capacitor Android WebView loads file:// assets (Origin: null) and
    # talks to a user-supplied server over HTTP(S).
    cors_origins: str = "*"
    provider: str = "auto"
    temperature: float = 0.6
    max_tokens: int = 8192
    # When a provider stops at its output cap (finish_reason "length"), ask the
    # model to continue rather than persisting a silently truncated answer.
    # Two continuations matches OpenCode's budget (three truncated steps total).
    output_limit_continuations: int = 2
    request_timeout: float = 300.0

    # Provider retry policy. Rate limits and temporary outages back off with
    # jitter; a provider Retry-After hint can raise each wait, capped at
    # retry_after_max. Timed-out attempts get a smaller budget because each one
    # already waited minutes.
    retry_max_attempts: int = 10
    retry_base_delay: float = 2.0
    retry_max_delay: float = 10.0
    retry_after_max: float = 900.0
    retry_jitter: float = 0.2
    retry_timeout_attempts: int = 3

    openrouter_api_key: str = ""
    nvidia_api_key: str = ""

    # Sensitive database fields are encrypted at rest. Set a Fernet key or a
    # passphrase here, or leave empty to use the key file below.
    encryption_key: str = ""
    secret_key_file: Path | None = None

    # Optional endpoint overrides. Useful for proxies, self-hosted NIM, or a
    # local OpenAI-compatible test server; empty means use the provider default.
    nim_base_url: str = ""
    openrouter_base_url: str = ""

    @property
    def uploads_dir(self) -> Path:
        return self.home / "useruploads"  # type: ignore[operator]

    @property
    def outputs_dir(self) -> Path:
        return self.home / "outputs"  # type: ignore[operator]

    @property
    def tempuploads_dir(self) -> Path:
        return self.home / "tempuploads"  # type: ignore[operator]

    @property
    def workspaces_dir(self) -> Path:
        return self.home / ".workspaces"  # type: ignore[operator]

    def chat_uploads_dir(self, chat_id: str) -> Path:
        return self.uploads_dir / chat_id

    def chat_outputs_dir(self, chat_id: str) -> Path:
        return self.outputs_dir / chat_id

    def chat_workspace_dir(self, chat_id: str) -> Path:
        return self.workspaces_dir / chat_id

    @property
    def db_path(self) -> Path:
        return self.data_dir / "nexus.db"

    @property
    def secret_key_path(self) -> Path:
        if self.secret_key_file is not None:
            return self.secret_key_file.expanduser().resolve()
        config_home = Path(
            os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
        ).expanduser()
        return config_home / "nexus" / "secret.key"

    @property
    def web_dist(self) -> Path:
        return PROJECT_ROOT / "web" / "dist"

    @property
    def nim_key(self) -> str:
        return (
            os.getenv("NVIDIA_API_KEY") or os.getenv("NIM_API_KEY") or self.nvidia_api_key
        ).strip()

    @property
    def openrouter_key(self) -> str:
        return (os.getenv("OPENROUTER_API_KEY") or self.openrouter_api_key).strip()

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


def _prepare_dirs(home: Path) -> bool:
    try:
        (home / "useruploads").mkdir(parents=True, exist_ok=True)
        (home / "tempuploads").mkdir(parents=True, exist_ok=True)
        (home / "outputs").mkdir(parents=True, exist_ok=True)
        probe = home / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


@lru_cache(maxsize=1)
def load_config() -> Config:
    cfg = Config()
    cfg.data_dir = cfg.data_dir.expanduser().resolve()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)

    preferred = (cfg.home or Path("/home/nexus")).expanduser()
    if not _prepare_dirs(preferred):
        fallback = cfg.data_dir / "home"
        _prepare_dirs(fallback)
        preferred = fallback
    cfg.home = preferred

    cfg.workspaces_dir.mkdir(parents=True, exist_ok=True)
    return cfg


CONFIG = load_config()
