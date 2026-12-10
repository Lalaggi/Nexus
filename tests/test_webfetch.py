from __future__ import annotations

import socket

import pytest

from nexus.tools import webfetch


def _fake_addrinfo(*addresses: str):
    return [
        (socket.AF_INET6 if ":" in address else socket.AF_INET, 1, 6, "", (address, 0))
        for address in addresses
    ]


async def test_prepare_request_pins_the_resolved_address(monkeypatch):
    calls: list[tuple[str, int]] = []

    def fake_resolve(host: str, port: int) -> str:
        calls.append((host, port))
        return "93.184.216.34"

    monkeypatch.setattr(webfetch, "_resolve_public", fake_resolve)

    pinned, headers, extensions = await webfetch._prepare_request("https://example.com/report?id=3")

    # The hostname is resolved exactly once; the request itself goes to the
    # validated address so a second DNS answer cannot redirect it to localhost.
    assert calls == [("example.com", 443)]
    assert pinned == "https://93.184.216.34:443/report?id=3"
    assert headers == {"Host": "example.com"}
    assert extensions == {"sni_hostname": "example.com"}


async def test_prepare_request_keeps_explicit_port_and_http_semantics(monkeypatch):
    monkeypatch.setattr(webfetch, "_resolve_public", lambda host, port: "93.184.216.34")

    pinned, headers, extensions = await webfetch._prepare_request("http://example.com:8080/path")

    assert pinned == "http://93.184.216.34:8080/path"
    assert headers == {"Host": "example.com:8080"}
    assert extensions == {}


async def test_prepare_request_brackets_ipv6_addresses(monkeypatch):
    monkeypatch.setattr(webfetch, "_resolve_public", lambda host, port: "2606:2800:220:1::1")

    pinned, headers, _extensions = await webfetch._prepare_request("https://example.com/")

    assert pinned == "https://[2606:2800:220:1::1]:443/"
    assert headers["Host"] == "example.com"


async def test_prepare_request_brackets_ipv6_host_header(monkeypatch):
    monkeypatch.setattr(webfetch, "_resolve_public", lambda host, port: "2606:2800:220:1::1")

    pinned, headers, _extensions = await webfetch._prepare_request("https://[2606:2800:220:1::1]/")

    assert pinned == "https://[2606:2800:220:1::1]:443/"
    assert headers["Host"] == "[2606:2800:220:1::1]"


def test_resolve_public_rejects_non_global_answers(monkeypatch):
    monkeypatch.setattr(webfetch.socket, "getaddrinfo", lambda *a, **k: _fake_addrinfo("127.0.0.1"))

    with pytest.raises(ValueError, match="Private"):
        webfetch._resolve_public("example.com", 80)


def test_resolve_public_rejects_mixed_public_and_private_answers(monkeypatch):
    monkeypatch.setattr(
        webfetch.socket,
        "getaddrinfo",
        lambda *a, **k: _fake_addrinfo("93.184.216.34", "169.254.169.254"),
    )

    with pytest.raises(ValueError, match="Private"):
        webfetch._resolve_public("example.com", 80)


LONG_PAGE = (
    "# Alpha\n\n"
    + ("alpha body text. " * 200)
    + "\n\n## Installation\n\n"
    + ("install steps here. " * 200)
    + "\n\n## Troubleshooting\n\n"
    + ("fix the thing. " * 200)
)


def _stub_fetch(monkeypatch, text: str = LONG_PAGE):
    """Replace the network fetch with a fixed extracted page."""
    monkeypatch.setattr(webfetch, "_prepare_request", _fake_prepare)
    monkeypatch.setattr(webfetch, "_extract_html", lambda raw, url: ("Long Page", text))


async def _fake_prepare(url: str):
    return (url, {}, {})


class _FakeResponse:
    status_code = 200
    headers = {"content-type": "text/html"}

    def raise_for_status(self):
        return None

    async def aiter_bytes(self):
        yield b"<html><body>stub</body></html>"


class _FakeStreamCtx:
    async def __aenter__(self):
        return _FakeResponse()

    async def __aexit__(self, *exc):
        return False


class _FakeClient:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, *a, **k):
        return _FakeStreamCtx()


async def _fetch(monkeypatch, args: dict):
    _stub_fetch(monkeypatch)
    monkeypatch.setattr(webfetch.httpx, "AsyncClient", _FakeClient)
    return await webfetch.webfetch(None, {"url": "https://example.com/long", **args})


async def test_start_char_reads_second_window(monkeypatch):
    first = await _fetch(monkeypatch, {"max_chars": 1000})
    assert first.ok and first.data["truncated"] is True
    assert first.data["start_char"] == 0 and first.data["end_char"] == 1000
    assert "start_char=1000" in first.content

    second = await _fetch(monkeypatch, {"max_chars": 1000, "start_char": 1000})
    assert second.ok and second.data["start_char"] == 1000
    assert "Installation" not in second.content or second.data["end_char"] > 1000


async def test_section_jumps_to_heading(monkeypatch):
    result = await _fetch(monkeypatch, {"section": "installation", "max_chars": 1000})
    assert result.ok
    assert result.data["start_char"] > 0
    assert "## Installation" in result.content
    assert "alpha body text" not in result.content


async def test_query_jumps_to_phrase_with_context(monkeypatch):
    result = await _fetch(monkeypatch, {"query": "fix the thing", "max_chars": 1000})
    assert result.ok
    assert "fix the thing" in result.content
    assert result.data["start_char"] > 0


async def test_section_not_found_lists_outline(monkeypatch):
    result = await _fetch(monkeypatch, {"section": "nonexistent heading"})
    assert not result.ok
    assert "Installation" in result.content  # outline offered as recovery


async def test_start_char_past_end_is_an_error(monkeypatch):
    result = await _fetch(monkeypatch, {"start_char": 10**9})
    assert not result.ok
    assert "past the end" in result.content


async def test_section_and_query_are_mutually_exclusive(monkeypatch):
    result = await _fetch(monkeypatch, {"section": "Installation", "query": "install"})
    assert not result.ok


def test_resolve_public_prefers_ipv4(monkeypatch):
    monkeypatch.setattr(
        webfetch.socket,
        "getaddrinfo",
        lambda *a, **k: _fake_addrinfo("2606:2800:220:1::1", "93.184.216.34"),
    )

    assert webfetch._resolve_public("example.com", 80) == "93.184.216.34"
