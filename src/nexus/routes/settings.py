"""Settings, provider keys, health, and auth endpoints."""

from __future__ import annotations

import hmac
import json
import re
import time
from collections import defaultdict, deque

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..config import CONFIG
from ..db import Database
from ..integrations.zurchin import ZurchinClient, ZurchinError
from ..providers import (
    PROVIDERS,
    ProviderAccount,
    _account_from_row,
    default_account,
    disable_unavailable_models,
    get_account,
    list_accounts,
    openrouter_routing,
    preferred_provider,
    provider_ids,
    resolve_provider,
)
from ..tools.sandbox import sandbox_status

router = APIRouter(prefix="/api", tags=["settings"])


def db_of(request: Request) -> Database:
    return request.app.state.db


class SettingsBody(BaseModel):
    provider: str | None = None
    user_name: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=1.5)
    nim_api_key: str | None = None
    openrouter_api_key: str | None = None
    # Fine-grained personal access tokens for public OpenSource repositories.
    # Stored encrypted in the settings table and injected into the sandbox as
    # GITHUB_TOKEN / GITLAB_TOKEN. Never echoed back in full.
    github_pat: str | None = None
    gitlab_pat: str | None = None
    custom_instructions: str | None = None
    custom_model_id: str | None = None
    # OpenRouter provider routing. Comma-separated provider slugs; empty clears.
    # ``only`` and ``ignore`` are mutually exclusive.
    openrouter_provider_order: str | None = None
    openrouter_provider_only: str | None = None
    openrouter_provider_ignore: str | None = None
    openrouter_allow_fallbacks: bool | None = None
    clear_nim: bool = False
    clear_openrouter: bool = False
    clear_github: bool = False
    clear_gitlab: bool = False
    # Email (Zurchin). email_api_key is write-only: never echoed back.
    email_api_key: str | None = None
    email_inbox_id: str | None = None
    email_reply_mode: str | None = None
    email_signature: str | None = None
    clear_email: bool = False


class TestBody(BaseModel):
    provider: str | None = None
    account_id: str | None = None


class ProviderAccountCreate(BaseModel):
    label: str | None = None
    api_key: str
    base_url: str | None = None
    zdr: bool | None = None
    is_default: bool | None = None
    enabled: bool = True


class ProviderAccountPatch(BaseModel):
    label: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    zdr: bool | None = None
    is_default: bool | None = None
    enabled: bool | None = None


class CatalogAccountBody(BaseModel):
    account_id: str


class CustomModelBody(BaseModel):
    name: str
    model_id: str


class CatalogToggleBody(BaseModel):
    enabled: bool


class CatalogDefaultBody(BaseModel):
    pass


class CatalogAddBody(BaseModel):
    provider: str
    model_id: str
    name: str | None = None
    account_id: str | None = None


class LoginBody(BaseModel):
    password: str


def _hint(key: str) -> str:
    if not key:
        return ""
    return "…" + key[-4:] if len(key) > 8 else "saved"


def _account_public(account: ProviderAccount, model_count: int = 0) -> dict:
    return {
        "id": account.id,
        "provider": account.provider,
        "label": account.label,
        "set": bool(account.key),
        "key_hint": _hint(account.key),
        "base_url": account.base_url,
        "zdr": account.zdr,
        "enabled": account.enabled,
        "is_default": account.is_default,
        "source": account.source,
        "model_count": model_count,
    }


def _validated_base_url(value: str | None) -> str:
    if value is None:
        return ""
    clean = value.strip().rstrip("/")
    if not clean:
        return ""
    if not (clean.startswith("http://") or clean.startswith("https://")):
        raise HTTPException(400, "Base URL must start with http:// or https://")
    return clean


async def _apply_legacy_key(db: Database, provider: str, key: str) -> None:
    """Keep the old settings API working by writing through to an account."""
    accounts = await db.list_provider_accounts(provider)
    if accounts:
        target = next((row for row in accounts if row["is_default"]), accounts[0])
        await db.update_provider_account(target["id"], api_key=key)
    else:
        await db.create_provider_account(
            provider,
            f"{PROVIDERS[provider].short_label} key",
            key,
            is_default=True,
        )
    await db.delete_setting(PROVIDERS[provider].legacy_setting)


async def _auto_account_label(db: Database, provider: str) -> str:
    accounts = await db.list_provider_accounts(provider)
    used = {str(row["label"]) for row in accounts}
    base = PROVIDERS[provider].short_label
    if base not in used:
        return base
    index = 2
    while f"{base} {index}" in used:
        index += 1
    return f"{base} {index}"


_OPENROUTER_PROVIDER_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def _normalize_provider_slugs(value: str) -> str:
    """Validate and normalise a comma-separated OpenRouter provider list."""
    slugs: list[str] = []
    seen: set[str] = set()
    for token in value.split(","):
        slug = token.strip().lower()
        if not slug:
            continue
        if not _OPENROUTER_PROVIDER_SLUG.fullmatch(slug):
            raise HTTPException(400, f"Invalid OpenRouter provider slug: {token.strip()}")
        if slug not in seen:
            seen.add(slug)
            slugs.append(slug)
    return ", ".join(slugs)


_SYNC_PROVIDER_LABELS = {provider: PROVIDERS[provider].label for provider in provider_ids()}

# Common acronyms in NIM model ids that should stay uppercase in the display name.
_MODEL_NAME_ACRONYMS = {
    "ai": "AI",
    "asr": "ASR",
    "dpo": "DPO",
    "gguf": "GGUF",
    "it": "IT",
    "llm": "LLM",
    "moe": "MoE",
    "ocr": "OCR",
    "pii": "PII",
    "qa": "QA",
    "rag": "RAG",
    "sft": "SFT",
    "tts": "TTS",
    "vl": "VL",
    "vlm": "VLM",
}


def _provider_base_url(provider: str) -> str:
    definition = PROVIDERS[provider]
    if provider == "nim":
        return definition.base_url(CONFIG.nim_base_url)
    return definition.base_url(CONFIG.openrouter_base_url)


def _pretty_model_name(model_id: str) -> str:
    """Turn a raw model id like ``nvidia/nemotron-3.5-super-vl-120b-a12b`` into
    a readable name. The raw id is still what gets sent to the provider."""
    tail = model_id.rsplit("/", 1)[-1]
    words: list[str] = []
    for token in re.split(r"[-_]+", tail):
        if not token:
            continue
        lowered = token.lower()
        if lowered in _MODEL_NAME_ACRONYMS:
            words.append(_MODEL_NAME_ACRONYMS[lowered])
            continue
        version = re.fullmatch(r"(\d+(?:\.\d+)*)([a-z]*)", lowered)
        if version:
            words.append(version.group(1) + version.group(2).upper())
            continue
        # GPU-ish tokens such as "a12b" or "h100" read better fully uppercased.
        chip = re.fullmatch(r"([a-z])(\d+)([a-z]*)", lowered)
        if chip:
            words.append(chip.group(1).upper() + chip.group(2) + chip.group(3).upper())
            continue
        words.append(token[:1].upper() + token[1:])
    return " ".join(words) or model_id


# Small in-process throttle. Single-user app, so this is about slowing down a
# scripted brute-force attempt rather than distributed rate limiting.
LOGIN_WINDOW = 300
LOGIN_MAX_FAILURES = 10
_failures: dict[str, deque[float]] = defaultdict(deque)


def _login_blocked(ip: str) -> bool:
    now = time.monotonic()
    bucket = _failures[ip]
    while bucket and now - bucket[0] > LOGIN_WINDOW:
        bucket.popleft()
    return len(bucket) >= LOGIN_MAX_FAILURES


async def _snapshot(request: Request) -> dict:
    db = db_of(request)
    # Keep the catalog honest before it is shown: a model whose provider or
    # bound account lost its key is disabled, not left enabled-but-locked.
    await disable_unavailable_models(db)
    github_pat = await db.get_setting("github_pat", "")
    gitlab_pat = await db.get_setting("gitlab_pat", "")
    provider = await preferred_provider(db)
    user_name = await db.get_setting("user_name", CONFIG.user_name)
    temperature = float(await db.get_setting("temperature", str(CONFIG.temperature)))
    custom_instructions = await db.get_setting("custom_instructions", "")
    custom_model_id = await db.get_setting("custom_model_id", "")
    custom_models = await db.list_custom_models()
    routing = await openrouter_routing(db)
    catalog = await db.list_model_catalog()
    default_entry = await db.get_default_model_catalog_entry()

    model_counts: dict[str, int] = defaultdict(int)
    for row in catalog:
        if row.get("account_id"):
            model_counts[str(row["account_id"])] += 1
    account_by_id = {str(row["id"]): row for row in await db.list_provider_accounts()}

    providers = []
    accounts_public: list[dict] = []
    provider_defaults: dict[str, ProviderAccount | None] = {}
    for pid in provider_ids():
        definition = PROVIDERS[pid]
        accounts = await list_accounts(db, pid)
        public = [_account_public(account, model_counts.get(account.id, 0)) for account in accounts]
        accounts_public.extend(public)
        enabled = [account for account in accounts if account.enabled and account.key]
        default = next(
            (account for account in enabled if account.is_default), enabled[0] if enabled else None
        )
        provider_defaults[pid] = default
        providers.append(
            {
                "id": pid,
                "label": definition.label,
                "short_label": definition.short_label,
                "available": bool(enabled),
                "key_hint": _hint(default.key) if default else "",
                "docs": definition.docs,
                "accounts": public,
            }
        )

    def model_public(row: dict) -> dict:
        account = account_by_id.get(str(row.get("account_id") or ""))
        return {
            "id": row["id"],
            "provider": row["provider"],
            "model_id": row["model_id"],
            "name": row["name"],
            "enabled": bool(row["enabled"]),
            "is_default": bool(row["is_default"]),
            "source": row["source"],
            "account_id": row.get("account_id") or "",
            "account_label": (account or {}).get("label", ""),
            "account_missing": bool(row.get("account_id")) and account is None,
            "context_length": int(row.get("context_length") or 0),
        }

    def default_key_public(provider_id: str) -> dict:
        account = provider_defaults.get(provider_id)
        return {
            "set": bool(account and account.key),
            "hint": _hint(account.key) if account else "",
        }

    return {
        "provider": provider,
        "providers": providers,
        "provider_accounts": accounts_public,
        "models": [model_public(row) for row in catalog],
        "default_model": (
            {
                "id": default_entry["id"],
                "provider": default_entry["provider"],
                "model_id": default_entry["model_id"],
                "name": default_entry["name"],
                "account_id": default_entry.get("account_id") or "",
            }
            if default_entry
            else None
        ),
        "keys": {provider_id: default_key_public(provider_id) for provider_id in provider_ids()}
        | {
            "github": {"set": bool(github_pat), "hint": _hint(github_pat)},
            "gitlab": {"set": bool(gitlab_pat), "hint": _hint(gitlab_pat)},
        },
        "email": {
            "configured": bool(
                await db.get_setting("email_api_key", "")
                and await db.get_setting("email_inbox_id", "")
            ),
            "provider": await db.get_setting("email_provider", "zurchin"),
            "inbox_id": await db.get_setting("email_inbox_id", ""),
            "address": await db.get_setting("email_address", ""),
            "reply_mode": await db.get_setting("email_reply_mode", "approve"),
            "key_hint": _hint(await db.get_setting("email_api_key", "")),
            "signature": await db.get_setting("email_signature", ""),
        },
        "user_name": user_name,
        "assistant_name": CONFIG.assistant_name,
        "temperature": temperature,
        "custom_instructions": custom_instructions,
        "custom_model_id": custom_model_id,
        "custom_models": custom_models,
        "openrouter_routing": {
            "order": routing.get("order", []),
            "only": routing.get("only", []),
            "ignore": routing.get("ignore", []),
            "allow_fallbacks": routing.get("allow_fallbacks", True),
        },
        "max_tool_steps": CONFIG.max_tool_steps,
        "sandbox": await sandbox_status(),
        "paths": {
            "uploads": str(CONFIG.uploads_dir),
            "outputs": str(CONFIG.outputs_dir),
            "data": str(CONFIG.data_dir),
        },
        "searxng_url": CONFIG.searxng_url,
        "auth_required": bool(CONFIG.password),
    }


@router.get("/settings")
async def get_settings(request: Request) -> dict:
    return await _snapshot(request)


@router.put("/settings")
async def put_settings(request: Request, body: SettingsBody) -> dict:
    db = db_of(request)
    if body.provider is not None:
        if body.provider not in {"auto", *provider_ids()}:
            allowed = ", ".join(("auto", *provider_ids()))
            raise HTTPException(400, f"provider must be {allowed}")
        await db.set_setting("provider", body.provider)
    if body.user_name is not None:
        name = body.user_name.strip()[:60] or CONFIG.user_name
        await db.set_setting("user_name", name)
    if body.temperature is not None:
        await db.set_setting("temperature", str(max(0.0, min(1.5, body.temperature))))
    if body.custom_instructions is not None:
        await db.set_setting("custom_instructions", body.custom_instructions.strip())
    if body.custom_model_id is not None:
        await db.set_setting("custom_model_id", body.custom_model_id.strip())
    if (
        body.openrouter_provider_order is not None
        or body.openrouter_provider_only is not None
        or body.openrouter_provider_ignore is not None
    ):
        only = (
            _normalize_provider_slugs(body.openrouter_provider_only)
            if body.openrouter_provider_only is not None
            else await db.get_setting("openrouter_provider_only", "")
        )
        ignore = (
            _normalize_provider_slugs(body.openrouter_provider_ignore)
            if body.openrouter_provider_ignore is not None
            else await db.get_setting("openrouter_provider_ignore", "")
        )
        if only and ignore:
            raise HTTPException(
                400, "OpenRouter provider allowlist and blocklist cannot both be set."
            )
        if body.openrouter_provider_order is not None:
            order = _normalize_provider_slugs(body.openrouter_provider_order)
            if order:
                await db.set_setting("openrouter_provider_order", order)
            else:
                await db.delete_setting("openrouter_provider_order")
        if body.openrouter_provider_only is not None:
            if only:
                await db.set_setting("openrouter_provider_only", only)
            else:
                await db.delete_setting("openrouter_provider_only")
        if body.openrouter_provider_ignore is not None:
            if ignore:
                await db.set_setting("openrouter_provider_ignore", ignore)
            else:
                await db.delete_setting("openrouter_provider_ignore")
    if body.openrouter_allow_fallbacks is not None:
        await db.set_setting(
            "openrouter_allow_fallbacks", "true" if body.openrouter_allow_fallbacks else "false"
        )
    if body.clear_nim:
        for account in await db.list_provider_accounts("nim"):
            await db.delete_provider_account(account["id"])
        await db.delete_setting("nim_api_key")
    if body.clear_openrouter:
        for account in await db.list_provider_accounts("openrouter"):
            await db.delete_provider_account(account["id"])
        await db.delete_setting("openrouter_api_key")
    if body.nim_api_key and body.nim_api_key.strip():
        await _apply_legacy_key(db, "nim", body.nim_api_key.strip())
    if body.openrouter_api_key and body.openrouter_api_key.strip():
        await _apply_legacy_key(db, "openrouter", body.openrouter_api_key.strip())
    if body.clear_github:
        await db.delete_setting("github_pat")
    if body.clear_gitlab:
        await db.delete_setting("gitlab_pat")
    if body.github_pat and body.github_pat.strip():
        await db.set_setting("github_pat", body.github_pat.strip())
    if body.gitlab_pat and body.gitlab_pat.strip():
        await db.set_setting("gitlab_pat", body.gitlab_pat.strip())
    if body.clear_email:
        await db.delete_setting("email_provider")
        await db.delete_setting("email_api_key")
        await db.delete_setting("email_inbox_id")
        await db.delete_setting("email_address")
        await db.delete_setting("email_reply_mode")
        await db.delete_setting("email_signature")
    if body.email_api_key and body.email_api_key.strip():
        await db.set_setting("email_api_key", body.email_api_key.strip())
    if body.email_inbox_id and body.email_inbox_id.strip():
        await db.set_setting("email_inbox_id", body.email_inbox_id.strip())
    if body.email_reply_mode is not None:
        mode = body.email_reply_mode.strip().lower()
        if mode not in {"approve", "send"}:
            raise HTTPException(400, "email_reply_mode must be approve or send")
        await db.set_setting("email_reply_mode", mode)
    if body.email_signature is not None:
        await db.set_setting("email_signature", body.email_signature.strip())
    return await _snapshot(request)


@router.get("/providers/accounts")
async def list_provider_accounts_endpoint(request: Request, provider: str | None = None) -> dict:
    db = db_of(request)
    requested = (provider or "").strip().lower()
    if requested and requested not in PROVIDERS:
        raise HTTPException(400, "Unknown provider.")
    accounts = await list_accounts(db, requested or None)
    model_counts: dict[str, int] = defaultdict(int)
    for row in await db.list_model_catalog():
        if row.get("account_id"):
            model_counts[str(row["account_id"])] += 1
    return {
        "accounts": [
            _account_public(account, model_counts.get(account.id, 0)) for account in accounts
        ]
    }


@router.post("/providers/{provider}/accounts")
async def create_provider_account_endpoint(
    request: Request, provider: str, body: ProviderAccountCreate
) -> dict:
    db = db_of(request)
    pid = provider.strip().lower()
    if pid not in PROVIDERS:
        raise HTTPException(400, "Unknown provider.")
    key = body.api_key.strip()
    if not key:
        raise HTTPException(400, "An API key is required.")
    label = (body.label or "").strip()[:60] or await _auto_account_label(db, pid)
    options: dict = {}
    if body.zdr is not None:
        options["zdr"] = bool(body.zdr)
    try:
        account = await db.create_provider_account(
            pid,
            label,
            key,
            base_url=_validated_base_url(body.base_url),
            options=options,
            is_default=body.is_default,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await disable_unavailable_models(db)
    return {"account": _account_public(_account_from_row(account))}


@router.patch("/providers/accounts/{account_id}")
async def update_provider_account_endpoint(
    request: Request, account_id: str, body: ProviderAccountPatch
) -> dict:
    db = db_of(request)
    existing = await db.get_provider_account(account_id)
    if existing is None:
        raise HTTPException(404, "Provider account not found.")
    options = dict(existing.get("options") or {})
    if body.zdr is not None:
        if body.zdr:
            options["zdr"] = True
        else:
            options.pop("zdr", None)
    try:
        account = await db.update_provider_account(
            account_id,
            label=(body.label.strip()[:60] if body.label is not None else None),
            api_key=body.api_key,
            base_url=(_validated_base_url(body.base_url) if body.base_url is not None else None),
            options=options if body.zdr is not None else None,
            enabled=body.enabled,
            is_default=body.is_default,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if account is None:
        raise HTTPException(404, "Provider account not found.")
    await disable_unavailable_models(db)
    return {"account": _account_public(_account_from_row(account))}


@router.delete("/providers/accounts/{account_id}")
async def delete_provider_account_endpoint(request: Request, account_id: str) -> dict:
    db = db_of(request)
    if not await db.delete_provider_account(account_id):
        raise HTTPException(404, "Provider account not found.")
    await disable_unavailable_models(db)
    return {"ok": True}


@router.post("/providers/accounts/{account_id}/default")
async def set_provider_account_default_endpoint(request: Request, account_id: str) -> dict:
    db = db_of(request)
    existing = await db.get_provider_account(account_id)
    if existing is None:
        raise HTTPException(404, "Provider account not found.")
    if not existing.get("enabled"):
        raise HTTPException(400, "Enable this account before making it the default.")
    if not await db.set_default_provider_account(account_id):
        raise HTTPException(404, "Provider account not found.")
    account = await db.get_provider_account(account_id)
    return {"account": _account_public(_account_from_row(account))}


@router.post("/settings/test")
async def test_provider(request: Request, body: TestBody) -> dict:
    db = db_of(request)
    account_id = (body.account_id or "").strip()
    account = await get_account(db, account_id) if account_id else None
    if account_id and account is None:
        return JSONResponse({"ok": False, "error": "Provider account not found."}, status_code=404)
    requested = (
        (body.provider or (account.provider if account else None) or await preferred_provider(db))
        .strip()
        .lower()
    )
    if requested not in {"auto", *provider_ids()}:
        requested = "auto"
    if requested == "auto":
        default_entry = await db.get_default_model_catalog_entry()
        requested = (default_entry or {}).get("provider") or "nim"

    model_id = None
    for row in await db.list_model_catalog(enabled_only=True):
        if row["provider"] == requested:
            model_id = row["model_id"]
            break
    if not model_id:
        # Even with no enabled catalog model, a key-level connection test is
        # still useful: fall back to any catalog model for this provider.
        for row in await db.list_model_catalog():
            if row["provider"] == requested:
                model_id = row["model_id"]
                break
    if not model_id:
        return JSONResponse(
            {"ok": False, "error": f"No models are known for {requested}. Sync or add one first."},
            status_code=400,
        )
    try:
        resolved = await resolve_provider(
            db, requested, model_id, account_id=account.id if account else None
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                f"{resolved.provider.base_url}/models",
                headers={"Authorization": f"Bearer {resolved.key}"},
            )
            response.raise_for_status()
            payload = response.json()
        ids = {item.get("id") for item in payload.get("data", [])}
        found = resolved.model_id in ids
        return {
            "ok": True,
            "provider": resolved.provider.id,
            "account": resolved.account_label,
            "account_id": resolved.account_id,
            "label": resolved.provider.label,
            "model": resolved.name,
            "model_visible": found,
            "detail": (
                f"Connected to {resolved.provider.label}. {resolved.model_id} is listed."
                if found
                else f"Connected to {resolved.provider.label}, but {resolved.model_id} was not in /models. It may still work."
            ),
        }
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": f"Connection failed: {exc}", "provider": resolved.provider.id},
            status_code=400,
        )


@router.get("/settings/openrouter/providers")
async def list_openrouter_providers(request: Request, account_id: str | None = None) -> dict:
    """List the upstream providers OpenRouter can route to.

    Used to populate the allow/block/order pickers in Settings. The endpoint is
    public, but we send the configured key when present so it works through any
    OpenRouter-compatible proxy. ``account_id`` lets a non-default key use its
    own connection.
    """
    db = db_of(request)
    account = (
        await get_account(db, account_id) if account_id else await default_account(db, "openrouter")
    )
    key = account.key.strip() if account else ""
    base_url = (
        PROVIDERS["openrouter"].base_url(account.base_url)
        if account
        else _provider_base_url("openrouter")
    )
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(
                f"{base_url}/providers",
                headers=headers,
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": f"Could not load OpenRouter providers: {exc}"},
            status_code=400,
        )
    items = payload.get("data", []) if isinstance(payload, dict) else payload
    providers = []
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = item.get("slug") or item.get("id")
        if not slug:
            continue
        providers.append(
            {
                "slug": slug,
                "name": item.get("name") or slug,
                "headquarters": item.get("headquarters"),
            }
        )
    providers.sort(key=lambda p: str(p["name"]).lower())
    return {"ok": True, "providers": providers}


@router.get("/settings/email/inboxes")
async def list_email_inboxes(request: Request) -> dict:
    """List inboxes reachable by the configured Zurchin API key."""
    db = db_of(request)
    api_key = await db.get_setting("email_api_key", "")
    if not api_key:
        return JSONResponse(
            {"ok": False, "error": "No Zurchin API key configured."}, status_code=400
        )
    client = ZurchinClient(api_key, "")
    try:
        inboxes = await client.list_inboxes()
    except ZurchinError as exc:
        return JSONResponse(
            {"ok": False, "error": f"Could not list inboxes: {exc}"}, status_code=400
        )
    finally:
        await client.close()
    return {
        "ok": True,
        "inboxes": [
            {
                "id": i.id,
                "address": i.address,
                "kind": i.kind,
                "access": i.access,
                "domain": i.domain,
                "display_name": i.display_name,
                "hold_suspicious": i.hold_suspicious,
                "status": i.status,
            }
            for i in inboxes
        ],
    }


@router.post("/settings/email/test")
async def test_email(request: Request) -> dict:
    """Test the configured Zurchin inbox by fetching it."""
    db = db_of(request)
    api_key = await db.get_setting("email_api_key", "")
    inbox_id = await db.get_setting("email_inbox_id", "")
    if not api_key or not inbox_id:
        return JSONResponse(
            {"ok": False, "error": "Email API key and inbox id are required."},
            status_code=400,
        )
    client = ZurchinClient(api_key, inbox_id)
    try:
        inbox = await client.get_inbox()
    except ZurchinError as exc:
        return JSONResponse(
            {"ok": False, "error": f"Could not reach inbox: {exc}"}, status_code=400
        )
    finally:
        await client.close()

    await db.set_setting("email_provider", "zurchin")
    await db.set_setting("email_address", inbox.address)

    return {
        "ok": True,
        "provider": "zurchin",
        "inbox_id": inbox.id,
        "address": inbox.address,
        "kind": inbox.kind,
        "access": inbox.access,
        "hold_suspicious": inbox.hold_suspicious,
        "detail": (
            f"Reached inbox {inbox.address} ({inbox.kind}, {inbox.access} access). "
            f"{'Suspicious mail is held.' if inbox.hold_suspicious else ''}"
        ),
    }


@router.get("/models/custom")
async def list_custom_models_endpoint(request: Request) -> list[dict]:
    db = db_of(request)
    return await db.list_custom_models()


@router.post("/models/custom")
async def add_custom_model_endpoint(request: Request, body: CustomModelBody) -> dict | None:
    db = db_of(request)
    result = await db.add_custom_model(body.name, body.model_id)
    if result is None:
        raise HTTPException(409, "A model with that ID already exists.")
    return result


@router.delete("/models/custom/{model_id:path}")
async def delete_custom_model_endpoint(request: Request, model_id: str) -> dict:
    db = db_of(request)
    existing = await db.get_custom_model(model_id)
    if existing is None:
        raise HTTPException(404, "Custom model not found.")
    await db.delete_custom_model(model_id)
    return {"ok": True}


# ---------------------------------------------------------------- model catalog
@router.get("/models/catalog")
async def list_model_catalog_endpoint(request: Request) -> list[dict]:
    db = db_of(request)
    return await db.list_model_catalog()


class SyncBody(BaseModel):
    provider: str | None = None
    account_id: str | None = None


@router.post("/models/catalog/sync")
async def sync_model_catalog_endpoint(request: Request, body: SyncBody | None = None) -> dict:
    """Fetch each provider account's model list and upsert it into the catalog.

    NVIDIA NIM exposes the public ``/models`` list. OpenRouter additionally
    exposes ``/models/user``, which lists only models the *current key* can use;
    that is what makes per-account discovery work (a model available only on a
    non-ZDR key is bound to that key automatically). Discovered models are added
    disabled; existing entries keep their enabled/default/account state.
    """
    db = db_of(request)
    requested = (body.provider or "").strip().lower() if body else ""
    requested_account = (body.account_id or "").strip() if body else ""
    if requested and requested not in _SYNC_PROVIDER_LABELS:
        raise HTTPException(400, "Provider must be nim or openrouter.")
    providers = [requested] if requested else list(provider_ids())

    results: dict[str, dict] = {}
    total = 0
    total_removed = 0
    for provider in providers:
        accounts = await list_accounts(db, provider)
        if requested_account:
            accounts = [account for account in accounts if account.id == requested_account]
            if not accounts:
                results[provider] = {
                    "ok": False,
                    "synced": 0,
                    "removed": 0,
                    "error": "That provider account was not found.",
                }
                continue
        if not accounts:
            results[provider] = {
                "ok": False,
                "synced": 0,
                "removed": 0,
                "error": f"No {_SYNC_PROVIDER_LABELS[provider]} API key configured.",
            }
            continue
        try:
            result = await _sync_provider_models(
                db,
                provider,
                accounts,
                remove_stale=not requested_account,
            )
        except Exception as exc:
            results[provider] = {
                "ok": False,
                "synced": 0,
                "removed": 0,
                "error": str(exc),
                "accounts": {},
            }
            continue
        results[provider] = result
        total += result["synced"]
        total_removed += result["removed"]

    if total == 0 and all(not result["ok"] for result in results.values()):
        errors = "; ".join(
            f"{_SYNC_PROVIDER_LABELS[provider]}: {result['error']}"
            for provider, result in results.items()
            if not result["ok"]
        )
        raise HTTPException(400, f"Model sync failed. {errors}")

    return {
        "ok": True,
        "synced": total,
        "removed": total_removed,
        "providers": results,
    }


async def _fetch_account_models(provider: str, account: ProviderAccount) -> list[dict]:
    definition = PROVIDERS[provider]
    base_url = definition.base_url(account.base_url or _provider_base_url(provider))
    paths = ["/models"]
    if definition.user_models:
        # Prefer the key-scoped list; fall back only when the endpoint is not
        # available (older proxies), never on auth/quota errors.
        paths = ["/models/user?output_modalities=all", "/models"]
    headers = {
        "Authorization": f"Bearer {account.key.strip()}",
        "Accept": "application/json",
    }
    headers.update(account.headers)
    async with httpx.AsyncClient(timeout=30.0) as client:
        last_error: Exception | None = None
        for index, path in enumerate(paths):
            try:
                response = await client.get(f"{base_url}{path}", headers=headers)
            except httpx.HTTPError as exc:
                last_error = exc
                continue
            if response.status_code == 404 and index + 1 < len(paths):
                last_error = httpx.HTTPStatusError(
                    "not found", request=response.request, response=response
                )
                continue
            response.raise_for_status()
            payload = response.json()
            items = payload.get("data", []) if isinstance(payload, dict) else payload
            return [item for item in items if isinstance(item, dict)]
    if last_error is not None:
        raise last_error
    return []


async def _sync_provider_models(
    db: Database,
    provider: str,
    accounts: list[ProviderAccount],
    *,
    remove_stale: bool,
) -> dict:
    current_model_ids: set[str] = set()
    account_results: dict[str, dict] = {}
    synced = 0
    all_ok = True

    for account in accounts:
        try:
            items = await _fetch_account_models(provider, account)
        except Exception as exc:
            all_ok = False
            account_results[account.id] = {
                "label": account.label,
                "ok": False,
                "synced": 0,
                "error": str(exc),
            }
            continue
        count = 0
        for item in items:
            model_id = item.get("id")
            if not model_id:
                continue
            model_id = str(model_id)
            current_model_ids.add(model_id)
            existing = await db.get_model_catalog_entry_by_model(provider, model_id)
            if provider == "openrouter":
                # OpenRouter publishes a proper display name; prefer it.
                name = (
                    item.get("name") or (existing or {}).get("name") or _pretty_model_name(model_id)
                )
            else:
                # NIM only returns ids. Keep curated names (e.g. the seeded
                # Nemotron entry) and derive a readable name for new models.
                name = (existing or {}).get("name") or _pretty_model_name(model_id)
            context_length = item.get("context_length")
            if not isinstance(context_length, int):
                top = item.get("top_provider")
                context_length = top.get("context_length") if isinstance(top, dict) else 0
            await db.upsert_model_catalog_entry(
                provider,
                model_id,
                str(name),
                source="discovered",
                account_id=account.id,
                metadata_json=json.dumps(item, ensure_ascii=False),
                context_length=context_length if isinstance(context_length, int) else 0,
                set_account_if_empty=True,
                metadata_if_empty=True,
            )
            count += 1
        synced += count
        account_results[account.id] = {
            "label": account.label,
            "ok": True,
            "synced": count,
            "error": "",
        }

    # Remove discovered models that are no longer reported by *any* account.
    # Seeded defaults and manually added custom models are never removed by
    # sync, and a partial/failed account sync never causes removals.
    removed = 0
    if remove_stale and all_ok:
        stale = await db.get_stale_discovered_catalog_entries(provider, current_model_ids)
        for entry in stale:
            if entry.get("is_default"):
                remaining = await db.list_model_catalog(enabled_only=True)
                remaining = [row for row in remaining if row["provider"] == provider]
                if remaining:
                    await db.set_model_catalog_default(remaining[0]["id"])
                else:
                    await db.conn.execute(
                        "UPDATE model_catalog SET is_default = 0 WHERE id = ?",
                        (entry["id"],),
                    )
            await db.delete_model_catalog_entry(entry["id"])
            removed += 1

    return {
        "ok": any(row["ok"] for row in account_results.values()),
        "synced": synced,
        "removed": removed,
        "accounts": account_results,
        "error": "" if all_ok else "One or more provider accounts failed to sync.",
    }


@router.post("/models/catalog")
async def add_model_catalog_endpoint(request: Request, body: CatalogAddBody) -> dict:
    """Manually add a model to the catalog.

    Useful for models that are not returned by a provider's ``/models``
    endpoint. The model is added disabled by default so it does not appear in
    the composer until the user enables it.
    """
    db = db_of(request)
    provider = body.provider.strip().lower()
    if provider not in PROVIDERS:
        raise HTTPException(400, "Unknown provider.")
    account_id = (body.account_id or "").strip()
    if account_id:
        account = await db.get_provider_account(account_id)
        if account is None or account["provider"] != provider:
            raise HTTPException(400, "Account does not belong to that provider.")
    name = body.name.strip() if body.name else body.model_id.split("/")[-1]
    entry = await db.upsert_model_catalog_entry(
        provider,
        body.model_id.strip(),
        name,
        source="custom",
        account_id=account_id or None,
    )
    return entry


@router.patch("/models/catalog/{catalog_id}/account")
async def set_model_catalog_account_endpoint(
    request: Request, catalog_id: str, body: CatalogAccountBody
) -> dict:
    db = db_of(request)
    entry = await db.get_model_catalog_entry(catalog_id)
    if entry is None:
        raise HTTPException(404, "Catalog entry not found.")
    account_id = (body.account_id or "").strip()
    if account_id:
        account = await db.get_provider_account(account_id)
        if account is None or account["provider"] != entry["provider"]:
            raise HTTPException(400, "Account does not belong to the model's provider.")
    await db.set_model_catalog_account(catalog_id, account_id)
    return await db.get_model_catalog_entry(catalog_id)  # type: ignore[return-value]


@router.patch("/models/catalog/{catalog_id}/toggle")
async def toggle_model_catalog_endpoint(
    request: Request, catalog_id: str, body: CatalogToggleBody
) -> dict:
    db = db_of(request)
    entry = await db.get_model_catalog_entry(catalog_id)
    if entry is None:
        raise HTTPException(404, "Catalog entry not found.")
    await db.set_model_catalog_enabled(catalog_id, body.enabled)
    # If this was the default and it's being disabled, pick a new default.
    if body.enabled and entry.get("is_default"):
        pass  # remains default
    if not body.enabled and entry.get("is_default"):
        remaining = await db.list_model_catalog(enabled_only=True)
        if remaining:
            new_default = remaining[0]
            await db.set_model_catalog_default(new_default["id"])
    return await db.get_model_catalog_entry(catalog_id)  # type: ignore[return-value]


@router.patch("/models/catalog/{catalog_id}/default")
async def set_model_catalog_default_endpoint(request: Request, catalog_id: str) -> dict:
    db = db_of(request)
    entry = await db.get_model_catalog_entry(catalog_id)
    if entry is None:
        raise HTTPException(404, "Catalog entry not found.")
    if not entry.get("enabled"):
        raise HTTPException(400, "Only enabled models can be the default.")
    await db.set_model_catalog_default(catalog_id)
    return await db.get_model_catalog_entry(catalog_id)  # type: ignore[return-value]


@router.delete("/models/catalog/{catalog_id}")
async def delete_model_catalog_endpoint(request: Request, catalog_id: str) -> dict:
    db = db_of(request)
    entry = await db.get_model_catalog_entry(catalog_id)
    if entry is None:
        raise HTTPException(404, "Catalog entry not found.")
    await db.delete_model_catalog_entry(catalog_id)
    return {"ok": True}


@router.get("/health")
async def health(request: Request) -> dict:
    searxng_ok = False
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            response = await client.get(
                f"{CONFIG.searxng_url.rstrip('/')}/healthz",
            )
            searxng_ok = response.status_code == 200
    except Exception:
        pass
    sandbox = await sandbox_status()
    return {
        "ok": True,
        "searxng": searxng_ok,
        "sandbox": sandbox,
        "version": "0.1.0",
    }


@router.get("/auth")
async def auth_state(request: Request) -> dict:
    return {
        "required": bool(CONFIG.password),
        "authenticated": not bool(CONFIG.password) or request.state.authenticated,
    }


@router.post("/login")
async def login(request: Request, body: LoginBody) -> dict:
    if not CONFIG.password:
        return {"ok": True}
    ip = request.client.host if request.client else "unknown"
    if _login_blocked(ip):
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
    if not hmac.compare_digest(body.password, CONFIG.password):
        _failures[ip].append(time.monotonic())
        raise HTTPException(401, "Incorrect password")
    _failures.pop(ip, None)
    response = JSONResponse({"ok": True, "token": request.app.state.session_token})
    response.set_cookie(
        "assistant_session",
        request.app.state.session_token,
        max_age=60 * 60 * 24 * 30,
        httponly=True,
        samesite="lax",
        secure=CONFIG.cookie_secure,
    )
    return response


@router.post("/logout")
async def logout() -> dict:
    response = JSONResponse({"ok": True})
    response.delete_cookie("assistant_session")
    return response
