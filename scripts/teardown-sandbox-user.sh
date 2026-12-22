#!/usr/bin/env bash
#
# Undo scripts/setup-sandbox-user.sh, removing ONLY what its manifest
# (/var/lib/nexus-sandbox/manifest) records as created by that script:
# fstab lines it added, the wrapper/sudoers drop-ins, the optional nftables
# guard, subuid/subgid ranges it allocated, and the sandbox user if (and
# only if) the script created it. Original data/.env permissions recorded
# in the manifest are restored.
#
# Safe by default: without --yes this only prints the plan (--dry-run).
# The disk image and data on it are KEPT unless --purge-data is passed.
#
#   sudo ./scripts/teardown-sandbox-user.sh --yes [--purge-data]
#
set -euo pipefail

MANIFEST_DIR="/var/lib/nexus-sandbox"
MANIFEST="${MANIFEST_DIR}/manifest"

YES=0
PURGE_DATA=0
for arg in "$@"; do
  case "${arg}" in
    --yes) YES=1 ;;
    --dry-run) YES=0 ;;
    --purge-data) PURGE_DATA=1 ;;
    -h|--help)
      echo "usage: sudo $0 [--yes] [--purge-data] [--dry-run]" >&2
      exit 0 ;;
    *) echo "error: unknown argument '${arg}'" >&2; exit 2 ;;
  esac
done

# --- read manifest (last value wins for scalar keys) -----------------------
mget() { grep -E "^$1=" "${MANIFEST}" 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }

if [[ -f "${MANIFEST}" ]]; then
  SANDBOX_USER="$(mget sandbox_user)"
  CREATED_USER="$(mget created_user)"
  SANDBOX_MOUNT="$(mget sandbox_mount)"
  ASSISTANT_HOME_DIR="$(mget assistant_home)"
  DISK_IMAGE="$(mget disk_image)"
  SUBUID_ADDED="$(mget subuid_added)"
  SUBGID_ADDED="$(mget subgid_added)"
  FIREWALL="$(mget firewall)"
  DATA_MODE_BEFORE="$(mget data_mode_before)"
  ENV_MODE_BEFORE="$(mget env_mode_before)"
  APP_USER="$(mget app_user)"
else
  echo "warning: no manifest at ${MANIFEST}; falling back to default paths." >&2
  echo "Only artifacts matching the known Nexus names will be considered." >&2
  SANDBOX_USER="${SANDBOX_USER:-sandbox}"
  CREATED_USER="no"
  SANDBOX_MOUNT="${SANDBOX_MOUNT:-/srv/nexus-sandbox}"
  ASSISTANT_HOME_DIR="${ASSISTANT_HOME:-/home/nexus}"
  DISK_IMAGE="${SANDBOX_DISK:-/var/lib/nexus-sandbox.img}"
  SUBUID_ADDED="no"; SUBGID_ADDED="no"; FIREWALL="no"
  DATA_MODE_BEFORE=""; ENV_MODE_BEFORE=""; APP_USER=""
fi
WRAPPER="$(mget wrapper)"; [[ -n "${WRAPPER}" ]] || WRAPPER="/usr/local/bin/nexus-sandbox-podman"
SUDOERS="$(mget sudoers)"; [[ -n "${SUDOERS}" ]] || SUDOERS="/etc/sudoers.d/nexus-sandbox"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

plan() {
  cat <<EOF
Teardown plan (manifest: ${MANIFEST}):
  - sandbox user:        ${SANDBOX_USER} (created by setup: ${CREATED_USER})
  - capped mount:        ${SANDBOX_MOUNT} (image ${DISK_IMAGE})
  - assistant home bind: ${ASSISTANT_HOME_DIR}
  - wrapper/sudoers:     ${WRAPPER}, ${SUDOERS}
  - firewall installed:  ${FIREWALL}
  - purge data/image:    $([[ "${PURGE_DATA}" -eq 1 ]] && echo YES || echo no)
EOF
}

if [[ "${YES}" -ne 1 ]]; then
  plan
  echo "Dry-run only. Re-run with --yes to execute."
  exit 0
fi

if [[ "${EUID}" -ne 0 ]]; then
  exec sudo -E bash "${PROJECT_ROOT}/scripts/teardown-sandbox-user.sh" "$@"
fi

plan
say() { printf '\n==> %s\n' "$*"; }
warnskip() { printf 'warning: %s (skipping)\n' "$*" >&2; }

# --- firewall (only if the manifest says setup installed it) ---------------
if [[ "${FIREWALL}" == "yes" ]]; then
  say "Removing nftables egress guard"
  systemctl disable --now nexus-sandbox-firewall.service 2>/dev/null || warnskip "firewall unit not active"
  rm -f /etc/systemd/system/nexus-sandbox-firewall.service \
        /usr/local/sbin/nexus-sandbox-firewall \
        /etc/nexus-sandbox-firewall.nft
  systemctl daemon-reload 2>/dev/null || true
  nft delete table inet assistant_sandbox 2>/dev/null || true
fi

# --- wrapper / sudoers (only files that are recognisably ours) -------------
say "Removing Podman wrapper and sudoers rule"
if [[ -f "${WRAPPER}" ]] && grep -q "nexus-sandbox" "${WRAPPER}" 2>/dev/null; then
  rm -f "${WRAPPER}"
else
  warnskip "${WRAPPER} missing or not ours"
fi
if [[ -f "${SUDOERS}" ]] && grep -q "nexus-sandbox" "${SUDOERS}" 2>/dev/null; then
  rm -f "${SUDOERS}"
else
  warnskip "${SUDOERS} missing or not ours"
fi

# --- fstab lines recorded by setup ------------------------------------------
say "Removing recorded fstab lines"
if [[ -f "${MANIFEST}" ]]; then
  while IFS= read -r line; do
    [[ -n "${line}" ]] || continue
    if grep -qF -- "${line}" /etc/fstab 2>/dev/null; then
      grep -vxF -- "${line}" /etc/fstab > /etc/fstab.nexus-tmp
      cat /etc/fstab.nexus-tmp > /etc/fstab
      rm -f /etc/fstab.nexus-tmp
      echo "removed fstab line: ${line}"
    fi
  done < <(grep -E '^fstab_line=' "${MANIFEST}" | cut -d= -f2- || true)
fi

# --- mounts (bind first, then the loop mount) --------------------------------
say "Unmounting"
if mountpoint -q "${ASSISTANT_HOME_DIR}" 2>/dev/null; then
  umount "${ASSISTANT_HOME_DIR}" && echo "unmounted ${ASSISTANT_HOME_DIR}" || warnskip "could not unmount ${ASSISTANT_HOME_DIR}"
fi
if mountpoint -q "${SANDBOX_MOUNT}" 2>/dev/null; then
  umount "${SANDBOX_MOUNT}" && echo "unmounted ${SANDBOX_MOUNT}" || warnskip "could not unmount ${SANDBOX_MOUNT}"
fi

# --- subuid/subgid + user (only what setup added/created) --------------------
if [[ "${SUBUID_ADDED}" == "yes" && -n "${SANDBOX_USER}" ]]; then
  sed -i "\|^${SANDBOX_USER}:|d" /etc/subuid 2>/dev/null || warnskip "subuid cleanup"
fi
if [[ "${SUBGID_ADDED}" == "yes" && -n "${SANDBOX_USER}" ]]; then
  sed -i "\|^${SANDBOX_USER}:|d" /etc/subgid 2>/dev/null || warnskip "subgid cleanup"
fi
if [[ "${CREATED_USER}" == "yes" && -n "${SANDBOX_USER}" ]] && getent passwd "${SANDBOX_USER}" >/dev/null; then
  say "Removing sandbox user ${SANDBOX_USER}"
  loginctl disable-linger "${SANDBOX_USER}" 2>/dev/null || true
  userdel "${SANDBOX_USER}" || warnskip "userdel ${SANDBOX_USER} failed (logged-in sessions?)"
fi

# --- restore recorded permissions --------------------------------------------
if [[ -n "${DATA_MODE_BEFORE}" && -d "${PROJECT_ROOT}/data" ]]; then
  chmod "${DATA_MODE_BEFORE}" "${PROJECT_ROOT}/data" || warnskip "data mode restore"
fi
if [[ -n "${ENV_MODE_BEFORE}" && -f "${PROJECT_ROOT}/.env" ]]; then
  chmod "${ENV_MODE_BEFORE}" "${PROJECT_ROOT}/.env" || warnskip ".env mode restore"
fi

# --- data (kept by default) ---------------------------------------------------
if [[ "${PURGE_DATA}" -eq 1 ]]; then
  say "Purging capped-storage data (--purge-data)"
  [[ -n "${DISK_IMAGE}" && -f "${DISK_IMAGE}" ]] && rm -f "${DISK_IMAGE}"
  if [[ -d "${SANDBOX_MOUNT}/home" ]]; then
    rm -rf "${SANDBOX_MOUNT}/home"
  fi
  echo "purged ${DISK_IMAGE} and ${SANDBOX_MOUNT}/home"
else
  echo "Kept disk image ${DISK_IMAGE} and data under ${SANDBOX_MOUNT} (pass --purge-data to remove)."
fi

rm -rf "${MANIFEST_DIR}"
echo
echo "Teardown complete. The app will fall back to development-mode sandboxing"
echo "until setup-sandbox-user.sh is run again."
