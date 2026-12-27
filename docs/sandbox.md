# Sandbox

The sandbox is an isolated Linux container for code execution. It is what makes the `sandbox` tool genuinely useful while keeping your real files, home directory, API keys, and LAN out of reach.

## Modes

`/api/health` reports the sandbox mode:

- `dedicated user sandbox` — the recommended mode. A dedicated `sandbox` user runs containers through a root-owned Podman wrapper, with a size-capped ext4 loop filesystem and narrow ACLs. Set up with `sudo ./scripts/setup-sandbox-user.sh`. The status also reports `isolation: dedicated|partial|development`; `partial` (account exists, wrapper missing) and `development` carry a warning instead of presenting fallback storage as fully isolated.
- `current user (development mode)` — fallback. The app uses your own rootless Podman and `data/home/` for files. Convenient for development but does **not** isolate the sandbox from your account (and `df` inside the sandbox then reports the host filesystem).

## What setup-sandbox-user.sh creates

Run `sudo ./scripts/setup-sandbox-user.sh`. It creates:

1. A dedicated, passwordless `sandbox` account (no login shell, no SSH).
2. A 40 GB ext4 loop image at `/var/lib/nexus-sandbox.img`, mounted at `/srv/nexus-sandbox` (with an fstab entry).
3. `/home/nexus` bind-mounted from that image, owned by you, with narrow ACLs for the sandbox account.
4. A root-owned Podman wrapper at `/usr/local/bin/nexus-sandbox-podman` plus a sudoers rule so the app can run containers as `sandbox` but not as root.
5. The sandbox image (`localhost/nexus-code-sandbox:latest`), built as the sandbox account from `sandbox/Containerfile`.

The script is idempotent and records every artifact it creates in `/var/lib/nexus-sandbox/manifest`. `--dry-run` prints the plan without changes or root. The host nftables egress guard is **off by default** (a UID-keyed host-wide table conflicts with ufw/iptables-nft and Podman's network helpers); pass `--with-firewall` to install it explicitly. Undo everything recorded with `sudo ./scripts/teardown-sandbox-user.sh --yes` (dry-run by default; data is kept unless `--purge-data` is passed; pre-existing users/files the script did not create are never removed). Upgrades from older script versions with an existing disk image but no manifest require `--adopt-existing` on re-run.

Prerequisites: rootless Podman, and the tools the script checks for — `truncate`, `mkfs.ext4` (e2fsprogs), `mount`/`findmnt` (util-linux), `setfacl` (the `acl` package — often not installed by default), `useradd`/`usermod` (shadow), `visudo` (sudo), and `loginctl` (systemd). On Debian/Ubuntu: `sudo apt-get install -y --no-install-recommends acl e2fsprogs podman`. A pre-existing `sandbox` account is adopted, not replaced (its home moves onto the capped filesystem; set its shell to `/usr/sbin/nologin` yourself if it had a login shell).

Two behaviors worth knowing after setup:

- **The app invokes the wrapper from `/`.** `sudo -u sandbox` runs the wrapper in the caller's working directory and refuses with `cannot chdir` when the target account cannot traverse it — the app lives inside the app user's 0700 home, so this is mandatory for the probes and every tool call. The helper scripts do the same.
- **The first sandbox run per user-namespace mapping is slow** (minutes): rootless Podman re-chowns the whole image layer for each distinct `--userns=keep-id` mapping (`storage-chown-by-maps`), once per mapping. Runs with the warmed mapping then start in about a second. A first run can outlast the default 90s tool timeout — retry the call once the warm-up finishes. `test-sandbox.sh` uses the app's exact mapping (the dedicated account's uid/gid), so testing never flips the layer back. The re-chown burst also shows as maxed I/O on both the root disk and the loop device in monitors such as btop: the loop image file physically lives on the root filesystem, so it is one underlying burst counted against both.

## Migrating existing data into the capped filesystem

If the app ran in development/partial mode before setup, uploads, outputs, and workspaces live in `data/home/`. The database stores only metadata (no absolute paths), so moving the files is safe. With the app stopped:

```bash
systemctl --user stop nexus.service
rsync -a data/home/ /home/nexus/          # then verify: rsync -an --stats data/home/ /home/nexus/
# Re-apply the sandbox ACLs the setup script would have created fresh dirs with:
setfacl -m u:sandbox:x /home/nexus
setfacl -R -m u:sandbox:rX /home/nexus/useruploads
find /home/nexus/useruploads -type d -exec setfacl -d -m u:sandbox:rX {} +
for writable in /home/nexus/outputs /home/nexus/.workspaces; do
  setfacl -R -m u:sandbox:rwX -m u:server:rwX "$writable"
  find "$writable" -type d -exec setfacl -d -m u:sandbox:rwX -m u:server:rwX {} +
done
systemctl --user start nexus.service
```

`data/home/` is deliberately left in place afterwards: it costs ~5 GB, still works as the app's fallback location if the loop mount ever fails to come up, and can be deleted once you are confident everything moved.

## Per-call isolation

Each `sandbox` call is an ephemeral container (`--rm`):

- Read-only root filesystem (`--read-only`), dropped capabilities (`--cap-drop=ALL`), `no-new-privileges`, `--init`.
- Memory/CPU/PID limits: `--memory=768m`, `--cpus=1.0`, `--pids-limit=128`, `--ulimit nofile=256:256`.
- User namespaces: `--userns=keep-id` maps the dedicated host sandbox account onto the container's UID 1000, so bind-mounted files belong to the sandbox account and never to your main home.
- No host home, no app database, no API keys baked into the image.
- Mounts (per chat):
  - `/workspace` — read-write scratch, persists for this conversation
  - `/mnt/useruploads` — read-only uploads
  - `/mnt/outputs` — read-write, user-visible outputs
- Outbound internet allowed via Podman's rootless networking; private-IP literals and network-recon patterns (`/proc/mounts`, `mount`, `lsblk`, …) are blocked in commands by the app. No host firewall is installed by default.
- `TMPDIR` points at a per-call directory on `/workspace` (disk), so pip installs unpack there instead of exhausting the small `/tmp` tmpfs (`ASSISTANT_SANDBOX_TMPFS_SIZE`, default `256m`).

## Persistent Python packages

Each container is fresh (`--rm`), so packages installed into the container's site-packages vanish when it exits. Instead, `/workspace/.python-packages` is mounted and on `PYTHONPATH`/`PIP_TARGET`, so pip installs survive across sandbox calls. Before every run, `sitecustomize.py` and `usercustomize.py` are removed from that directory and the user site is disabled, so a file dropped by one turn cannot silently execute in later turns.

> A maliciously named module could still shadow a future import; the container limits blast radius per call, not confidentiality across turns in the same chat.

## Outputs and links

The model writes anything the user should see to `/mnt/outputs` and links it as `[name](file:///mnt/outputs/name)`. New/updated files in outputs are reported in the tool result with `file://` links. Active content (HTML, SVG, XML, JavaScript) is served as `text/plain` with a sandbox CSP rather than rendered on the app origin.

## Rebuilding the sandbox image

After editing `sandbox/Containerfile`:

```bash
./scripts/build-sandbox.sh
./scripts/test-sandbox.sh
```

## Network isolation

The sandbox runs on the default Podman bridge network (`podman`, subnet `10.88.0.0/16`) with outbound internet and DNS allowed. Classical container escape vectors (capabilities, seccomp, mount propagation, container sockets) are all blocked, but **LAN access from inside the container is not blocked at the host network layer** on this system.

### Why host-level network isolation isn't available

Rootless Podman on this system uses slirp4netns/pasta for networking, which NATs container traffic to the host's IP. This means:

- **Bridge networks can't be created** — rootless Podman lacks `CAP_NET_ADMIN`, and the `br_netfilter` kernel module isn't loaded.
- **Source-IP iptables matching doesn't work** — container traffic appears to come from the host's IP, not the container's IP.
- **`--uid-owner` iptables matching doesn't work** — the kernel lacks the `xt_owner` module.

Full LAN isolation would require host network configuration (nftables rules, a dedicated bridge, or `--network=none`) which is outside the scope of `sandbox.py`.

### App-layer defenses (what `sandbox.py` does)

Two pre-flight checks run before any command reaches the container:

1. **Private IP blocker** (`sandbox_block_private_ips`, default `true`) — rejects commands containing raw private IP literals (`192.168.x.x`, `10.x.x.x`, `127.0.0.1`, `169.254.x.x`, `0.0.0.0`, IPv6 link-local/multicast, etc.). Stops naive commands like `curl http://192.168.50.1`.

2. **Network reconnaissance blocker** — rejects commands containing patterns that reveal network topology or host internals (`ip route`, `ip addr`, `/proc/net/*`, `/proc/mounts`, `/proc/*/mountinfo`, `mount`, `lsblk`, `ifconfig`, `netstat`, `ss`, etc.). Stops a model from deriving the gateway IP programmatically to bypass the IP blocker. (`df` is deliberately allowed: it is legitimate disk debugging, and with `TMPDIR` on `/workspace` its output is no longer misleading.)

These are defense-in-depth, not a perimeter. A determined model can still bypass them via obfuscation, DNS rebinding, or connecting through a public proxy.

### If you need stronger network isolation

- **`ASSISTANT_SANDBOX_NETWORK=false`** — disables all outbound network access inside the sandbox (`--network=none`). Public internet, curl, git clone, etc. won't work, but LAN access is impossible.
- **Host-level firewall** — nftables/iptables rules on the host keyed on the sandbox user's UID or the Podman bridge interface. Requires root and kernel modules that may not be available.
- **Guest VLAN** — put the sandbox host on a separate VLAN with no LAN access. Requires router support.

## Security boundaries

- The sandbox protects your home directory and keys from the model's code, not the app process from you. The app user can still read its own data and the encryption key.
- This is a single-user app by design. Do not share one instance between people who should not see each other's conversations; run a separate instance per person.
