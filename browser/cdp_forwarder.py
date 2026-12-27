#!/usr/bin/env python3
"""Forward container-port 9223 to Chromium's loopback-only CDP on 9222.

Modern Chromium ignores --remote-debugging-address and binds CDP to
127.0.0.1 inside the container, where Podman's published port (forwarded to
the container IP) cannot reach it. This stdlib-only TCP forwarder listens on
the container's own network namespace port 9223 and pumps bytes to
127.0.0.1:9222. Host-side, that port is still published on loopback only
(see browser_container.py), so CDP is never reachable from the LAN.
"""

import socket
import threading

LISTEN_PORT = 9223
TARGET = ("127.0.0.1", 9222)


def _pump(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle(client: socket.socket) -> None:
    try:
        upstream = socket.create_connection(TARGET, timeout=10)
    except OSError:
        client.close()
        return
    threading.Thread(target=_pump, args=(client, upstream), daemon=True).start()
    _pump(upstream, client)
    client.close()
    upstream.close()


def main() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("0.0.0.0", LISTEN_PORT))
    server.listen(16)
    while True:
        client, _addr = server.accept()
        threading.Thread(target=_handle, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()
