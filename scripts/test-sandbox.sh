#!/usr/bin/env bash
# Smoke-test the sandbox image with the same flags and account the app uses.
set -euo pipefail

# Run from / so `sudo -u sandbox` works: sudo executes the wrapper in the
# caller's working directory and fails with "cannot chdir" when the sandbox
# account cannot traverse it (the repo lives in the app user's 0700 home).
# Every path used below is absolute, so this is safe.
cd /

IMAGE="${ASSISTANT_SANDBOX_IMAGE:-localhost/nexus-code-sandbox:latest}"
WRAPPER="/usr/local/bin/nexus-sandbox-podman"
SANDBOX_USER="${ASSISTANT_SANDBOX_USER:-sandbox}"

PODMAN=(podman)
if [[ -x "${WRAPPER}" ]] && id "${SANDBOX_USER}" >/dev/null 2>&1 && [[ "$(id -un)" != "${SANDBOX_USER}" ]]; then
  if sudo -n -u "${SANDBOX_USER}" "${WRAPPER}" info >/dev/null 2>&1; then
    PODMAN=(sudo -n -u "${SANDBOX_USER}" "${WRAPPER}")
    echo "Testing as dedicated sandbox account: ${SANDBOX_USER}"
  fi
fi

# Use the app's exact user-namespace mapping: keep-id with the dedicated
# account's uid/gid in dedicated mode (see _build_podman_command in
# src/nexus/tools/sandbox.py), 1000:1000 in development mode (the app's
# fallback when no account is configured). Rootless storage re-chowns the
# whole image layer once per *distinct* mapping — minutes of host I/O each
# way — so a hardcoded 1000:1000 here would flip the layer back and storm
# the disk on every test ↔ app alternation.
if [[ "${PODMAN[0]}" == "sudo" ]]; then
  KEEP_ID="uid=$(id -u "${SANDBOX_USER}"),gid=$(id -g "${SANDBOX_USER}")"
  CONTAINER_USER="$(id -u "${SANDBOX_USER}"):$(id -g "${SANDBOX_USER}")"
else
  KEEP_ID="uid=1000,gid=1000"
  CONTAINER_USER="1000:1000"
fi

SCRATCH="$(mktemp -d /tmp/nexus-sandbox-test.XXXXXX)"
# The container writes files as the sandbox uid, which this account cannot
# always clean up afterwards (tools like matplotlib create their cache dirs
# 0700). Sweep as ourselves first; if anything survives, run one throwaway
# container as that uid to drop it, then sweep again.
cleanup_scratch() {
  rm -rf "$SCRATCH" 2>/dev/null || true
  if [[ -e "$SCRATCH" && "${PODMAN[0]}" == "sudo" ]]; then
    (cd / && sudo -n -u "${SANDBOX_USER}" "${WRAPPER}" run --rm --pull=never \
      --network=none --cap-drop=ALL --security-opt=no-new-privileges --read-only \
      --tmpfs /tmp:rw,nosuid,nodev,size=16m,mode=1777 \
      --userns=keep-id:"${KEEP_ID}" --user "${CONTAINER_USER}" \
      --mount type=bind,src="$SCRATCH",dst=/mnt/clean,rw \
      "$IMAGE" sh -c 'find /mnt/clean -mindepth 1 -depth -delete 2>/dev/null; true') || true
    rm -rf "$SCRATCH" 2>/dev/null || true
  fi
}
trap cleanup_scratch EXIT
# The sandbox user must be able to traverse and use the scratch mounts.
chmod 755 "$SCRATCH"
mkdir -p "$SCRATCH/workspace" "$SCRATCH/uploads" "$SCRATCH/outputs"
chmod 777 "$SCRATCH/workspace" "$SCRATCH/outputs"
chmod 755 "$SCRATCH/uploads"

if ! "${PODMAN[@]}" image exists "$IMAGE"; then
  echo "error: image ${IMAGE} is missing; run ./scripts/build-sandbox.sh" >&2
  exit 1
fi

echo "1/5 Running a shell command, Python packages, and writing output files…"
cat > "$SCRATCH/workspace/smoke.py" <<'PY'
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

fig, ax = plt.subplots(figsize=(4, 2.5))
ax.plot(np.arange(10), np.arange(10) ** 2)
fig.tight_layout()
fig.savefig("/mnt/outputs/smoke.png", dpi=100)

pd.DataFrame({"a": [1, 2], "b": [3, 4]}).to_csv("/mnt/outputs/smoke.csv", index=False)
print("python", sys.version.split()[0])
print("numpy", np.__version__, "pandas", pd.__version__)
PY
chmod 644 "$SCRATCH/workspace/smoke.py"
# The scratch tree has no default ACLs (the real workspace inherits them
# from /home/nexus), so open up the paths the container writes through the
# way those ACLs would. Pre-creating the cache dirs also stops tools like
# matplotlib from re-creating them 0700 as the sandbox uid, which this
# account then cannot clean up.
mkdir -p "$SCRATCH/workspace/.tmp/run-test" \
  "$SCRATCH/workspace/.tmp/matplotlib" "$SCRATCH/workspace/.tmp/cache"
chmod 777 "$SCRATCH/workspace/.tmp" "$SCRATCH/workspace/.tmp/run-test" \
  "$SCRATCH/workspace/.tmp/matplotlib" "$SCRATCH/workspace/.tmp/cache"
# Keep env flags in sync with _build_podman_command in src/nexus/tools/sandbox.py.
"${PODMAN[@]}" run --rm \
  --pull=never \
  --network=none \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777 \
  --memory=768m --memory-swap=768m --cpus=1.0 --pids-limit=128 \
  --userns=keep-id:"${KEEP_ID}" --user "${CONTAINER_USER}" --init \
  -v "$SCRATCH/workspace:/workspace:rw" \
  -v "$SCRATCH/uploads:/mnt/useruploads:ro" \
  -v "$SCRATCH/outputs:/mnt/outputs:rw" \
  -w /workspace \
  -e HOME=/tmp -e TMPDIR=/workspace/.tmp/run-test -e TMP=/workspace/.tmp/run-test -e TEMP=/workspace/.tmp/run-test -e XDG_CACHE_HOME=/workspace/.tmp/cache -e MPLCONFIGDIR=/workspace/.tmp/matplotlib -e PYTHONUNBUFFERED=1 -e MPLBACKEND=Agg \
  "$IMAGE" sh -lc 'python -I /workspace/smoke.py && node --version && git --version'

test -s "$SCRATCH/outputs/smoke.png"
test -s "$SCRATCH/outputs/smoke.csv"
echo "   wrote smoke.png and smoke.csv"

echo "2/5 Verifying outbound internet access…"
if "${PODMAN[@]}" run --rm --pull=never --dns 1.1.1.1 --dns 9.9.9.9 \
  --cap-drop=ALL --security-opt=no-new-privileges --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  --userns=keep-id:"${KEEP_ID}" --user "${CONTAINER_USER}" \
  "$IMAGE" sh -lc 'curl -fsS -m 20 -o /dev/null https://example.com'; then
  echo "   internet reachable"
else
  echo "error: the sandbox could not reach the internet" >&2
  exit 1
fi

echo "3/5 Verifying host/LAN egress is blocked…"
FIREWALL_ACTIVE=0
if systemctl is-active --quiet nexus-sandbox-firewall.service 2>/dev/null; then
  FIREWALL_ACTIVE=1
fi
if [[ "${FIREWALL_ACTIVE}" -eq 1 ]]; then
  cat > "$SCRATCH/workspace/egress.py" <<'PY'
import socket
import struct


def gateway():
    try:
        with open("/proc/net/route", encoding="ascii") as handle:
            next(handle)
            for line in handle:
                fields = line.split()
                if len(fields) > 3 and fields[1] == "00000000":
                    return socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
    except OSError:
        pass
    return None


targets = [(host, 22) for host in [gateway()] if host] + [("169.254.169.254", 80)]
for host, port in targets:
    try:
        with socket.create_connection((host, port), timeout=4):
            raise SystemExit(f"reached private address {host}:{port}")
    except socket.timeout:
        continue
    except OSError as exc:
        # A refusal still proves the packet reached the private host, which
        # means the egress guard is not working.
        if getattr(exc, "errno", None) == 111:
            raise SystemExit(f"private address {host}:{port} refused instead of dropping")
raise SystemExit(0)
PY
  chmod 644 "$SCRATCH/workspace/egress.py"
  if "${PODMAN[@]}" run --rm --pull=never --dns 1.1.1.1 \
    --cap-drop=ALL --security-opt=no-new-privileges --read-only \
    --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
    --userns=keep-id:"${KEEP_ID}" --user "${CONTAINER_USER}" \
    -v "$SCRATCH/workspace:/workspace:ro" -w /workspace \
    "$IMAGE" sh -lc 'python -I /workspace/egress.py'; then
    echo "   private addresses correctly dropped"
  else
    echo "error: the sandbox could reach a private address" >&2
    exit 1
  fi
else
  echo "   egress guard not active (development mode); skipping"
fi

echo "4/5 Verifying the root filesystem is read-only…"
if "${PODMAN[@]}" run --rm --pull=never --network=none --cap-drop=ALL \
  --security-opt=no-new-privileges --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  --userns=keep-id:"${KEEP_ID}" --user "${CONTAINER_USER}" \
  "$IMAGE" sh -lc 'if touch /etc/evil 2>/dev/null; then exit 1; fi; exit 0'; then
  echo "   root filesystem correctly read-only"
else
  echo "error: the sandbox could write to the image filesystem" >&2
  exit 1
fi

echo "5/5 Verifying uploads are mounted read-only and outputs writable…"
cat > "$SCRATCH/workspace/probe.py" <<'PY'
from pathlib import Path

Path("/mnt/outputs/probe.txt").write_text("ok", encoding="utf-8")
try:
    Path("/mnt/useruploads/probe.txt").write_text("bad", encoding="utf-8")
except OSError:
    raise SystemExit(0)
raise SystemExit("uploads mount was writable")
PY
chmod 644 "$SCRATCH/workspace/probe.py"
"${PODMAN[@]}" run --rm --pull=never --network=none --cap-drop=ALL \
  --security-opt=no-new-privileges --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m,mode=1777 \
  --userns=keep-id:"${KEEP_ID}" --user "${CONTAINER_USER}" \
  -v "$SCRATCH/workspace:/workspace:ro" \
  -v "$SCRATCH/uploads:/mnt/useruploads:ro" \
  -v "$SCRATCH/outputs:/mnt/outputs:rw" \
  -w /workspace \
  "$IMAGE" sh -lc 'python -I /workspace/probe.py'
echo "   uploads read-only, outputs writable"

echo
echo "Sandbox OK: ${IMAGE}"
