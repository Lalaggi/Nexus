"""Provider registry, API-key accounts, and OpenAI-compatible streaming client.

The design mirrors OpenCode's provider layer in two important ways:

* a provider is a small declarative definition (endpoint, auth, model listing,
  request shape), not a pile of ``if provider == ...`` checks scattered across
  routes; and
* credentials are separate, named *accounts*. A provider can have several
  independent keys (for example a confidential OpenRouter workspace with ZDR
  enforced and a second account for models that cannot run with ZDR). Each
  catalog model is bound to one account so routing never silently crosses a
  privacy boundary.

The older single-key model is still understood: a stored ``nim_api_key`` or
``openrouter_api_key`` is exposed as a synthetic account when no account rows
exist. The database migration normally turns those keys into real accounts.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, NamedTuple

import httpx

from .config import CONFIG
from .db import Database
from .retry import RetryPolicy, error_code

logger = logging.getLogger(__name__)

RetryCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


class _RetryRequest(Exception):
    """Internal signal: close this response and retry after the given delay.

    ``sanitized_recovery`` marks the one narrow retry issued after an HTTP
    400 when the outgoing history contained unparseable tool-call arguments:
    that retry resends the payload with those arguments replaced, so it must
    not consume one of the policy's regular retry attempts.
    """

    def __init__(self, message: str, delay: float, *, sanitized_recovery: bool = False):
        super().__init__(message)
        self.message = message
        self.delay = delay
        self.sanitized_recovery = sanitized_recovery


class ProviderError(RuntimeError):
    """A provider failure with an optional machine-readable classification.

    ``code`` is one of ``quota``, ``auth``, ``rate_limit``, ``server``,
    ``request``, ``network`` (or empty when unknown). ``provider`` is the
    provider id that failed and ``account`` the account label, so the UI can
    tell the user exactly which key needs attention.

    ``status`` is the HTTP status that produced the failure (0 when the
    failure never reached an HTTP response). ``detail`` is the provider's
    error detail without the ``"<label> returned HTTP <status>:"`` prefix,
    and ``upstream_raw`` preserves OpenRouter's ``error.metadata.raw`` —
    the upstream provider's own reason, which the generic
    ``error.message`` (often just "Provider returned error") would
    otherwise hide. ``raw`` is kept as a short alias for ``upstream_raw``.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "",
        provider: str = "",
        account: str = "",
        status: int = 0,
        detail: str = "",
        upstream_raw: str = "",
    ):
        super().__init__(message)
        self.code = code
        self.provider = provider
        self.account = account
        self.status = status
        self.detail = detail
        self.upstream_raw = upstream_raw
        self.raw = upstream_raw


@dataclass(frozen=True)
class ProviderDefinition:
    """Everything the app needs to know about one provider family."""

    id: str
    label: str
    short_label: str
    default_base_url: str
    docs: str
    env_names: tuple[str, ...]
    legacy_setting: str
    # OpenRouter exposes /models/user, which lists only the models the current
    # key can use. Per-account sync uses it so a model available on one key and
    # not another lands in the catalog bound to the right account.
    user_models: bool = False

    def base_url(self, override: str = "") -> str:
        configured = (override or "").strip().rstrip("/")
        return configured or self.default_base_url


PROVIDERS: dict[str, ProviderDefinition] = {
    "nim": ProviderDefinition(
        id="nim",
        label="NVIDIA NIM",
        short_label="NVIDIA",
        default_base_url="https://integrate.api.nvidia.com/v1",
        docs="https://build.nvidia.com/",
        env_names=("NVIDIA_API_KEY", "NIM_API_KEY"),
        legacy_setting="nim_api_key",
    ),
    "openrouter": ProviderDefinition(
        id="openrouter",
        label="OpenRouter",
        short_label="OpenRouter",
        default_base_url="https://openrouter.ai/api/v1",
        docs="https://openrouter.ai/models",
        env_names=("OPENROUTER_API_KEY",),
        legacy_setting="openrouter_api_key",
        user_models=True,
    ),
}

PROVIDER_IDS: tuple[str, ...] = tuple(PROVIDERS)


def provider_definition(provider: str) -> ProviderDefinition | None:
    return PROVIDERS.get((provider or "").strip().lower())


def provider_ids() -> tuple[str, ...]:
    return PROVIDER_IDS


@dataclass(frozen=True)
class ProviderAccount:
    """One named API key / connection for a provider."""

    id: str
    provider: str
    label: str
    key: str
    base_url: str = ""
    options: dict[str, Any] = field(default_factory=dict)
    is_default: bool = False
    enabled: bool = True
    source: str = "stored"  # "stored" or "legacy"

    @property
    def zdr(self) -> bool | None:
        value = self.options.get("zdr")
        return value if isinstance(value, bool) else None

    @property
    def headers(self) -> dict[str, str]:
        raw = self.options.get("headers")
        if not isinstance(raw, dict):
            return {}
        return {str(key): str(value) for key, value in raw.items() if value is not None}

    @property
    def body(self) -> dict[str, Any]:
        raw = self.options.get("body")
        return dict(raw) if isinstance(raw, dict) else {}


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    base_url: str
    model_id: str
    key_name: str
    docs: str
    routing: dict[str, Any] | None = None
    account_id: str = ""
    account_label: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] = field(default_factory=dict)

    @property
    def describe(self) -> str:
        if self.account_label and self.account_label != self.label:
            return f"{self.label} ({self.account_label})"
        return self.label


@dataclass(frozen=True)
class ResolvedModel:
    """A model fully resolved to a provider, model id, account, and API key."""

    name: str  # display name
    model_id: str  # actual model id sent to the API
    provider: ProviderSpec
    key: str
    supports_vision: bool = True
    # OpenRouter-listed input modalities (``text``/``image``/``video``/
    # ``audio``/``file``); ``None`` when the catalog entry carries no
    # architecture metadata. ``supports_vision`` keeps its legacy meaning
    # (unknown counts as vision-capable) for back-compat.
    input_modalities: frozenset[str] | None = None
    supports_tools: bool = True
    supports_reasoning: bool = False
    account_id: str = ""
    account_label: str = ""
    context_length: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


# Fallback model id used when a chat has no explicit model selection. The
# catalog (seeded with Nemotron on NIM + OpenRouter) is the source of truth for
# available models; this is only a last-resort default.
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"


def _legacy_key(provider: str) -> str:
    if provider == "nim":
        return (CONFIG.nim_key or "").strip()
    return (CONFIG.openrouter_key or "").strip()


def _legacy_base_url(provider: str) -> str:
    if provider == "nim":
        return (CONFIG.nim_base_url or "").strip().rstrip("/")
    return (CONFIG.openrouter_base_url or "").strip().rstrip("/")


def _account_from_row(row: dict) -> ProviderAccount:
    return ProviderAccount(
        id=str(row["id"]),
        provider=str(row["provider"]),
        label=str(row.get("label") or row["provider"]),
        key=str(row.get("api_key") or ""),
        base_url=str(row.get("base_url") or ""),
        options=dict(row.get("options") or {}),
        is_default=bool(row.get("is_default")),
        enabled=bool(row.get("enabled", True)),
        source="stored",
    )


def _legacy_account(provider: str, key: str) -> ProviderAccount:
    definition = PROVIDERS[provider]
    return ProviderAccount(
        id=f"legacy:{provider}",
        provider=provider,
        label=f"{definition.short_label} key",
        key=key.strip(),
        base_url=_legacy_base_url(provider),
        is_default=True,
        enabled=True,
        source="legacy",
    )


async def _legacy_key_from_db(db: Database, provider: str) -> str:
    definition = PROVIDERS[provider]
    stored = (await db.get_setting(definition.legacy_setting, "") or "").strip()
    return stored or _legacy_key(provider)


async def list_accounts(
    db: Database,
    provider: str | None = None,
    *,
    include_disabled: bool = True,
) -> list[ProviderAccount]:
    """Return stored accounts, plus a synthetic legacy key when none exist."""

    providers = [provider] if provider else list(PROVIDER_IDS)
    accounts: list[ProviderAccount] = []
    for pid in providers:
        if pid not in PROVIDERS:
            continue
        rows = await db.list_provider_accounts(pid)
        accounts.extend(_account_from_row(row) for row in rows)
        if not rows:
            key = await _legacy_key_from_db(db, pid)
            if key:
                accounts.append(_legacy_account(pid, key))
    if not include_disabled:
        accounts = [account for account in accounts if account.enabled]
    return accounts


async def get_account(db: Database, account_id: str) -> ProviderAccount | None:
    if not account_id:
        return None
    row = await db.get_provider_account(account_id)
    if row:
        return _account_from_row(row)
    for provider in PROVIDER_IDS:
        if account_id == f"legacy:{provider}":
            key = await _legacy_key_from_db(db, provider)
            if key:
                return _legacy_account(provider, key)
    return None


async def default_account(db: Database, provider: str) -> ProviderAccount | None:
    accounts = await list_accounts(db, provider)
    enabled = [account for account in accounts if account.enabled]
    if not enabled:
        return None
    return next((account for account in enabled if account.is_default), enabled[0])


async def disable_unavailable_models(db: Database) -> int:
    """Disable catalog models that cannot resolve an API key.

    The model picker already hides these, and the account controls lock the
    toggle for a provider with no key.  Without this pass such a model could
    stay ``enabled`` after its last key was removed: it would be invisible in
    the composer yet impossible to switch off in Settings.
    """
    catalog = await db.list_model_catalog()
    enabled_by_provider: dict[str, set[str]] = {}
    for provider in PROVIDER_IDS:
        accounts = await list_accounts(db, provider)
        enabled_by_provider[provider] = {
            account.id for account in accounts if account.enabled
        }
    # A brand-new install has no keys at all. Leave the seeded catalog alone
    # rather than disabling everything before the first key is added.
    if not any(enabled_by_provider.values()):
        return 0

    changed = 0
    for provider in PROVIDER_IDS:
        enabled_ids = enabled_by_provider[provider]
        for row in catalog:
            if row.get("provider") != provider or not row.get("enabled"):
                continue
            bound_id = str(row.get("account_id") or "")
            usable = bool(enabled_ids) and (not bound_id or bound_id in enabled_ids)
            if usable:
                continue
            await db.set_model_catalog_enabled(row["id"], False)
            changed += 1
    return changed


async def api_keys(db: Database) -> dict[str, str]:
    """Return the default key for each provider (compatibility helper)."""
    result: dict[str, str] = {}
    accounts = await list_accounts(db)
    for provider in PROVIDER_IDS:
        account = next(
            (a for a in accounts if a.provider == provider and a.is_default),
            next((a for a in accounts if a.provider == provider), None),
        )
        result[provider] = account.key if account else ""
    return result


async def preferred_provider(db: Database) -> str:
    value = (await db.get_setting("provider", CONFIG.provider)).strip().lower()
    return value if value in {"auto", *PROVIDER_IDS} else "auto"


def split_provider_list(value: str) -> list[str]:
    """Parse a comma-separated list of provider slugs, dropping blanks/dupes."""
    seen: set[str] = set()
    result: list[str] = []
    for token in value.split(","):
        slug = token.strip().lower()
        if slug and slug not in seen:
            seen.add(slug)
            result.append(slug)
    return result


def _merge_routing_options(routing: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    """Overlay account-specific OpenRouter routing onto the global defaults."""
    merged = dict(routing)
    # A full `provider` object in the account options is applied first; the
    # named toggles below then win, because they are what the UI exposes.
    extra = options.get("provider")
    if isinstance(extra, dict):
        merged.update(extra)
    if options.get("zdr") is True:
        merged["zdr"] = True
    data_collection = options.get("data_collection")
    if data_collection in {"allow", "deny"}:
        merged["data_collection"] = data_collection
    for key in ("sort", "quantizations", "require_parameters", "max_price"):
        value = options.get(key)
        if value is not None:
            merged[key] = value
    return merged


async def openrouter_routing(
    db: Database, account: ProviderAccount | None = None
) -> dict[str, Any]:
    """Build OpenRouter's ``provider`` request object from stored settings.

    ``only`` and ``ignore`` are mutually exclusive upstream. When both are
    present the allowlist wins so the user always gets an explicit selection.
    ``allow_fallbacks`` is only sent when disabled; OpenRouter defaults to true.
    Account-level options (notably ``zdr``) are merged on top.
    """
    order = split_provider_list(await db.get_setting("openrouter_provider_order", ""))
    only = split_provider_list(await db.get_setting("openrouter_provider_only", ""))
    ignore = split_provider_list(await db.get_setting("openrouter_provider_ignore", ""))
    allow_fallbacks = (
        await db.get_setting("openrouter_allow_fallbacks", "true")
    ).strip().lower() not in {"false", "0", "no", "off"}

    routing: dict[str, Any] = {}
    if order:
        routing["order"] = order
    if only:
        routing["only"] = only
    elif ignore:
        routing["ignore"] = ignore
    if not allow_fallbacks:
        routing["allow_fallbacks"] = False
    if account is not None:
        routing = _merge_routing_options(routing, account.options)
    return routing


def normalize_upstream_provider(name: str | None) -> str:
    """Normalize an upstream provider name/slug for comparison.

    OpenRouter routing uses slugs (``google-vertex``, ``meta``) while stream
    chunks may carry display names (``Google Vertex``); hyphenating the
    lowercased name makes the common cases meet. Region suffixes after a
    slash are dropped (``google-vertex/us`` -> ``google-vertex``).
    """
    base = (name or "").strip().lower().split("/", 1)[0]
    return re.sub(r"[^a-z0-9]+", "-", base).strip("-")


def pinned_upstream_base(routing: dict[str, Any] | None) -> str:
    """The single upstream host a routing object guarantees, or ``""``.

    Guaranteed only by a singleton ``only``, or a singleton ``order`` with
    fallbacks disabled. ``order`` with fallbacks on can still escape to a
    sibling host, so it guarantees nothing.
    """
    if not isinstance(routing, dict):
        return ""
    only = routing.get("only")
    if isinstance(only, list) and len(only) == 1:
        return normalize_upstream_provider(str(only[0]))
    order = routing.get("order")
    if (
        isinstance(order, list)
        and len(order) == 1
        and routing.get("allow_fallbacks") is False
    ):
        return normalize_upstream_provider(str(order[0]))
    return ""


def _provider_default_model(
    provider: str,
    catalog: list[dict],
    default_entry: dict | None,
) -> str | None:
    """Return the best model id to use for ``provider`` from the catalog.

    Prefers the global default when it belongs to this provider, then an
    enabled model, and only then a disabled one (so a provider with nothing
    enabled still gets a stable answer instead of an empty model id).
    """
    if default_entry and default_entry["provider"] == provider and default_entry["enabled"]:
        return str(default_entry["model_id"])
    owned = [row for row in catalog if row["provider"] == provider and row["enabled"]]
    if not owned:
        owned = [row for row in catalog if row["provider"] == provider]
    owned.sort(key=lambda row: (not row["is_default"], str(row["name"]).lower()))
    return str(owned[0]["model_id"]) if owned else None


async def resolve_selection(
    db: Database,
    provider: str | None,
    model_id: str | None,
    *,
    prefer_model: bool = False,
) -> tuple[str, str]:
    """Resolve a provider and model id into a *consistent* pair.

    Providers use different model ids for the same model (NIM uses
    ``nvidia/nemotron-3.5-super-vl-120b-a12b`` while OpenRouter uses
    ``nvidia/nemotron-3.5-super-vl:free``). Sending an id to a provider that
    does not serve it fails upstream with HTTP 400, so the two hints are always
    reconciled here:

    * an unknown provider (or ``auto``) is inferred from the model's catalog
      entry;
    * a model that belongs to a different provider is replaced with the
      requested provider's default model rather than sent upstream (unless
      ``prefer_model`` is set, i.e. the model was explicitly requested without
      a provider);
    * with no usable hint, the catalog default pair is used.
    """
    provider_hint = (provider or "").strip().lower()
    if provider_hint not in PROVIDERS:
        provider_hint = ""
    model_hint = (model_id or "").strip()

    catalog = await db.list_model_catalog()
    default_entry = next(
        (row for row in catalog if row["is_default"] and row["enabled"]),
        None,
    )

    if model_hint:
        # A model id without a provider prefix is a legacy curated shorthand.
        # Keep the old behaviour: map it to this provider's default when the
        # catalog knows one, otherwise pass it through unchanged.
        if "/" not in model_hint:
            if provider_hint:
                fallback = _provider_default_model(provider_hint, catalog, default_entry)
                return provider_hint, fallback or model_hint
            if default_entry:
                return str(default_entry["provider"]), str(default_entry["model_id"])
            return "nim", model_hint

        owners = {str(row["provider"]) for row in catalog if row["model_id"] == model_hint}
        if provider_hint:
            if not owners or provider_hint in owners:
                return provider_hint, model_hint
            if prefer_model:
                return sorted(owners)[0], model_hint
            fallback = _provider_default_model(provider_hint, catalog, default_entry)
            if fallback:
                return provider_hint, fallback
            # This provider has no catalog models at all: follow the model.
            return sorted(owners)[0], model_hint
        if len(owners) == 1:
            return owners.pop(), model_hint
        if default_entry and default_entry["model_id"] == model_hint:
            return str(default_entry["provider"]), model_hint
        if owners:
            return sorted(owners)[0], model_hint
        if default_entry:
            return str(default_entry["provider"]), str(default_entry["model_id"])
        return "nim", DEFAULT_MODEL

    if provider_hint:
        fallback = _provider_default_model(provider_hint, catalog, default_entry)
        if fallback:
            return provider_hint, fallback
        label = PROVIDERS[provider_hint].label
        raise ProviderError(
            f"No models are available for {label}. Add or enable one in Settings → Models."
        )
    if default_entry:
        return str(default_entry["provider"]), str(default_entry["model_id"])
    return "nim", DEFAULT_MODEL


def _catalog_metadata(entry: dict | None) -> dict[str, Any]:
    if not entry:
        return {}
    raw = entry.get("metadata_json") or "{}"
    try:
        value = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


_KNOWN_MODALITIES = {"text", "image", "video", "audio", "file", "decisions"}


def _input_modalities(entry: dict | None) -> frozenset[str] | None:
    """Parse OpenRouter/NIM input modalities from a catalog entry.

    Returns ``None`` when the entry has no usable architecture metadata
    (unknown capabilities), otherwise the normalized set from
    ``architecture.input_modalities`` (a list) or the NIM-style
    ``architecture.modality`` string, which may pack several tokens
    (e.g. ``"text+image"``). ``vision`` normalizes to ``image``.
    """
    metadata = _catalog_metadata(entry)
    architecture = metadata.get("architecture")
    if not isinstance(architecture, dict):
        return None
    raw = architecture.get("input_modalities") or architecture.get("modality")
    tokens: list[str] = []
    if isinstance(raw, list):
        tokens = [str(item) for item in raw]
    elif isinstance(raw, str):
        tokens = re.split(r"[^a-zA-Z]+", raw)
    modalities: set[str] = set()
    for token in tokens:
        token = token.strip().lower()
        if token == "vision":
            token = "image"
        if token in _KNOWN_MODALITIES:
            modalities.add(token)
    return frozenset(modalities) if modalities else None


def _capabilities(entry: dict | None) -> tuple[bool, bool, bool, frozenset[str] | None]:
    metadata = _catalog_metadata(entry)
    modalities = _input_modalities(entry)
    supported = metadata.get("supported_parameters")
    parameters = {str(item) for item in supported} if isinstance(supported, list) else set()

    # Legacy semantics: unknown metadata counts as vision-capable (the old
    # default). Audio/video/file are stricter — callers require the modality
    # to be explicitly listed before sending native parts.
    vision = modalities is None or "image" in modalities
    tools = (
        True
        if not parameters
        else bool(parameters & {"tools", "tool_choice", "function_calling", "parallel_tool_calls"})
    )
    reasoning = bool(
        parameters & {"reasoning", "reasoning_effort", "include_reasoning", "reasoning_content"}
    )
    return vision, tools, reasoning, modalities


async def _account_for_model(
    db: Database,
    provider: str,
    model_id: str,
    account_id: str | None = None,
) -> ProviderAccount:
    accounts = await list_accounts(db, provider)
    if not accounts:
        label = PROVIDERS[provider].label
        raise ProviderError(f"No API key configured for {label}. Add one in Settings → Provider.")

    if account_id:
        match = next((account for account in accounts if account.id == account_id), None)
        if match is None:
            raise ProviderError(
                "The account selected for this model no longer exists. "
                "Bind the model to another account in Settings → Models."
            )
        if not match.enabled:
            raise ProviderError(
                f"The account '{match.label}' is disabled. Enable it in Settings → Provider."
            )
        return match

    entry = await db.get_model_catalog_entry_by_model(provider, model_id)
    bound_id = str((entry or {}).get("account_id") or "")
    if bound_id:
        match = next((account for account in accounts if account.id == bound_id), None)
        if match is None:
            raise ProviderError(
                f"{model_id} is bound to an account that no longer exists. "
                "Bind it to another account in Settings → Models."
            )
        if not match.enabled:
            raise ProviderError(
                f"{model_id} is bound to the disabled account '{match.label}'. "
                "Enable that account or bind the model elsewhere."
            )
        return match

    enabled = [account for account in accounts if account.enabled]
    if not enabled:
        label = PROVIDERS[provider].label
        raise ProviderError(
            f"All {label} accounts are disabled. Enable one in Settings → Provider."
        )
    return next((account for account in enabled if account.is_default), enabled[0])


async def resolve_provider(
    db: Database,
    provider: str,
    model_id: str,
    *,
    account_id: str | None = None,
) -> ResolvedModel:
    """Resolve a provider + model ID to a concrete connection and API key.

    The pair is normalised with :func:`resolve_selection` first so a stale or
    mismatched selection can never send a model id to the wrong provider. The
    model's catalog entry may bind it to a specific account; otherwise the
    provider's default account is used.
    """
    requested = (provider or "").strip().lower()
    if requested and requested not in PROVIDERS and requested != "auto":
        raise ProviderError(f"Unknown provider: {requested or '<none>'}")
    provider, model_id = await resolve_selection(db, requested, model_id)
    definition = PROVIDERS[provider]
    account = await _account_for_model(db, provider, model_id, account_id)
    key = (account.key or "").strip()
    if not key:
        raise ProviderError(
            f"The account '{account.label}' has no API key. Add one in Settings → Provider."
        )

    base_url = definition.base_url(account.base_url or _legacy_base_url(provider))
    routing = await openrouter_routing(db, account) if provider == "openrouter" else None
    entry = await db.get_model_catalog_entry_by_model(provider, model_id)
    vision, tools, reasoning, modalities = _capabilities(entry)
    metadata = _catalog_metadata(entry)

    spec = ProviderSpec(
        id=provider,
        label=definition.label,
        base_url=base_url,
        model_id=model_id,
        key_name=f"{provider}_api_key",
        docs=definition.docs,
        routing=routing,
        account_id=account.id,
        account_label=account.label,
        headers=account.headers,
        body=account.body,
    )
    return ResolvedModel(
        name=str((entry or {}).get("name") or model_id),
        model_id=model_id,
        provider=spec,
        key=key,
        supports_vision=vision,
        input_modalities=modalities,
        supports_tools=tools,
        supports_reasoning=reasoning,
        account_id=account.id,
        account_label=account.label,
        context_length=int((entry or {}).get("context_length") or 0),
        metadata=metadata,
    )


def _headers(provider: ProviderSpec, key: str) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "Nexus/0.1 (self-hosted)",
    }
    if provider.id == "openrouter":
        headers["HTTP-Referer"] = "http://localhost:8848"
        headers["X-Title"] = "Nexus"
    # Account headers can add attribution or proxy headers, but never replace
    # the bearer credential chosen above.
    for name, value in provider.headers.items():
        if name.lower() == "authorization":
            continue
        headers[name] = value
    return headers


def is_valid_tool_call_arguments(arguments: Any) -> bool:
    """Whether a tool call's ``arguments`` are a JSON object string.

    Providers (Google Vertex via OpenRouter in particular) reject a
    replayed assistant tool call whose arguments are not valid JSON, so a
    truncated model-generated blob must never be echoed back verbatim.
    A dict is accepted as-is; a string must parse to a JSON object.
    """
    if isinstance(arguments, dict):
        return True
    if not isinstance(arguments, str):
        return False
    text = arguments.strip()
    if not text:
        return False
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return False
    return isinstance(parsed, dict)


def sanitize_tool_call_arguments(
    messages: list[dict],
) -> tuple[list[dict], int]:
    """Replace unparseable tool-call arguments in ``messages`` with ``{}``.

    Returns ``(cleaned, count)`` where ``count`` is how many tool calls had
    invalid arguments. Messages without a change are shared with the input
    (no deep copy of large content such as embedded images); only an
    assistant message containing a fixed call — and that call/function —
    is copied. Replacing rather than dropping the call keeps the paired
    ``role: "tool"`` result attached, so the model still sees that the
    call failed and can self-correct.
    """
    cleaned: list[dict] = []
    replaced = 0
    for message in messages:
        if (
            not isinstance(message, dict)
            or message.get("role") != "assistant"
            or not isinstance(message.get("tool_calls"), list)
        ):
            cleaned.append(message)
            continue
        calls: list[Any] = []
        changed = False
        for call in message["tool_calls"]:
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                calls.append(call)
                continue
            arguments = call["function"].get("arguments", "{}")
            if is_valid_tool_call_arguments(arguments):
                calls.append(call)
                continue
            new_call = dict(call)
            new_function = dict(call["function"])
            new_function["arguments"] = "{}"
            new_call["function"] = new_function
            calls.append(new_call)
            changed = True
            replaced += 1
        if changed:
            new_message = dict(message)
            new_message["tool_calls"] = calls
            cleaned.append(new_message)
        else:
            cleaned.append(message)
    return cleaned, replaced


def strip_opaque_reasoning(messages: list[dict]) -> tuple[list[dict], int]:
    """Remove host-scoped (encrypted/signed) reasoning details from a copy.

    Recovery path for a cross-host replay 400: the portable reasoning (scalar
    field + unsigned details) and the tool-call pairing stay intact, only the
    opaque entries are dropped. Returns ``(cleaned, removed_count)``; messages
    without opaque entries are shared, never deep-copied.
    """
    cleaned: list[dict] = []
    removed = 0
    for message in messages:
        if not isinstance(message, dict) or not isinstance(
            message.get("reasoning_details"), list
        ):
            cleaned.append(message)
            continue
        kept = [d for d in message["reasoning_details"] if not is_opaque_detail(d)]
        dropped = len(message["reasoning_details"]) - len(kept)
        if not dropped:
            cleaned.append(message)
            continue
        removed += dropped
        new_message = dict(message)
        if kept:
            new_message["reasoning_details"] = kept
        else:
            new_message.pop("reasoning_details", None)
        cleaned.append(new_message)
    return cleaned, removed


_REASONING_400_RE = re.compile(r"reasoning|signature|thought|thinking|encrypted", re.IGNORECASE)

# OpenRouter-side provider filtering failures (privacy ignores / ZDR /
# workspace guardrails leaving no eligible endpoint). Sometimes these
# interact with a sticky session_id from an earlier turn; retrying once
# without it is safe (session_id is a routing hint, not a privacy control —
# zdr/only/ignore in the provider object are never stripped).
_NO_PROVIDER_RE = re.compile(
    r"providers have been ignored|no provider aligns|workspace guardrails|all providers",
    re.IGNORECASE,
)


def _input_modality_kinds(messages: list[dict]) -> set[str]:
    """Media input kinds present in a request (audio/video/file/image)."""
    kinds: set[str] = set()
    part_kinds = {
        "input_audio": "audio",
        "video_url": "video",
        "file": "file",
        "image_url": "image",
    }
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict):
                kind = part_kinds.get(str(part.get("type")))
                if kind:
                    kinds.add(kind)
    return kinds


class StreamClient:
    def __init__(
        self,
        provider: ProviderSpec,
        key: str,
        *,
        policy: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.provider = provider
        self.key = key
        self.policy = policy or RetryPolicy.from_config()
        self.transport = transport

    async def _notify_retry(
        self,
        callback: RetryCallback | None,
        attempt: int,
        max_attempts: int,
        delay: float,
        message: str,
    ) -> None:
        if callback is None:
            return
        result = callback(
            {
                "type": "retry",
                "attempt": attempt + 1,
                "max_attempts": max_attempts,
                "delay_ms": int(round(delay * 1000)),
                "message": message,
            }
        )
        if inspect.isawaitable(result):
            await result

    async def _wait(
        self,
        delay: float,
        cancel: asyncio.Event | None,
    ) -> bool:
        """Sleep for ``delay`` seconds; return False if Stop was pressed."""
        if cancel is not None and cancel.is_set():
            return False
        if delay <= 0:
            return True
        if cancel is None:
            await asyncio.sleep(delay)
            return True
        try:
            await asyncio.wait_for(cancel.wait(), timeout=delay)
        except TimeoutError:
            return True
        return False

    def _provider_error(
        self, message: str, *, status: int, body: str = "", raw: str = ""
    ) -> ProviderError:
        detail = _error_detail(body) if body else ""
        upstream_raw = (raw or _raw_from_body(body))[:4000]
        logger.warning(
            "%s (status=%s code=%s provider=%s account=%s upstream_raw=%s)",
            message,
            status,
            error_code(status, body),
            self.provider.id,
            self.provider.account_label,
            upstream_raw or detail,
        )
        return ProviderError(
            message,
            code=error_code(status, body),
            provider=self.provider.id,
            account=self.provider.account_label,
            status=status,
            detail=detail,
            upstream_raw=upstream_raw,
        )

    async def stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tool_choice: str | None = "auto",
        model_id: str | None = None,
        *,
        cancel: asyncio.Event | None = None,
        on_retry: RetryCallback | None = None,
        max_attempts: int | None = None,
        session_id: str | None = None,
    ) -> AsyncIterator[dict]:
        core: dict[str, Any] = {
            "model": model_id or self.provider.model_id,
            "messages": messages,
            "stream": True,
            "temperature": CONFIG.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or CONFIG.max_tokens,
        }
        if tools:
            core["tools"] = tools
            core["tool_choice"] = tool_choice or "auto"
        payload: dict[str, Any] = {}
        # Account body options (for example OpenRouter plugins or a server-side
        # fallback model list) are applied first and may never replace the
        # conversation or the request mode.
        for name, value in self.provider.body.items():
            if name not in core:
                payload[name] = value
        payload.update(core)
        if self.provider.id == "openrouter" and self.provider.routing:
            payload["provider"] = self.provider.routing
        # OpenRouter sticky routing: a session_id pins follow-ups to the
        # provider that served this conversation (per model), which keeps
        # host-scoped signed/encrypted reasoning replayable. Only sent when
        # the caller detected encrypted reasoning for this chat/model —
        # open-reasoning models keep default (price/speed-weighted) routing.
        if self.provider.id == "openrouter" and session_id:
            payload["session_id"] = session_id

        timeout = httpx.Timeout(connect=20.0, read=CONFIG.request_timeout, write=60.0, pool=20.0)
        attempts = max(1, max_attempts if max_attempts is not None else self.policy.max_attempts)
        timeout_attempts = max(1, self.policy.timeout_attempts)
        timeouts = 0
        yielded = False
        last_error: Exception | None = None
        label = self.provider.describe
        # A model-generated tool call can carry truncated, unparseable JSON
        # arguments (for example when a long write_file body hits the output
        # cap). Replaying that verbatim poisons every later request — Google
        # Vertex rejects it with a terminal HTTP 400. The agent loop already
        # sanitizes the history it builds, so this is the backstop for any
        # other caller: remember a sanitized copy, and if the provider
        # answers 400 to a history known to contain malformed arguments,
        # retry exactly once with the sanitized payload. Other 400s stay
        # terminal — retrying auth/request errors indiscriminately is wrong.
        sanitized_messages, malformed_tool_calls = sanitize_tool_call_arguments(messages)
        sanitized_retry_used = False
        # A signed/encrypted reasoning block replayed to a sibling upstream
        # host behind the same slug (failover flips host between turns) can
        # draw a terminal 400 that would repeat every turn. Recovery: retry
        # once with opaque details stripped (portable reasoning kept).
        stripped_messages, opaque_details = strip_opaque_reasoning(sanitized_messages)
        reasoning_retry_used = False
        session_suggested = self.provider.id == "openrouter" and bool(session_id)
        session_retry_used = False
        # Modality support is per-endpoint on OpenRouter (the model-level
        # list is the union across providers), so a no-eligible-provider
        # failure on a media-carrying request usually means the endpoints
        # passing routing/guardrails don't accept that input. Say so in the
        # error instead of surfacing only OR's opaque 404 text.
        media_kinds = _input_modality_kinds(messages)

        def _no_provider_hint(error_text: str) -> str:
            if media_kinds and _NO_PROVIDER_RE.search(error_text):
                kinds = ", ".join(sorted(media_kinds))
                return (
                    f" The request contained {kinds} input, but no provider eligible "
                    "under your routing/guardrails accepts it for this model (input "
                    "support varies per endpoint even when the model lists the "
                    "modality). Check OpenRouter privacy/guardrail settings, or use "
                    "a model whose eligible providers accept that input."
                )
            return ""

        attempt = 0
        while attempt < attempts:
            attempt += 1
            if cancel is not None and cancel.is_set():
                return
            try:
                async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
                    request = client.build_request(
                        "POST",
                        f"{self.provider.base_url}/chat/completions",
                        headers=_headers(self.provider, self.key),
                        json=payload,
                    )
                    response = await client.send(request, stream=True)
                    try:
                        if response.status_code >= 400:
                            body = (await response.aread()).decode("utf-8", "replace")
                            detail = _error_detail(body)
                            message = f"{label} returned HTTP {response.status_code}: {detail}"
                            if (
                                response.status_code == 400
                                and malformed_tool_calls
                                and not sanitized_retry_used
                                and not yielded
                            ):
                                sanitized_retry_used = True
                                payload["messages"] = sanitized_messages
                                logger.warning(
                                    "%s returned HTTP 400 and the history contains %d "
                                    "malformed tool-call argument(s); retrying once "
                                    "with sanitized arguments",
                                    label,
                                    malformed_tool_calls,
                                )
                                raise _RetryRequest(message, 0.0, sanitized_recovery=True)
                            if (
                                response.status_code == 400
                                and opaque_details
                                and not reasoning_retry_used
                                and not yielded
                                and _REASONING_400_RE.search(body)
                            ):
                                reasoning_retry_used = True
                                payload["messages"] = stripped_messages
                                logger.warning(
                                    "%s returned HTTP 400 mentioning reasoning and the "
                                    "history carries %d opaque detail(s); retrying once "
                                    "with opaque reasoning stripped",
                                    label,
                                    opaque_details,
                                )
                                raise _RetryRequest(message, 0.0, sanitized_recovery=True)
                            if (
                                response.status_code in {400, 404}
                                and session_suggested
                                and not session_retry_used
                                and not yielded
                                and _NO_PROVIDER_RE.search(body)
                            ):
                                session_retry_used = True
                                payload.pop("session_id", None)
                                logger.warning(
                                    "%s returned HTTP %s with no eligible provider and a "
                                    "sticky session_id was sent; retrying once without it "
                                    "(privacy/routing constraints unchanged)",
                                    label,
                                    response.status_code,
                                )
                                raise _RetryRequest(message, 0.0, sanitized_recovery=True)
                            if (
                                not yielded
                                and attempt < attempts
                                and self.policy.should_retry(
                                    response.status_code, body, response.headers
                                )
                            ):
                                delay = self.policy.delay(
                                    attempt - 1,
                                    self.policy.retry_after_ms(response.headers),
                                )
                                raise _RetryRequest(message, delay)
                            raise self._provider_error(
                                message + _no_provider_hint(body),
                                status=response.status_code,
                                body=body,
                            )

                        retry_message: str | None = None
                        retry_delay = 0.0
                        retry_sanitized = False
                        async for line in response.aiter_lines():
                            if cancel is not None and cancel.is_set():
                                return
                            line = line.strip()
                            if not line or line.startswith(":"):
                                continue
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                return
                            try:
                                chunk = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            stream_error = _stream_error(chunk)
                            if stream_error is not None:
                                status, detail = stream_error
                                message = f"{label} stream error: {detail}"
                                if (
                                    status == 400
                                    and malformed_tool_calls
                                    and not sanitized_retry_used
                                    and not yielded
                                ):
                                    sanitized_retry_used = True
                                    payload["messages"] = sanitized_messages
                                    retry_sanitized = True
                                    retry_message = message
                                    logger.warning(
                                        "%s stream error HTTP 400 and the history contains %d "
                                        "malformed tool-call argument(s); retrying once "
                                        "with sanitized arguments",
                                        label,
                                        malformed_tool_calls,
                                    )
                                    break
                                if (
                                    status == 400
                                    and opaque_details
                                    and not reasoning_retry_used
                                    and not yielded
                                    and _REASONING_400_RE.search(detail)
                                ):
                                    reasoning_retry_used = True
                                    payload["messages"] = stripped_messages
                                    retry_sanitized = True
                                    retry_message = message
                                    logger.warning(
                                        "%s stream error HTTP 400 mentioning reasoning and "
                                        "the history carries %d opaque detail(s); retrying "
                                        "once with opaque reasoning stripped",
                                        label,
                                        opaque_details,
                                    )
                                    break
                                if (
                                    status in {400, 404}
                                    and session_suggested
                                    and not session_retry_used
                                    and not yielded
                                    and _NO_PROVIDER_RE.search(detail)
                                ):
                                    session_retry_used = True
                                    payload.pop("session_id", None)
                                    retry_sanitized = True
                                    retry_message = message
                                    logger.warning(
                                        "%s stream error HTTP %s with no eligible provider "
                                        "and a sticky session_id was sent; retrying once "
                                        "without it (privacy/routing constraints unchanged)",
                                        label,
                                        status,
                                    )
                                    break
                                if (
                                    not yielded
                                    and attempt < attempts
                                    and self.policy.should_retry(status, detail)
                                ):
                                    retry_message = message
                                    retry_delay = self.policy.delay(
                                        attempt - 1,
                                        self.policy.retry_after_ms(response.headers),
                                    )
                                    break
                                raise self._provider_error(
                                    message + _no_provider_hint(detail),
                                    status=status,
                                    body=detail,
                                    raw=_error_raw(chunk.get("error")),
                                )
                            yielded = True
                            yield chunk

                        if retry_message is not None:
                            raise _RetryRequest(
                                retry_message, retry_delay, sanitized_recovery=retry_sanitized
                            )
                        return
                    finally:
                        await response.aclose()
            except _RetryRequest as retry:
                await self._notify_retry(
                    on_retry,
                    attempt,
                    attempts,
                    retry.delay,
                    retry.message,
                )
                if not await self._wait(retry.delay, cancel):
                    return
                if retry.sanitized_recovery:
                    # The sanitized retry is in addition to the policy's
                    # regular attempts (it is the only extra one, guarded by
                    # sanitized_retry_used), so hand this attempt back.
                    attempt -= 1
                continue
            except ProviderError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                message = f"Could not reach {label}: {exc}. Check your network."
                if yielded:
                    raise ProviderError(
                        f"{label} stream was interrupted after partial output: {exc}",
                        code="network",
                        provider=self.provider.id,
                        account=self.provider.account_label,
                    ) from exc
                if isinstance(exc, httpx.TimeoutException):
                    timeouts += 1
                if attempt >= attempts or timeouts >= timeout_attempts:
                    raise ProviderError(
                        message,
                        code="network",
                        provider=self.provider.id,
                        account=self.provider.account_label,
                    ) from exc
                delay = self.policy.delay(attempt - 1)
                await self._notify_retry(
                    on_retry,
                    attempt,
                    attempts,
                    delay,
                    message,
                )
                if not await self._wait(delay, cancel):
                    return
                continue

        raise ProviderError(
            f"{label} request failed: {last_error}",
            code="network",
            provider=self.provider.id,
            account=self.provider.account_label,
        )


def _error_raw(error: Any) -> str:
    """Return OpenRouter's ``error.metadata.raw`` upstream reason, if present.

    OpenRouter forwards the upstream provider's own error text in
    ``metadata.raw`` while ``error.message`` is often a generic
    "Provider returned error" — discarding ``raw`` made real failures
    (for example a Vertex 400) undiagnosable from the UI and the logs.
    """
    if not isinstance(error, dict):
        return ""
    metadata = error.get("metadata")
    if isinstance(metadata, dict):
        raw = metadata.get("raw")
        if raw is not None and str(raw).strip():
            return raw.strip() if isinstance(raw, str) else json.dumps(
                raw, ensure_ascii=False, default=str
            )
    direct = error.get("raw")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    return ""


def _raw_from_body(body: str) -> str:
    """Extract ``error.metadata.raw`` from a raw HTTP error body."""
    try:
        parsed = json.loads(body)
    except (TypeError, json.JSONDecodeError):
        return ""
    if isinstance(parsed, dict):
        return _error_raw(parsed.get("error")) or _error_raw(parsed)
    return ""


def _combine_error_detail(message: str, raw: str) -> str:
    """Join a generic error message with the upstream raw reason."""
    message = (message or "").strip()
    raw = (raw or "").strip()
    if raw and raw not in message:
        combined = f"{message}: {raw}" if message else raw
    else:
        combined = message or raw
    return combined[:600]


def _stream_error(chunk: dict) -> tuple[int, str] | None:
    """Extract an error object delivered inside an otherwise-200 SSE stream."""
    if not isinstance(chunk, dict) or "error" not in chunk:
        return None
    error = chunk.get("error")
    if not error:
        return None
    if isinstance(error, dict):
        message = _combine_error_detail(
            str(error.get("message") or error.get("detail") or error or "Provider error"),
            _error_raw(error),
        )
        raw_status = error.get("status") or error.get("code") or error.get("type")
        status = 0
        if isinstance(raw_status, int):
            status = raw_status
        elif isinstance(raw_status, str) and raw_status.isdigit():
            status = int(raw_status)
        if status == 0:
            lowered = message.lower()
            if "429" in lowered or "rate limit" in lowered or "too many requests" in lowered:
                status = 429
            elif any(word in lowered for word in ("quota", "billing", "credit")):
                status = 402
        return status, message
    return 0, str(error or "Provider error")[:600]


def _error_detail(body: str) -> str:
    """Human-readable detail from a provider error body.

    Keeps ``error.metadata.raw`` (see :func:`_error_raw`) alongside
    ``error.message`` so a generic upstream message still surfaces the
    real reason, e.g. "Provider returned error: <Vertex validation text>".
    """
    try:
        parsed = json.loads(body)
    except (TypeError, json.JSONDecodeError):
        return body[:600]
    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            return _combine_error_detail(
                str(error.get("message") or error.get("detail") or error),
                _error_raw(error),
            )
        if error:
            return str(error)[:600]
        if parsed.get("detail"):
            detail = parsed["detail"]
            raw = _raw_from_body(body) if isinstance(detail, str) else ""
            return _combine_error_detail(str(detail), raw)
    return body[:600]


class StreamDelta(NamedTuple):
    """One decoded provider stream chunk.

    ``reasoning`` is the scalar reasoning text (first observed non-empty of
    ``reasoning_content`` / ``reasoning`` / ``reasoning_text``, in that order —
    the preference OpenCode's OpenAI Chat protocol uses) and
    ``reasoning_field`` names which field it arrived under, so replay can put
    it back under the same name. ``reasoning_details`` carries the structured
    fragments (OpenRouter ``reasoning.text`` / ``reasoning.summary`` /
    ``reasoning.encrypted`` and the bare Kimi ``summary`` / ``encrypted``
    dialect) exactly as received; encrypted/signed entries are opaque state
    that must be echoed verbatim, never interpreted.
    """

    text: str
    reasoning: str
    reasoning_field: str | None
    tool_calls: list[dict]
    finish_reason: str | None
    usage: dict | None
    reasoning_details: list[dict]
    # The upstream host OpenRouter actually served this chunk from (e.g.
    # ``google-vertex`` vs ``meta`` behind one slug), and the generation id.
    # Best-effort: direct providers omit both. Recorded per reasoning step
    # so replay gating can tell a host flip from a same-host continuation.
    upstream_provider: str = ""
    generation_id: str = ""


_REASONING_FIELDS = ("reasoning_content", "reasoning", "reasoning_text")
_KNOWN_DETAIL_TYPES = {
    "reasoning.text",
    "reasoning.summary",
    "reasoning.encrypted",
    "summary",
    "encrypted",
}
_MERGEABLE_DETAIL_TYPES = {"reasoning.text", "reasoning.summary", "summary"}


def _sanitize_reasoning_detail(detail: Any) -> dict | None:
    """Keep a reasoning detail only if it matches a known dialect shape.

    Unknown types and wrongly-typed known fields are dropped at the boundary
    (OpenCode's protocol decode does the same) rather than stored and echoed
    to a provider that would reject them. OpenRouter ``reasoning.*`` details
    keep every other field they arrived with — they must replay unmodified,
    ``index`` included.
    """
    if not isinstance(detail, dict):
        return None
    dtype = detail.get("type")
    if dtype not in _KNOWN_DETAIL_TYPES:
        return None

    def _str_field(name: str, *, required: bool = False) -> bool:
        value = detail.get(name)
        if value is None:
            return not required
        return isinstance(value, str)

    def _opt_str_field(name: str) -> bool:
        value = detail.get(name)
        return value is None or isinstance(value, str)

    if dtype == "reasoning.text":
        if not _str_field("text") or not _opt_str_field("signature") or not _opt_str_field("id"):
            return None
    elif dtype == "reasoning.summary":
        if not _str_field("summary") or not _opt_str_field("signature") or not _opt_str_field("id"):
            return None
    elif dtype == "reasoning.encrypted":
        if not _str_field("data", required=True) or not _opt_str_field("id"):
            return None
    elif dtype == "summary":
        if not _str_field("summary", required=True):
            return None
    elif dtype == "encrypted":
        if not _str_field("encrypted", required=True):
            return None
    index = detail.get("index")
    if index is not None and (isinstance(index, bool) or not isinstance(index, (int, float))):
        return None
    return dict(detail)


def sanitize_reasoning_details(details: Any) -> list[dict]:
    if not isinstance(details, list):
        return []
    return [clean for detail in details if (clean := _sanitize_reasoning_detail(detail)) is not None]


def _detail_conflicts(previous: dict, current: dict) -> bool:
    for key in ("id", "index", "format"):
        before, after = previous.get(key), current.get(key)
        if before is not None and after is not None and before != after:
            return True
    before_sig, after_sig = previous.get("signature"), current.get("signature")
    return bool(before_sig and after_sig and before_sig != after_sig)


def merge_reasoning_details(accumulated: list[dict], fragments: Any) -> list[dict]:
    """Fold streamed ``reasoning_details`` fragments into complete entries.

    Adapted from OpenCode's OpenAI Chat protocol (MIT): consecutive text /
    summary deltas of the same kind accumulate into one entry (a late
    ``signature``/``format`` from a later delta fills in the merged entry),
    encrypted entries are opaque and never merge, and a delta whose
    id/index/format/signature conflicts with the previous entry starts a new
    entry instead of corrupting it.
    """
    result = [dict(entry) for entry in accumulated]
    for detail in sanitize_reasoning_details(fragments):
        previous = result[-1] if result else None
        dtype = detail.get("type")
        if (
            previous is None
            or previous.get("type") != dtype
            or dtype not in _MERGEABLE_DETAIL_TYPES
            or _detail_conflicts(previous, detail)
        ):
            result.append(detail)
            continue
        merged = dict(previous)
        merged.update(detail)
        text_key = "summary" if dtype in ("reasoning.summary", "summary") else "text"
        merged[text_key] = f"{previous.get(text_key) or ''}{detail.get(text_key) or ''}"
        # First non-empty signature/format wins; a later delta may carry the
        # signature for text that streamed earlier.
        for key in ("signature", "format"):
            merged[key] = previous.get(key) or detail.get(key) or previous.get(key)
            if merged[key] is None:
                merged.pop(key, None)
        result[-1] = merged
    return result


def reasoning_detail_text(details: Any) -> str:
    """Readable text carried by reasoning details (for the UI / fallback)."""
    parts: list[str] = []
    for detail in sanitize_reasoning_details(details):
        dtype = detail.get("type")
        if dtype == "reasoning.text":
            parts.append(detail.get("text") or "")
        elif dtype in ("reasoning.summary", "summary"):
            parts.append(detail.get("summary") or "")
    return "".join(parts)


def is_deepseek_model(model_id: str | None) -> bool:
    return "deepseek" in (model_id or "").lower()


def is_opaque_detail(detail: Any) -> bool:
    """Whether a reasoning detail is host-scoped rather than portable.

    Encrypted entries and any entry carrying a signature can only be
    validated by the upstream host that produced them; replaying them to a
    sibling host behind the same OpenRouter slug (e.g. a Gemini thought
    signature -> Meta) draws a 400. Unsigned text/summary entries and the
    scalar reasoning field are portable — OpenRouter translates those
    dialects itself.
    """
    if not isinstance(detail, dict):
        return False
    if detail.get("type") in ("reasoning.encrypted", "encrypted"):
        return True
    signature = detail.get("signature")
    return isinstance(signature, str) and bool(signature.strip())


def model_family(model_id: str | None) -> str:
    """Normalize a model slug to its family for same-family replay checks.

    Drops a leading ``~`` (OpenRouter rolling alias), ``:variant`` suffixes,
    a trailing ``-latest``, and a trailing version component in the last
    segment: ``anthropic/claude-sonnet-4.6`` -> ``anthropic/claude-sonnet``,
    ``meta/muse-ember-1.1`` -> ``meta/muse-ember``.
    """
    slug = (model_id or "").strip().lstrip("~")
    slug = slug.split(":", 1)[0]
    if slug.endswith("-latest"):
        slug = slug[: -len("-latest")]
    head, sep, tail = slug.rpartition("/")
    # Drop a trailing numeric version: claude-sonnet-4.6 -> claude-sonnet,
    # gpt-5 -> gpt, muse-ember-1.1 -> muse-ember. Non-numeric suffixes
    # (-flash, -mini, -instruct) keep the tail distinct — conservative.
    tail = re.sub(r"-[0-9]+(?:\.[0-9]+)*$", "", tail)
    return f"{head}/{tail}" if sep else tail


def lower_reasoning_fields(
    record: dict | None,
    *,
    native: bool,
    deepseek_plain: bool = False,
    include_opaque: bool = True,
) -> dict[str, Any]:
    """Build the reasoning fields for one replayed assistant message.

    ``record`` is a stored reasoning step: scalar ``reasoning`` text, the
    ``reasoning_field`` it arrived under, and verbatim ``reasoning_details``.

    * ``native`` (same provider + model that produced it, or the live tool
      loop): replay details unmodified (bare Kimi-dialect entries lose their
      stream-only ``index``) alongside the scalar text under its observed
      field — or ``reasoning_content`` when only bare details carried text.
    * ``deepseek_plain`` (target is a DeepSeek model, origin was another
      model): reconstruct ``reasoning_content`` from the readable text
      (LibreChat's DeepSeek replay), with no opaque details.
    * otherwise: no reasoning fields; the caller falls back to a labelled
      plaintext digest in the content.

    ``include_opaque=False`` (portable replay to a sibling OpenRouter host)
    drops encrypted/signature-bearing details but keeps the scalar text and
    unsigned details.
    """
    if not record:
        return {}
    text = str(record.get("reasoning") or "")
    details = sanitize_reasoning_details(record.get("reasoning_details"))
    if not text and not details:
        return {}
    if deepseek_plain and not native:
        return {"reasoning_content": text} if text else {}
    if not native:
        return {}
    fields: dict[str, Any] = {}
    if details:
        lowered: list[dict] = []
        for detail in details:
            if not include_opaque and is_opaque_detail(detail):
                continue
            entry = dict(detail)
            if entry.get("type") in ("summary", "encrypted"):
                entry.pop("index", None)
            lowered.append(entry)
        if lowered:
            fields["reasoning_details"] = lowered
    field = record.get("reasoning_field")
    if field not in _REASONING_FIELDS:
        field = "reasoning_content" if text else None
    if field and text:
        fields[field] = text
    return fields


def extract_delta(chunk: dict) -> StreamDelta:
    """Decode one OpenAI-compatible streaming chunk into a :class:`StreamDelta`."""
    upstream = chunk.get("provider")
    upstream = upstream.strip() if isinstance(upstream, str) else ""
    generation = chunk.get("id")
    generation = generation.strip() if isinstance(generation, str) else ""
    choices = chunk.get("choices") or []
    if not choices:
        return StreamDelta(
            "", "", None, [], None, chunk.get("usage"), [], upstream, generation
        )
    choice = choices[0] or {}
    delta = choice.get("delta") or {}
    text = delta.get("content") or ""
    if isinstance(text, list):
        text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
    reasoning = ""
    reasoning_field: str | None = None
    for field in _REASONING_FIELDS:
        value = delta.get(field)
        if isinstance(value, str) and value:
            reasoning = value
            reasoning_field = field
            break
    tool_calls = delta.get("tool_calls") or []
    return StreamDelta(
        text,
        reasoning,
        reasoning_field,
        tool_calls,
        choice.get("finish_reason"),
        chunk.get("usage"),
        sanitize_reasoning_details(delta.get("reasoning_details")),
        upstream,
        generation,
    )
