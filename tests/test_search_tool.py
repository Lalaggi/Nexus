"""Tests for the web_search tool (SearXNG HTTP mocked)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from nexus.config import CONFIG
from nexus.tools.base import ToolContext
from nexus.tools.search import search


class _FakeResponse:
    def __init__(self, payload: dict[str, Any], status: int = 200):
        self._payload = payload
        self.status_code = status
        self.text = ""

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=self)  # type: ignore[arg-type]

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    def __init__(self, payload: dict[str, Any], status: int = 200):
        self._payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url: str, params: dict[str, str], timeout: float = 18.0):
        assert "search" in url
        assert params["q"]
        return _FakeResponse(self._payload, self.status)


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(CONFIG, "home", home)
    for area in ("useruploads", "outputs", ".workspaces"):
        (home / area / "c").mkdir(parents=True)
    return ToolContext(chat_id="c", db=None)  # type: ignore[arg-type]


async def test_search_returns_ranked_results(ctx, monkeypatch):
    payload = {
        "results": [
            {
                "title": "Nexus docs",
                "url": "https://example.com/docs",
                "content": "  Nexus   is   great  ",
                "engine": "google",
            },
            {"title": "Other", "url": "https://example.com/other", "content": "snippet"},
        ]
    }
    monkeypatch.setattr("httpx.AsyncClient", lambda *a, **k: _FakeClient(payload))

    result = await search(ctx, {"query": "nexus docs", "num_results": 5})

    assert result.ok is True
    assert result.summary == "2 results"
    assert "Nexus docs" in result.content
    assert "https://example.com/docs" in result.content
    assert result.data["query"] == "nexus docs"
    assert result.data["results"][0]["title"] == "Nexus docs"
    assert result.data["results"][0]["snippet"] == "Nexus is great"


async def test_search_clamps_num_results(ctx, monkeypatch):
    payload = {
        "results": [
            {"title": f"R{i}", "url": f"https://example.com/{i}", "content": "c"}
            for i in range(12)
        ]
    }
    monkeypatch.setattr("httpx.AsyncClient", lambda *a, **k: _FakeClient(payload))

    result = await search(ctx, {"query": "x", "num_results": 100})

    assert len(result.data["results"]) == 10


async def test_search_empty_query_rejected(ctx):
    result = await search(ctx, {"query": "   "})
    assert result.ok is False
    assert result.summary == ""


async def test_search_http_error_degraded(ctx, monkeypatch):
    monkeypatch.setattr(
        "httpx.AsyncClient",
        lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")),
    )
    result = await search(ctx, {"query": "x"})
    assert result.ok is False
    assert "unavailable" in result.content


async def test_search_invalid_json_degraded(ctx, monkeypatch):
    class _BadJSONResponse:
        def raise_for_status(self):
            return None

        def json(self):
            raise ValueError("nope")

    class _BadJSON:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params, timeout=18.0):
            return _BadJSONResponse()

    monkeypatch.setattr("httpx.AsyncClient", lambda *a, **k: _BadJSON())
    result = await search(ctx, {"query": "x"})
    assert result.ok is False
    assert "invalid response" in result.content


async def test_search_time_range_passed_through(ctx, monkeypatch):
    captured: dict[str, str] = {}

    class _CapClient:
        def __init__(self, payload):
            self._payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params, timeout=18.0):
            captured.update(params)
            return _FakeResponse(self._payload)

    monkeypatch.setattr(
        "httpx.AsyncClient",
        lambda *a, **k: _CapClient({"results": []}),
    )
    await search(ctx, {"query": "x", "time_range": "week"})
    assert captured["time_range"] == "week"
