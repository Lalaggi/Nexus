from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone

import httpx
import pytest

from nexus.providers import (
    ProviderError,
    ProviderSpec,
    StreamClient,
    _error_detail,
    sanitize_tool_call_arguments,
)
from nexus.retry import (
    RetryPolicy,
    is_retryable,
    next_delay,
    parse_retry_after_ms,
)


def _provider() -> ProviderSpec:
    return ProviderSpec(
        id="test",
        label="Test Provider",
        base_url="https://example.test/v1",
        model_id="test/model",
        key_name="test_key",
        docs="https://example.test",
    )


def _policy(**overrides) -> RetryPolicy:
    values = {
        "max_attempts": 3,
        "base_delay": 0.0,
        "max_delay": 0.0,
        "retry_after_max": 900.0,
        "jitter": 0.0,
        "timeout_attempts": 3,
    }
    values.update(overrides)
    return RetryPolicy(**values)


def test_parse_retry_after_ms_reads_milliseconds():
    assert parse_retry_after_ms({"retry-after-ms": "750"}) == 750


def test_parse_retry_after_ms_reads_seconds():
    assert parse_retry_after_ms({"Retry-After": "30"}) == 30_000


def test_parse_retry_after_ms_reads_http_date_with_reference_time():
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    headers = {"retry-after": "Thu, 01 Jan 2026 12:00:30 GMT"}
    assert parse_retry_after_ms(headers, now=now) == 30_000


def test_parse_retry_after_ms_clamps_and_ignores_invalid_values():
    now = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert parse_retry_after_ms({"retry-after": "-5"}, max_ms=1000, now=now) == 0
    assert parse_retry_after_ms({"retry-after-ms": "999999"}, max_ms=1000, now=now) == 1000
    assert parse_retry_after_ms({"retry-after": "not-a-date"}, now=now) is None
    assert parse_retry_after_ms({}, now=now) is None


def test_parse_retry_after_ms_prefers_milliseconds_over_seconds():
    headers = {"retry-after-ms": "250", "retry-after": "30"}
    assert parse_retry_after_ms(headers) == 250


@pytest.mark.parametrize("status", [408, 409, 425, 429, 500, 502, 503, 504, 529])
def test_transient_statuses_are_retryable(status):
    assert is_retryable(status) is True


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_auth_and_invalid_request_failures_are_terminal(status):
    assert is_retryable(status) is False


def test_quota_and_billing_exhaustion_is_terminal():
    assert is_retryable(402) is False
    assert is_retryable(429, "You exceeded your current quota, please check billing") is False
    assert is_retryable(429, "insufficient_quota") is False
    assert is_retryable(403, "quota exhausted") is False


def test_x_should_retry_header_overrides_classification():
    assert is_retryable(429, headers={"x-should-retry": "false"}) is False
    assert is_retryable(400, headers={"X-Should-Retry": "true"}) is True


def test_next_delay_is_exponential_and_capped():
    assert [next_delay(n, base_delay=2, max_delay=10, jitter=0) for n in range(5)] == [
        2.0,
        4.0,
        8.0,
        10.0,
        10.0,
    ]


def test_next_delay_honours_provider_delay_when_longer():
    assert next_delay(0, 30_000, base_delay=2, max_delay=10, jitter=0) == 30.0
    assert next_delay(0, 1_000, base_delay=2, max_delay=10, jitter=0) == 2.0


def test_next_delay_jitter_stays_within_bounds_and_respects_cap():
    rng = random.Random(7)
    for _ in range(200):
        assert 1.6 <= next_delay(0, base_delay=2, max_delay=10, jitter=0.2, rng=rng) <= 2.4
    for _ in range(200):
        # The positive half of the jitter is clipped by the per-gap cap.
        assert 8.0 <= next_delay(8, base_delay=2, max_delay=10, jitter=0.2, rng=rng) <= 10.0


def test_error_detail_preserves_upstream_raw():
    import json

    body = json.dumps(
        {
            "error": {
                "message": "Provider returned error",
                "code": 400,
                "metadata": {"raw": "tools.0.arguments: invalid JSON"},
            }
        }
    )
    assert _error_detail(body) == "Provider returned error: tools.0.arguments: invalid JSON"
    # Without metadata.raw the generic message is returned unchanged.
    assert _error_detail('{"error":{"message":"rate limited"}}') == "rate limited"


def test_sanitize_tool_call_arguments_replaces_only_malformed_calls():
    messages = [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_bad",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": '{"path":"dropship-audit.md"',
                    },
                },
                {
                    "id": "call_ok",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "a.md"}'},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "call_bad", "name": "write_file", "content": "bad JSON"},
    ]

    cleaned, replaced = sanitize_tool_call_arguments(messages)

    assert replaced == 1
    calls = cleaned[1]["tool_calls"]
    assert calls[0]["function"]["arguments"] == "{}"
    assert calls[1]["function"]["arguments"] == '{"path": "a.md"}'
    # The paired tool result stays attached, and the input is not mutated.
    assert cleaned[2] == messages[2]
    assert messages[1]["tool_calls"][0]["function"]["arguments"] == '{"path":"dropship-audit.md"'


async def _collect_messages(client: StreamClient, messages, **kwargs):
    chunks = []
    async for chunk in client.stream(messages, **kwargs):
        chunks.append(chunk)
    return chunks


async def test_stream_retries_400_once_with_sanitized_tool_arguments():
    import json

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        arguments = body["messages"][1]["tool_calls"][0]["function"]["arguments"]
        try:
            json.loads(arguments)
        except (TypeError, json.JSONDecodeError):
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Provider returned error",
                        "code": 400,
                        "metadata": {"raw": "tools.0.arguments: invalid JSON"},
                    }
                },
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"recovered"}}]}\n\ndata: [DONE]\n\n',
        )

    events: list[dict] = []

    async def on_retry(event: dict) -> None:
        events.append(event)

    messages = [
        {"role": "user", "content": "write the audit"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_bad",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": '{"path":"audit.md"',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_bad",
            "name": "write_file",
            "content": "Invalid JSON arguments for write_file",
        },
    ]
    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    chunks = await _collect_messages(client, messages, on_retry=on_retry)

    assert len(requests) == 2
    first = json.loads(requests[0].content)["messages"][1]["tool_calls"][0]["function"]
    second = json.loads(requests[1].content)["messages"][1]["tool_calls"][0]["function"]
    assert first["arguments"] == '{"path":"audit.md"'
    assert second["arguments"] == "{}"
    assert chunks == [{"choices": [{"delta": {"content": "recovered"}}]}]
    assert events[0]["attempt"] == 2
    assert events[0]["delay_ms"] == 0
    assert "HTTP 400" in events[0]["message"]
    assert "tools.0.arguments: invalid JSON" in events[0]["message"]


async def test_stream_does_not_retry_a_clean_400():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            400,
            json={
                "error": {
                    "message": "Provider returned error",
                    "code": 400,
                    "metadata": {"raw": "tools.0.arguments: invalid JSON"},
                }
            },
        )

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderError) as excinfo:
        await _collect(client)

    assert len(requests) == 1
    exc = excinfo.value
    assert exc.status == 400
    assert exc.code == "request"
    assert exc.upstream_raw == "tools.0.arguments: invalid JSON"
    assert "tools.0.arguments: invalid JSON" in exc.detail
    assert "tools.0.arguments: invalid JSON" in str(exc)


async def _collect(client: StreamClient, **kwargs):
    chunks = []
    async for chunk in client.stream([{"role": "user", "content": "hello"}], **kwargs):
        chunks.append(chunk)
    return chunks


async def test_stream_retries_a_429_and_honours_retry_after():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                429,
                headers={"retry-after": "0"},
                json={"error": {"message": "rate limited"}},
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n',
        )

    events: list[dict] = []

    async def on_retry(event: dict) -> None:
        events.append(event)

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    chunks = await _collect(client, on_retry=on_retry)

    assert len(requests) == 2
    assert chunks == [{"choices": [{"delta": {"content": "hi"}}]}]
    assert events == [
        {
            "type": "retry",
            "attempt": 2,
            "max_attempts": 3,
            "delay_ms": 0,
            "message": "Test Provider returned HTTP 429: rate limited",
        }
    ]


async def test_stream_does_not_retry_after_partial_output():
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
            raise httpx.ReadError("connection dropped")

        async def aclose(self) -> None:
            pass

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=BrokenStream(),
        )

    events: list[dict] = []

    async def on_retry(event: dict) -> None:
        events.append(event)

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    seen: list[dict] = []
    with pytest.raises(ProviderError, match="partial output"):
        async for chunk in client.stream([{"role": "user", "content": "hello"}], on_retry=on_retry):
            seen.append(chunk)

    assert len(requests) == 1
    assert seen == [{"choices": [{"delta": {"content": "partial"}}]}]
    assert events == []


async def test_stream_fails_fast_for_terminal_status():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderError, match="HTTP 401: bad key"):
        await _collect(client)

    assert len(requests) == 1


async def test_stream_retries_a_retryable_error_delivered_inside_sse():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b'data: {"error":{"message":"rate limited","code":429}}\n\n',
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n',
        )

    events: list[dict] = []

    async def on_retry(event: dict) -> None:
        events.append(event)

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    chunks = await _collect(client, on_retry=on_retry)

    assert len(requests) == 2
    assert chunks == [{"choices": [{"delta": {"content": "hi"}}]}]
    assert events[0]["attempt"] == 2
    assert "stream error: rate limited" in events[0]["message"]


async def test_stream_raises_errors_delivered_inside_sse():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(b'data: {"error":{"message":"quota exceeded","code":429}}\n\n'),
        )

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderError, match="stream error: quota exceeded"):
        await _collect(client)

    assert len(requests) == 1


async def test_stop_interrupts_a_long_retry_wait():
    requests: list[httpx.Request] = []
    cancel = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            429,
            headers={"retry-after": "30"},
            json={"error": {"message": "slow down"}},
        )

    async def on_retry(_event: dict) -> None:
        # Simulate the user pressing Stop while the status is visible.
        asyncio.get_running_loop().call_later(0.05, cancel.set)

    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    started = time.monotonic()
    chunks = await _collect(client, cancel=cancel, on_retry=on_retry)
    elapsed = time.monotonic() - started

    assert chunks == []
    assert len(requests) == 1
    assert elapsed < 1.5


async def test_stream_retries_400_once_with_opaque_reasoning_stripped():
    import json

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        assistant = body["messages"][1]
        details = assistant.get("reasoning_details") or []
        if any(d.get("type") == "reasoning.encrypted" for d in details):
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Provider returned error",
                        "code": 400,
                        "metadata": {"raw": "thought signature validation failed"},
                    }
                },
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"recovered"}}]}\n\ndata: [DONE]\n\n',
        )

    messages = [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": None,
            "reasoning": "portable scalar",
            "reasoning_details": [
                {"type": "reasoning.text", "text": "unsigned", "index": 0},
                {"type": "reasoning.encrypted", "data": "opaque-blob", "index": 1},
                {
                    "type": "reasoning.summary",
                    "summary": "signed",
                    "signature": "sig-1",
                    "index": 2,
                },
            ],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "name": "read_file", "content": "ok"},
    ]
    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    chunks = []
    async for chunk in client.stream(messages, [{"type": "function", "function": {"name": "read_file"}}]):
        chunks.append(chunk)

    assert len(requests) == 2
    second = json.loads(requests[1].content)["messages"][1]
    # Opaque details stripped; portable scalar + unsigned detail + pairing kept.
    assert second["reasoning"] == "portable scalar"
    assert [d["type"] for d in second["reasoning_details"]] == ["reasoning.text"]
    assert second["tool_calls"][0]["id"] == "call_1"
    assert chunks == [{"choices": [{"delta": {"content": "recovered"}}]}]


async def test_stream_does_not_strip_reasoning_for_unrelated_400():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            400,
            json={"error": {"message": "bad temperature", "code": 400}},
        )

    messages = [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": None,
            "reasoning_details": [
                {"type": "reasoning.encrypted", "data": "opaque-blob", "index": 0}
            ],
        },
    ]
    client = StreamClient(
        _provider(), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    raised = False
    try:
        async for _chunk in client.stream(messages, None):
            pass
    except Exception:
        raised = True

    assert raised
    assert len(requests) == 1


async def test_session_id_sent_only_for_openrouter():
    import json

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
        )

    def spec(provider_id: str) -> ProviderSpec:
        return ProviderSpec(
            id=provider_id,
            label=provider_id,
            base_url="https://example.test/v1",
            model_id="test/model",
            key_name="test_key",
            docs="https://example.test",
        )

    or_client = StreamClient(
        spec("openrouter"), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    await _collect(or_client, session_id="chat123")
    assert bodies[-1]["session_id"] == "chat123"

    await _collect(or_client)
    assert "session_id" not in bodies[-1]

    nim_client = StreamClient(
        spec("nim"), "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    await _collect(nim_client, session_id="chat123")
    assert "session_id" not in bodies[-1]


async def test_no_provider_404_retries_once_without_session_id():
    import json

    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "session_id" in body:
            return httpx.Response(
                404,
                json={
                    "error": {
                        "message": "All providers have been ignored. To change your "
                        "default ignored providers, visit: "
                        "https://openrouter.ai/settings/privacy",
                        "code": 404,
                    }
                },
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"choices":[{"delta":{"content":"recovered"}}]}\n\ndata: [DONE]\n\n',
       )

    spec = ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        base_url="https://example.test/v1",
        model_id="meta/muse-ember-1.1",
        key_name="openrouter_api_key",
        docs="https://example.test",
        routing={"zdr": True},
    )
    client = StreamClient(
        spec, "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    chunks = await _collect(client, session_id="chat123")

    assert len(bodies) == 2
    assert bodies[0]["session_id"] == "chat123"
    assert "session_id" not in bodies[1]
    # Privacy/routing constraints are never stripped by the retry.
    assert bodies[0]["provider"] == {"zdr": True}
    assert bodies[1]["provider"] == {"zdr": True}
    assert chunks == [{"choices": [{"delta": {"content": "recovered"}}]}]


async def test_no_provider_404_without_session_id_stays_terminal():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            404,
            json={
                "error": {
                    "message": "All providers have been ignored.",
                    "code": 404,
                }
            },
        )

    spec = ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        base_url="https://example.test/v1",
        model_id="meta/muse-ember-1.1",
        key_name="openrouter_api_key",
        docs="https://example.test",
    )
    client = StreamClient(
        spec, "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    with pytest.raises(ProviderError):
        await _collect(client, session_id="chat123")

    # One retry without session_id, then the same 404 surfaces as-is.
    assert len(requests) == 2


async def test_no_provider_error_explains_media_filtering():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "error": {
                    "message": "All providers have been ignored.",
                    "code": 404,
                }
            },
        )

    spec = ProviderSpec(
        id="openrouter",
        label="OpenRouter",
        base_url="https://example.test/v1",
        model_id="meta/muse-ember-1.1",
        key_name="openrouter_api_key",
        docs="https://example.test",
    )
    client = StreamClient(
        spec, "key", policy=_policy(), transport=httpx.MockTransport(handler)
    )
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "transcribe this"},
                {
                    "type": "input_audio",
                    "input_audio": {"data": "QUJD", "format": "mp3"},
                },
            ],
        }
    ]
    with pytest.raises(ProviderError) as excinfo:
        async for _chunk in client.stream(messages, None):
            pass

    text = str(excinfo.value)
    assert "All providers have been ignored" in text
    assert "contained audio input" in text
    assert "varies per endpoint" in text
    assert "guardrails" in text


def test_policy_loads_retry_after_with_its_own_cap():
    policy = RetryPolicy(retry_after_max=2.0)
    assert policy.retry_after_ms({"retry-after": "30"}) == 2_000
    assert policy.retry_after_ms({"retry-after-ms": "250"}) == 250
