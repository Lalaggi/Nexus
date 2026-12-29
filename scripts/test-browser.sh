#!/usr/bin/env bash
# Smoke-test the browser image and tools end-to-end (live, manual only).
#
# 1/2 checks the image exists in the same Podman storage the app uses.
# 2/2 runs scripts/browser_smoke.py through the real app path (container
# lifecycle included) against https://example.com. The container is left
# running afterwards — the app owns its lifecycle; remove it any time with
# `podman rm -f nexus-browser` (through the same podman prefix as the app).
#
# On hosts that forbid nested unprivileged user namespaces Chromium's own
# sandbox dies in its zygote; set ASSISTANT_BROWSER_NO_SANDBOX=true then:
#   ASSISTANT_BROWSER_NO_SANDBOX=true ./scripts/test-browser.sh
set -euo pipefail

# Run the wrapper probe from / so `sudo -u sandbox` works (cannot chdir
# from a 0700 home); every path used below is absolute. Mirrors
# test-sandbox.sh. The smoke step returns to the project dir for uv.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd /

IMAGE="${ASSISTANT_BROWSER_IMAGE:-localhost/nexus-browser:latest}"
WRAPPER="/usr/local/bin/nexus-sandbox-podman"
SANDBOX_USER="${ASSISTANT_SANDBOX_USER:-sandbox}"

# Mirror browser_podman_command(): the browser image/container live in the
# browser's OWN storage, separate from the code sandbox's.
BROWSER_STORAGE_ROOT="${ASSISTANT_BROWSER_STORAGE_ROOT:-~/.local/share/nexus-browser-containers/storage}"

PODMAN=(podman)
SANDBOX_MODE=0
if [[ -x "${WRAPPER}" ]] && id "${SANDBOX_USER}" >/dev/null 2>&1 && [[ "$(id -un)" != "${SANDBOX_USER}" ]]; then
  if sudo -n -u "${SANDBOX_USER}" "${WRAPPER}" info >/dev/null 2>&1; then
    SANDBOX_HOME="$(getent passwd "${SANDBOX_USER}" | cut -d: -f6)"
    BROWSER_ROOT="${BROWSER_STORAGE_ROOT/#\~/${SANDBOX_HOME}}"
    PODMAN=(sudo -n -u "${SANDBOX_USER}" "${WRAPPER}"
      --root "${BROWSER_ROOT}"
      --runroot "${ASSISTANT_BROWSER_STORAGE_RUN_ROOT:-/run/user/$(id -u "${SANDBOX_USER}")/nexus-browser-containers}")
    SANDBOX_MODE=1
  fi
fi

if [[ "${SANDBOX_MODE}" -eq 0 ]]; then
  STORAGE_ROOT="${BROWSER_STORAGE_ROOT/#\~/$HOME}"
  PODMAN=(podman --root "${STORAGE_ROOT}"
    --runroot "${ASSISTANT_BROWSER_STORAGE_RUN_ROOT:-/run/user/$(id -u)/nexus-browser-containers}"
    --storage-driver "${ASSISTANT_SANDBOX_STORAGE_DRIVER:-vfs}")
fi

echo "1/2 Checking browser image ${IMAGE}…"
if ! "${PODMAN[@]}" image exists "$IMAGE" 2>/dev/null; then
  # A manually started container may be serving CDP from another storage
  # root (development); the smoke test below will say so clearly if unusable.
  echo "warning: image not found via the app's Podman storage; run ./scripts/build-browser.sh" >&2
fi

echo "2/2 Running live smoke test through the app tool path…"
export ASSISTANT_BROWSER_ENABLED="${ASSISTANT_BROWSER_ENABLED:-true}"
(cd "${ROOT}" && uv run python scripts/browser_smoke.py)

echo "Browser smoke OK: ${IMAGE}"
