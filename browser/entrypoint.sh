#!/bin/sh
# Launch headless Chromium with CDP listening for the Nexus driver.
# Chromium's own sandbox is kept when the kernel allows unprivileged user
# namespaces inside the container; NEXUS_BROWSER_NO_SANDBOX=1 (set by
# browser_container.py only when explicitly configured) adds --no-sandbox.
set -eu

CHROME="$(python -c 'from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    print(p.chromium.executable_path)')"

ARGS="--headless --disable-gpu --disable-dev-shm-usage --no-first-run \
--disable-back-forward-cache \
--no-default-browser-check --hide-scrollbars \
--remote-debugging-address=0.0.0.0 --remote-debugging-port=9222 \
--remote-allow-origins=* --user-data-dir=/tmp/browser-profile \
--window-size=1280,900"

if [ "${NEXUS_BROWSER_NO_SANDBOX:-0}" = "1" ]; then
  ARGS="$ARGS --no-sandbox"
fi

# Chromium binds CDP to container-loopback only; forward the container port
# Podman publishes (9223) to it. Backgrounded: survives the exec below.
python3 /usr/local/bin/nexus-cdp-forwarder &

# Word-splitting intentional: ARGS is a fixed flag list built above.
# shellcheck disable=SC2086
exec "$CHROME" $ARGS
