#!/usr/bin/env bash
# Build the rootless Podman image used by the browser_* tools.
#
# After scripts/setup-sandbox-user.sh this builds as the dedicated `sandbox`
# user, so images and layers live on its capped filesystem. Before setup (or
# on a development machine) it falls back to the current user's Podman.
# Mirrors scripts/build-sandbox.sh.
set -euo pipefail

cd "$(dirname "$0")/.."

IMAGE="${ASSISTANT_BROWSER_IMAGE:-localhost/nexus-browser:latest}"
WRAPPER="/usr/local/bin/nexus-sandbox-podman"
SANDBOX_USER="${ASSISTANT_SANDBOX_USER:-sandbox}"

# The browser image lives in the BROWSER's own Podman storage, separate
# from the code sandbox's (see browser_podman_command() in
# src/nexus/browser_container.py). Mirror its root/runroot/driver here.
BROWSER_STORAGE_ROOT="${ASSISTANT_BROWSER_STORAGE_ROOT:-~/.local/share/nexus-browser-containers/storage}"

PODMAN=(podman)
SANDBOX_MODE=0
if [[ -x "${WRAPPER}" ]] && id "${SANDBOX_USER}" >/dev/null 2>&1 && [[ "$(id -un)" != "${SANDBOX_USER}" ]]; then
  # Probe from /: sudo -u fails with "cannot chdir" when the sandbox account
  # cannot traverse the caller's working directory (mirrors build-sandbox.sh).
  if (cd / && sudo -n -u "${SANDBOX_USER}" "${WRAPPER}" info >/dev/null 2>&1); then
    SANDBOX_HOME="$(getent passwd "${SANDBOX_USER}" | cut -d: -f6)"
    BROWSER_ROOT="${BROWSER_STORAGE_ROOT/#\~/${SANDBOX_HOME}}"
    PODMAN=(sudo -n -u "${SANDBOX_USER}" "${WRAPPER}"
      --root "${BROWSER_ROOT}"
      --runroot "${ASSISTANT_BROWSER_STORAGE_RUN_ROOT:-/run/user/$(id -u "${SANDBOX_USER}")/nexus-browser-containers}")
    SANDBOX_MODE=1
    echo "Using dedicated sandbox account: ${SANDBOX_USER} (browser storage: ${BROWSER_ROOT})"
  fi
fi

if [[ "${SANDBOX_MODE}" -eq 0 ]]; then
  # Match browser_podman_command()'s fallback so the image lands in the
  # browser storage root the app actually reads.
  STORAGE_ROOT="${BROWSER_STORAGE_ROOT/#\~/$HOME}"
  PODMAN=(podman --root "${STORAGE_ROOT}"
    --runroot "${ASSISTANT_BROWSER_STORAGE_RUN_ROOT:-/run/user/$(id -u)/nexus-browser-containers}"
    --storage-driver "${ASSISTANT_SANDBOX_STORAGE_DRIVER:-vfs}")
fi

if ! command -v podman >/dev/null 2>&1; then
  echo "error: podman is not installed" >&2
  exit 1
fi

BUILD_CONTEXT="browser"
CLEANUP=""
if [[ "${SANDBOX_MODE}" -eq 1 ]]; then
  # The project may live in a 0700 home the sandbox account cannot read.
  CLEANUP="$(mktemp -d /tmp/nexus-browser-build.XXXXXX)"
  chmod 755 "${CLEANUP}"
  cp -r browser/. "${CLEANUP}/"
  chmod 755 "${CLEANUP}/entrypoint.sh"
  chmod 644 "${CLEANUP}/Containerfile"
  BUILD_CONTEXT="${CLEANUP}"
  # The build below runs through `sudo -u sandbox`, which inherits this cwd;
  # / is traversable by every account and all paths are absolute now.
  cd /
  trap 'rm -rf "${CLEANUP}"' EXIT
fi

echo "Building ${IMAGE} from browser/Containerfile (first build downloads Chromium, ~1 GB)…"
"${PODMAN[@]}" build \
  --tag "${IMAGE}" \
  --file "${BUILD_CONTEXT}/Containerfile" \
  "${BUILD_CONTEXT}/"

echo
echo "Built ${IMAGE}."
echo "Smoke-test it with: ./scripts/test-browser.sh"
