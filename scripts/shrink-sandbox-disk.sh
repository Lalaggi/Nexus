#!/usr/bin/env bash
#
# Shrink the capped Nexus sandbox loop image so the file size exactly
# matches the ext4 filesystem size inside it (no 40G file carrying 5G of
# data). Ext4 cannot shrink online, and truncating the file before
# resizing the filesystem would corrupt it, so the order here is:
# stop app + sandbox containers -> unmount -> e2fsck -> resize2fs ->
# truncate -> verify (blocks*blocksize == file size) -> remount.
#
# Idempotent: if the image is already at/below the computed target it
# exits without changes. Safe by default: without --yes it only prints
# the plan (works unprivileged). Paths/users default to the values in
# /var/lib/nexus-sandbox/manifest (written by setup-sandbox-user.sh);
# override with SANDBOX_DISK, SANDBOX_MOUNT, ASSISTANT_HOME,
# SANDBOX_USER, APP_USER, SANDBOX_TARGET_SIZE (e.g. 16G), SANDBOX_MIN_SIZE.
# Note: if you re-run setup-sandbox-user.sh afterwards, pass
# SANDBOX_SIZE=<current size> or it will record 40G in the manifest.
#
set -euo pipefail

MANIFEST="/var/lib/nexus-sandbox/manifest"
mget() { grep -E "^$1=" "$MANIFEST" 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }

SANDBOX_DISK="${SANDBOX_DISK:-$(mget disk_image)}"
SANDBOX_DISK="${SANDBOX_DISK:-/var/lib/nexus-sandbox.img}"
SANDBOX_MOUNT="${SANDBOX_MOUNT:-$(mget sandbox_mount)}"
SANDBOX_MOUNT="${SANDBOX_MOUNT:-/srv/nexus-sandbox}"
ASSISTANT_HOME="${ASSISTANT_HOME:-$(mget assistant_home)}"
ASSISTANT_HOME="${ASSISTANT_HOME:-/home/nexus}"
SANDBOX_USER="${SANDBOX_USER:-$(mget sandbox_user)}"
SANDBOX_USER="${SANDBOX_USER:-sandbox}"
APP_USER="${APP_USER:-$(mget app_user)}"
APP_USER="${APP_USER:-${SUDO_USER:-server}}"
WRAPPER="/usr/local/bin/nexus-sandbox-podman"
MIN_SIZE="${SANDBOX_MIN_SIZE:-12G}"
TARGET_SIZE="${SANDBOX_TARGET_SIZE:-}"

YES=0
for arg in "$@"; do
  case "$arg" in
    --yes) YES=1 ;;
    --dry-run) YES=0 ;;
    -h|--help)
      echo "usage: sudo $0 [--yes] [--dry-run]   (plan only unless --yes)"; exit 0 ;;
    *) echo "error: unknown argument '$arg'" >&2; exit 2 ;;
  esac
done

say() { printf '\n\033[1;35m==>\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
human() { numfmt --to=iec-i --suffix=B "$1" 2>/dev/null || echo "$1B"; }
# Accepts sizes like 12G, 16GiB, 512M, or plain bytes (G/M/K mean GiB/MiB/KiB).
to_bytes() {
  awk -v s="$1" 'BEGIN{
    if (!match(s, /^[0-9]+(\.[0-9]+)?[KMGTkmgt]?(iB|[iI][bB])?$/)) exit 1
    n = s + 0; u = s; sub(/^[0-9.]+/, "", u); u = tolower(u); sub(/ib$/, "", u)
    m = (u == "k") ? 1024 : (u == "m") ? 1048576 : (u == "g") ? 1073741824 : (u == "t") ? 1099511627776 : 1
    printf "%d", n * m
  }'
}

[[ -f "$SANDBOX_DISK" ]] || { echo "error: $SANDBOX_DISK not found" >&2; exit 1; }
findmnt -n -o SOURCE "$SANDBOX_MOUNT" >/dev/null 2>&1 \
  || { echo "error: $SANDBOX_MOUNT is not mounted; mount it first" >&2; exit 1; }

# Usage from the live mount (df), not dumpe2fs: the on-disk superblock
# counters lag while mounted, df is the kernel's current view.
read -r _ FS_BYTES USED_BYTES _FREE _USE _MNT <<<"$(df -PB1 "$SANDBOX_MOUNT" | tail -n 1)"
FILE_BYTES="$(stat -c %s "$SANDBOX_DISK")"
MIN_BYTES="$(to_bytes "$MIN_SIZE")"

round_up_gib() { local b=$1 g=1073741824; echo $(( ((b + g - 1) / g) * g )); }

if [[ -n "$TARGET_SIZE" ]]; then
  TARGET_BYTES="$(to_bytes "$TARGET_SIZE")"
else
  HEADROOM=$USED_BYTES; (( HEADROOM < 4294967296 )) && HEADROOM=4294967296
  TARGET_BYTES="$(round_up_gib $((USED_BYTES + HEADROOM)))"
  (( TARGET_BYTES < MIN_BYTES )) && TARGET_BYTES="$MIN_BYTES"
fi

plan() {
  cat <<EOF
Shrink plan:
  image:        $SANDBOX_DISK ($(human "$FILE_BYTES"), filesystem $(human "$FS_BYTES"))
  used inside:  $(human "$USED_BYTES")
  target size:  $(human "$TARGET_BYTES") (inside and outside will match exactly)
  mount:        $SANDBOX_MOUNT (+ bind at $ASSISTANT_HOME)
  app user:     $APP_USER (nexus.service will be stopped/restarted)
  sandbox user: $SANDBOX_USER (ephemeral containers will be removed)
EOF
}

if [[ "$YES" -ne 1 ]]; then
  plan
  echo "Dry-run only. Re-run with sudo and --yes to execute."
  exit 0
fi

plan
if (( TARGET_BYTES >= FS_BYTES )); then
  echo "Already at/below target size; nothing to do."
  exit 0
fi
(( TARGET_BYTES > USED_BYTES + 2147483648 )) \
  || { echo "error: target must exceed used space by >2GiB; prune sandbox storage first" >&2; exit 1; }

[[ "${EUID}" -eq 0 ]] || exec sudo -E bash "$0" --yes

APP_UID="$(id -u "$APP_USER")"
SANDBOX_UID="$(mget sandbox_uid)"
SANDBOX_UID="${SANDBOX_UID:-$(id -u "$SANDBOX_USER" 2>/dev/null || echo "")}"
UNMOUNTED=0
APP_STOPPED=0
SANDBOX_STOPPED=0
stop_app() {
  runuser -u "$APP_USER" -- env \
    XDG_RUNTIME_DIR="/run/user/$APP_UID" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$APP_UID/bus" \
    systemctl --user stop nexus.service 2>/dev/null || true
  APP_STOPPED=1
}
start_app() {
  runuser -u "$APP_USER" -- env \
    XDG_RUNTIME_DIR="/run/user/$APP_UID" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$APP_UID/bus" \
    systemctl --user start nexus.service 2>/dev/null || true
  APP_STOPPED=0
}
app_is_active() {
  runuser -u "$APP_USER" -- env \
    XDG_RUNTIME_DIR="/run/user/$APP_UID" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$APP_UID/bus" \
    systemctl --user is-active nexus.service >/dev/null 2>&1
}
stop_sandbox_user() {
  # The sandbox user's lingering session (user manager, podman pause)
  # has its home on this mount and pins it busy; end the session so the
  # mount can be unmounted. It is restarted after the remount.
  loginctl terminate-user "$SANDBOX_USER" >/dev/null 2>&1 || true
  SANDBOX_STOPPED=1
  local i
  for i in $(seq 1 30); do
    pgrep -u "$SANDBOX_USER" >/dev/null 2>&1 || return 0
    sleep 1
  done
  warn "sandbox user processes still alive; escalating"
  pkill -TERM -u "$SANDBOX_USER" 2>/dev/null || true
  sleep 3
  pkill -KILL -u "$SANDBOX_USER" 2>/dev/null || true
}
start_sandbox_user() {
  [[ -n "$SANDBOX_UID" ]] || return 0
  systemctl start "user@${SANDBOX_UID}.service" >/dev/null 2>&1 || true
  local i
  for i in $(seq 1 15); do
    if [[ -S "/run/user/${SANDBOX_UID}/bus" ]]; then SANDBOX_STOPPED=0; return 0; fi
    sleep 1
  done
  warn "sandbox user runtime did not come up cleanly"
}
recover() {
  [[ "$APP_STOPPED" -eq 1 || "$UNMOUNTED" -eq 1 || "$SANDBOX_STOPPED" -eq 1 ]] || return 0
  warn "recovering: remounting sandbox filesystem and restarting services"
  mountpoint -q "$SANDBOX_MOUNT" || mount -o loop,nosuid,nodev,noatime "$SANDBOX_DISK" "$SANDBOX_MOUNT" || true
  mountpoint -q "$ASSISTANT_HOME" || mount --bind "$SANDBOX_MOUNT/home" "$ASSISTANT_HOME" || true
  start_sandbox_user
  start_app
}
trap recover ERR

say "Stopping Nexus and removing ephemeral sandbox containers"
stop_app
for _i in $(seq 1 30); do app_is_active || break; sleep 1; done
if app_is_active; then echo "error: nexus.service did not stop within 30s" >&2; exit 1; fi
if [[ -x "$WRAPPER" ]]; then
  IDS="$(cd / && runuser -u "$SANDBOX_USER" -- "$WRAPPER" ps -aq 2>/dev/null || true)"
  [[ -n "$IDS" ]] && (cd / && runuser -u "$SANDBOX_USER" -- "$WRAPPER" rm -f $IDS) || true
  for _i in $(seq 1 15); do
    LEFT="$(cd / && runuser -u "$SANDBOX_USER" -- "$WRAPPER" ps -aq 2>/dev/null || true)"
    [[ -z "$LEFT" ]] && break
    sleep 1
  done
fi

say "Stopping sandbox user session (its processes pin the mount)"
stop_sandbox_user

if command -v fuser >/dev/null 2>&1; then
  HOLDERS="$(fuser -m "$SANDBOX_MOUNT" 2>&1 | grep -o '[0-9]\+' | tr '\n' ' ' || true)"
  if [[ -n "$HOLDERS" ]]; then
    echo "error: $SANDBOX_MOUNT still in use by PIDs: $HOLDERS" >&2
    exit 1
  fi
fi

say "Unmounting"
if mountpoint -q "$ASSISTANT_HOME"; then umount "$ASSISTANT_HOME"; else echo "$ASSISTANT_HOME not mounted, skipping"; fi
if mountpoint -q "$SANDBOX_MOUNT"; then umount "$SANDBOX_MOUNT"; else echo "$SANDBOX_MOUNT not mounted, skipping"; fi
UNMOUNTED=1

say "Checking filesystem, shrinking it, then truncating the file to match"
e2fsck -fy "$SANDBOX_DISK" >/dev/null
read -r BLOCKS BSIZE <<<"$(dumpe2fs -h "$SANDBOX_DISK" 2>/dev/null \
  | awk -F: '/Block count/{gsub(/ /,"",$2); bc=$2} /Block size/{gsub(/ /,"",$2); bs=$2} END{print bc, bs}')"
: "${BSIZE:=4096}"
TARGET_BLOCKS=$(( TARGET_BYTES / BSIZE ))
resize2fs "$SANDBOX_DISK" "$TARGET_BLOCKS" >/dev/null
truncate -s $((TARGET_BLOCKS * BSIZE)) "$SANDBOX_DISK"
e2fsck -fy "$SANDBOX_DISK" >/dev/null

NEW_BYTES="$(stat -c %s "$SANDBOX_DISK")"
read -r BLOCKS BSIZE <<<"$(dumpe2fs -h "$SANDBOX_DISK" 2>/dev/null \
  | awk -F: '/Block count/{gsub(/ /,"",$2); bc=$2} /Block size/{gsub(/ /,"",$2); bs=$2} END{print bc, bs}')"
if [[ $((BLOCKS * BSIZE)) -ne "$NEW_BYTES" ]]; then
  echo "error: filesystem size ($((BLOCKS * BSIZE))) != file size ($NEW_BYTES) after shrink" >&2
  exit 1
fi

say "Recording new size in manifest and remounting"
TARGET_GIB=$(( NEW_BYTES / 1073741824 ))
if [[ -f "$MANIFEST" ]]; then
  if grep -q '^disk_size=' "$MANIFEST"; then
    sed -i "s/^disk_size=.*/disk_size=${TARGET_GIB}G/" "$MANIFEST"
  else
    echo "disk_size=${TARGET_GIB}G" >> "$MANIFEST"
  fi
fi
mount -o loop,nosuid,nodev,noatime "$SANDBOX_DISK" "$SANDBOX_MOUNT"
mountpoint -q "$ASSISTANT_HOME" || mount --bind "$SANDBOX_MOUNT/home" "$ASSISTANT_HOME"
UNMOUNTED=0
trap - ERR

start_sandbox_user

say "Restarting Nexus"
start_app
sleep 2
curl -fsS -m 5 http://127.0.0.1:8848/api/health >/dev/null 2>&1 \
  && echo "health check OK" || warn "health check did not answer yet; check journalctl --user -u nexus"

echo
echo "Done. image: $(human "$NEW_BYTES") == filesystem: $(human "$NEW_BYTES")"
df -h "$SANDBOX_MOUNT" "$ASSISTANT_HOME"
