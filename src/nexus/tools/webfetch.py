"""Fetch a public page and reduce it to readable text."""

from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx

from .base import Tool, ToolContext, ToolResult, register

MAX_BYTES = 3_000_000
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 Nexus/0.1"
)
PARAMETERS = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "description": "Absolute http(s) URL to fetch."},
        "max_chars": {
            "type": "integer",
            "description": "Maximum characters of extracted text (default 20000).",
            "minimum": 1000,
            "maximum": 60000,
        },
        "start_char": {
            "type": "integer",
            "description": (
                "Character offset into the extracted text to start reading from (default 0). "
                "When a fetch is truncated, call again with start_char set to the end offset "
                "reported in the previous result to read the next section."
            ),
            "minimum": 0,
        },
        "section": {
            "type": "string",
            "description": (
                "Jump to a section by heading text (case-insensitive substring of a Markdown "
                "heading, e.g. 'Installation'), or any phrase on the page. Takes precedence "
                "over start_char. Do not combine with query."
            ),
        },
        "query": {
            "type": "string",
            "description": (
                "Jump to the first case-insensitive match of this phrase in the page; the "
                "returned window starts a little before the match for context. Do not "
                "combine with section."
            ),
        },
    },
    "required": ["url"],
}


def _resolve_public(host: str, port: int) -> str:
    """Resolve a hostname once and return a single validated public address.

    Resolving here and then handing the *hostname* to the HTTP client would let
    a hostile DNS server answer with a public address for this check and a
    private one when the client resolves again (DNS rebinding). The caller
    therefore connects to the address returned here, pinning the connection.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError("Could not resolve that host.") from exc
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0]).split("%")[0]
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise ValueError("Could not resolve that host.") from exc
        if not ip.is_global:
            raise ValueError("Private, loopback, and link-local addresses are blocked.")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise ValueError("Could not resolve that host.")
    # Prefer IPv4: a host with no working IPv6 route would otherwise fail even
    # though it also has a perfectly good A record.
    addresses.sort(key=lambda address: ":" in address)
    return addresses[0]


async def _prepare_request(url: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """Validate a URL, resolve it once, and return a pinned request target.

    Returns ``(pinned_url, headers, extensions)``. The pinned URL contains the
    validated IP address; the Host header and TLS SNI/certificate hostname stay
    the original hostname, so virtual hosting and certificate verification are
    unchanged.
    """
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only absolute http(s) URLs are allowed.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed.")
    host = parsed.hostname
    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(".local"):
        raise ValueError("Local addresses are blocked.")

    try:
        host_ascii = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("Invalid hostname.") from None
    default_port = 443 if parsed.scheme == "https" else 80
    try:
        port = parsed.port or default_port
    except ValueError:
        raise ValueError("Invalid port in URL.") from None

    address = await asyncio.to_thread(_resolve_public, host_ascii, port)
    host_literal = f"[{address}]" if ":" in address else address
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    pinned = f"{parsed.scheme}://{host_literal}:{port}{path}"

    host_display = f"[{host_ascii}]" if ":" in host_ascii else host_ascii
    host_header = host_display if parsed.port is None else f"{host_display}:{parsed.port}"
    headers = {"Host": host_header}
    extensions: dict[str, str] = {}
    if parsed.scheme == "https":
        # httpcore uses this for both SNI and certificate verification.
        extensions["sni_hostname"] = host_ascii
    return pinned, headers, extensions


def _fallback_extract(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<br\s*/?>", "\n", raw)
    raw = re.sub(r"(?is)</(p|div|li|h[1-6]|tr|section|article)>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = html_lib.unescape(raw)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _outline(text: str, limit: int = 40) -> str:
    """List Markdown headings with their character offsets (for start_char)."""
    lines: list[str] = []
    for match in re.finditer(r"(?m)^(#{1,6})\s+(.+)$", text):
        lines.append(f"- [{match.start():,}] {match.group(1)} {match.group(2).strip()}")
        if len(lines) >= limit:
            lines.append("- … (more headings omitted)")
            break
    return "\n".join(lines) if lines else "- (no headings found)"


def _extract_html(raw: str, final_url: str) -> tuple[str, str]:
    title = ""
    text = ""
    try:
        import trafilatura

        metadata = trafilatura.extract_metadata(raw)
        if metadata and metadata.title:
            title = metadata.title.strip()
        text = (
            trafilatura.extract(
                raw,
                url=final_url,
                output_format="markdown",
                include_links=True,
                include_formatting=True,
                include_comments=False,
            )
            or ""
        )
    except Exception:
        pass
    if not title:
        match = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
        if match:
            title = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    if not text.strip():
        text = _fallback_extract(raw)
    return title, text.strip()


async def webfetch(ctx: ToolContext, args: dict) -> ToolResult:
    url = str(args.get("url", "")).strip()
    try:
        max_chars = max(1000, min(60_000, int(args.get("max_chars") or 20_000)))
    except (TypeError, ValueError):
        max_chars = 20_000
    if not url:
        return ToolResult(content="A URL is required.", ok=False)
    # Reject mutually exclusive selectors before spending a fetch on them.
    if str(args.get("section") or "").strip() and str(args.get("query") or "").strip():
        return ToolResult(
            content="Pass either section or query, not both.", ok=False, summary="Bad arguments"
        )

    current = url
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/plain,application/json,application/pdf;q=0.9,*/*;q=0.5",
        "Accept-Language": "en-US,en;q=0.8",
    }
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=False) as client:
            for _ in range(6):
                pinned, host_headers, extensions = await _prepare_request(current)
                async with client.stream(
                    "GET",
                    pinned,
                    headers={**headers, **host_headers},
                    extensions=extensions,
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise ValueError("Redirect without a Location header.")
                        current = urljoin(current, location)
                        continue

                    response.raise_for_status()
                    ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    buffer = bytearray()
                    truncated = False
                    async for chunk in response.aiter_bytes():
                        buffer.extend(chunk)
                        if len(buffer) >= MAX_BYTES:
                            truncated = True
                            break
                    break
            else:
                raise ValueError("Too many redirects.")
    except ValueError as exc:
        return ToolResult(content=f"Could not fetch {url}: {exc}", ok=False, summary="Blocked URL")
    except httpx.HTTPStatusError as exc:
        return ToolResult(
            content=f"Fetching {current} failed with HTTP {exc.response.status_code}.",
            ok=False,
            summary="HTTP error",
        )
    except httpx.HTTPError as exc:
        return ToolResult(content=f"Fetching {url} failed: {exc}", ok=False, summary="Fetch failed")

    if ctype == "application/pdf" or current.lower().endswith(".pdf"):
        try:
            import io

            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(bytes(buffer)))
            pages = [page.extract_text() or "" for page in reader.pages[:40]]
            text = "\n\n".join(pages).strip()
            title = "PDF document"
        except Exception as exc:
            return ToolResult(content=f"Could not read that PDF: {exc}", ok=False)
    else:
        if ctype and not (
            ctype.startswith("text/")
            or ctype in {"application/json", "application/xml", "application/xhtml+xml"}
        ):
            return ToolResult(
                content=f"That URL returned unsupported content type {ctype}. Only text, HTML, JSON, and PDF are supported.",
                ok=False,
            )
        raw = bytes(buffer).decode("utf-8", "replace")
        if ctype == "application/json":
            title = "JSON response"
            text = raw
        elif ctype in {"text/plain", "text/markdown", "text/csv"}:
            title = current.rsplit("/", 1)[-1] or "Text document"
            text = raw
        else:
            title, text = _extract_html(raw, current)

    if not text.strip():
        return ToolResult(
            content=f"No readable text found at {current}.", ok=False, summary="Empty page"
        )

    # --- Section selection -------------------------------------------------
    # The full extracted text is already in memory, so every mode below is a
    # pure slice of it: no extra network fetch, and offsets are stable for a
    # given page version. Precedence: section > query > start_char > 0.
    # `section` and `query` are mutually exclusive (rejected above the fetch
    # would waste a round-trip, so validate before returning the window).
    total = len(text)
    section_arg = str(args.get("section") or "").strip()
    query_arg = str(args.get("query") or "").strip()

    def _find_heading(needle: str) -> int | None:
        """Offset of the first Markdown heading containing `needle` (case-insensitive)."""
        lowered = needle.lower()
        for match in re.finditer(r"(?m)^#{1,6}\s+(.+)$", text):
            if lowered in match.group(1).lower():
                return match.start()
        return None

    def _find_phrase(needle: str) -> int | None:
        idx = text.lower().find(needle.lower())
        return idx if idx >= 0 else None

    start = 0
    matched: str | None = None
    if section_arg:
        hit = _find_heading(section_arg)
        if hit is None:
            hit = _find_phrase(section_arg)
        if hit is None:
            outline = _outline(text)
            return ToolResult(
                content=(
                    f"No section or phrase matching {section_arg!r} was found on this page "
                    f"({total:,} characters). Headings on the page:\n{outline}"
                ),
                ok=False,
                summary="Section not found",
                data={"url": current, "title": title, "total_chars": total},
            )
        start = hit
        matched = section_arg
    elif query_arg:
        hit = _find_phrase(query_arg)
        if hit is None:
            outline = _outline(text)
            return ToolResult(
                content=(
                    f"No match for {query_arg!r} on this page ({total:,} characters). "
                    f"Headings on the page:\n{outline}"
                ),
                ok=False,
                summary="Query not found",
                data={"url": current, "title": title, "total_chars": total},
            )
        # Back off a little so the match has context, snapped to a paragraph
        # boundary when one is nearby.
        start = max(0, hit - 500)
        boundary = text.rfind("\n\n", 0, hit)
        if boundary >= start:
            start = boundary + 2
        matched = query_arg
    else:
        try:
            start = max(0, int(args.get("start_char") or 0))
        except (TypeError, ValueError):
            start = 0

    if start >= total:
        return ToolResult(
            content=(
                f"start_char {start:,} is at or past the end of this page ({total:,} characters)."
            ),
            ok=False,
            summary="Past end of page",
            data={"url": current, "title": title, "total_chars": total},
        )

    clipped = text[start : start + max_chars]
    end = start + len(clipped)
    suffix = ""
    if end < total:
        suffix = (
            f"\n\n[Showing characters {start:,}–{end:,} of {total:,}. "
            f"Call web_fetch again with start_char={end} to continue"
            + (f", section={matched!r} to re-read this section" if matched else "")
            + ".]"
        )
    if truncated:
        suffix += "\n[Response body was larger than 3 MB and was cut off.]"
    if start > 0 and not matched:
        suffix += f"\n[Window starts at character {start:,} of {total:,}.]"
    body = f"# {title or 'Fetched page'}\nURL: {current}\n\n{clipped}{suffix}"
    return ToolResult(
        content=body,
        summary=f"{len(clipped):,} chars from {urlparse(current).hostname}",
        data={
            "url": current,
            "title": title,
            "content": clipped[:4000],
            "start_char": start,
            "end_char": end,
            "total_chars": total,
            "truncated": end < total,
        },
    )


register(
    Tool(
        name="web_fetch",
        description=(
            "Fetch a public web page and extract its readable text as Markdown. Use after "
            "web_search to read the best sources. Only public http(s) addresses are allowed. "
            "If a fetch is truncated, read further sections by calling again with "
            "start_char set to the reported end offset, or jump straight to a heading with "
            "section= (or a phrase with query=)."
        ),
        parameters=PARAMETERS,
        handler=webfetch,
    )
)
