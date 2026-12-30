"""
Model catalog service — asks each AI provider which models it currently offers.

Supports: OpenAI, Anthropic, Groq, Mistral, OpenRouter, Ollama, and any custom
service whose API is compatible with OpenAI's.

The lists are fetched live so the settings page never goes stale when a provider
ships or retires a model. Chat-capable models only: providers also list
embeddings, speech and moderation models, which are useless as `ai_model`.

The same catalogs also say how large a model's context window is, for the
providers that publish it (see `ModelCatalogService.context_window`).
"""

import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from cryptography.fernet import InvalidToken

from app.core.config import settings
from app.core.endpoint_guard import (
    ensure_endpoint_allowed,
    guarded_transport,
    normalize_custom_endpoint,
)
from app.core.exceptions import AIProviderError, BadRequestError
from app.core.logging import get_logger
from app.models.preference import Preference
from app.schemas.user import AIProvider
from app.services.provider_service import ProviderService

logger = get_logger(__name__)

_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

_PROVIDER_LABELS: dict[str, str] = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "groq": "Groq",
    "mistral": "Mistral",
    "openrouter": "OpenRouter",
    "ollama": "Ollama",
    "custom": "The custom service",
}

# The two whose address is typed by the user.
_WITH_ADDRESS: frozenset[str] = frozenset({"ollama", "custom"})

# These endpoints refuse anonymous calls. OpenRouter's catalog is public, and a
# local Ollama server has no key at all.
_KEY_REQUIRED: frozenset[str] = frozenset({"openai", "anthropic", "groq", "mistral"})

_OPENAI_URL = "https://api.openai.com/v1/models"
_ANTHROPIC_URL = "https://api.anthropic.com/v1/models"
_ANTHROPIC_VERSION = "2023-06-01"
_GROQ_URL = "https://api.groq.com/openai/v1/models"
_MISTRAL_URL = "https://api.mistral.ai/v1/models"
_OPENROUTER_URL = "https://openrouter.ai/api/v1/models"

# Anthropic paginates (20 per page by default) — ask for the maximum page size,
# and cap the number of pages so a cursor that never ends cannot loop forever.
_ANTHROPIC_PAGE_SIZE = 1000
_ANTHROPIC_MAX_PAGES = 5

# OpenAI lists everything under one endpoint with no capability flag, so chat
# models are picked by name. Free text stays possible in the UI for anything
# this heuristic misses.
_OPENAI_CHAT_PREFIXES = ("gpt-", "chatgpt-", "o1", "o3", "o4", "o5")
_OPENAI_NON_CHAT = (
    "audio", "realtime", "transcribe", "tts", "image", "embedding",
    "moderation", "instruct", "codex", "search",
)
_GROQ_NON_CHAT = ("whisper", "tts", "guard", "orpheus")
_MISTRAL_NON_CHAT = ("embed", "moderation", "ocr")
_OLLAMA_NON_CHAT = ("embed",)


# ---------------------------------------------------------------------------
# Response parsers — pure functions, one per provider payload shape
# ---------------------------------------------------------------------------

def _items(payload: Any, key: str, provider: str) -> list[dict[str, Any]]:
    """Returns the list of model objects under `key`, or fails on an unexpected shape."""
    items = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise AIProviderError(
            provider=provider,
            detail=f"{_PROVIDER_LABELS[provider]} returned an unreadable response",
        )
    return [item for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)]


def _has_none_of(model_id: str, fragments: tuple[str, ...]) -> bool:
    lowered = model_id.lower()
    return not any(fragment in lowered for fragment in fragments)


def parse_openai_models(payload: Any) -> list[str]:
    return [
        item["id"]
        for item in _items(payload, "data", "openai")
        if item["id"].startswith(_OPENAI_CHAT_PREFIXES)
        and _has_none_of(item["id"], _OPENAI_NON_CHAT)
    ]


def parse_groq_models(payload: Any) -> list[str]:
    return [
        item["id"]
        for item in _items(payload, "data", "groq")
        if item.get("active") is not False and _has_none_of(item["id"], _GROQ_NON_CHAT)
    ]


def parse_mistral_models(payload: Any) -> list[str]:
    ids: list[str] = []
    for item in _items(payload, "data", "mistral"):
        capabilities = item.get("capabilities")
        if isinstance(capabilities, dict):
            # Mistral says outright whether a model can chat.
            if capabilities.get("completion_chat"):
                ids.append(item["id"])
        elif _has_none_of(item["id"], _MISTRAL_NON_CHAT):
            ids.append(item["id"])
    return ids


def parse_openrouter_models(payload: Any) -> list[str]:
    ids: list[str] = []
    for item in _items(payload, "data", "openrouter"):
        architecture = item.get("architecture")
        output = architecture.get("output_modalities") if isinstance(architecture, dict) else None
        # Image/audio generators list "text" next to their real output — keep text-only.
        if output is None or output == ["text"]:
            ids.append(item["id"])
    return ids


def parse_custom_models(payload: Any) -> list[str]:
    # Nothing says what these models do, so all of them are listed.
    return [item["id"] for item in _items(payload, "data", "custom")]


def parse_ollama_models(payload: Any) -> list[str]:
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise AIProviderError(provider="ollama", detail="Ollama returned an unreadable response")
    names = [m.get("name") or m.get("model") for m in models if isinstance(m, dict)]
    return [
        name for name in names
        if isinstance(name, str) and _has_none_of(name, _OLLAMA_NON_CHAT)
    ]


# ---------------------------------------------------------------------------
# Context window — one parser per provider payload shape
# ---------------------------------------------------------------------------
#
# Where each provider says it:
#   anthropic   GET /v1/models/{id}      -> max_input_tokens
#   groq        GET /openai/v1/models    -> context_window       (per model)
#   mistral     GET /v1/models           -> max_context_length   (per model)
#   openrouter  GET /api/v1/models       -> context_length       (per model)
#   ollama      POST /api/show           -> num_ctx (Modelfile) or <arch>.context_length
#   openai      says nothing: /v1/models has no size field, so it stays unknown.

_OLLAMA_NUM_CTX = re.compile(r"^\s*num_ctx\s+(\d+)\s*$", re.MULTILINE)

# Window sizes change rarely, and the answer costs one request to a provider.
_CONTEXT_TTL_SECONDS = 3600.0
_context_cache: dict[tuple[str, str, str], tuple[float, int]] = {}


def _positive_int(value: Any) -> int | None:
    """`value` when it is a real token count — not a bool, not zero, not a string."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _entry_for(payload: Any, provider: str, model: str) -> dict[str, Any] | None:
    """The catalog entry for `model`, matched on its id or one of its aliases."""
    for item in _items(payload, "data", provider):
        aliases = item.get("aliases")
        if item["id"] == model or (isinstance(aliases, list) and model in aliases):
            return item
    return None


def _field_of_entry(provider: str, field: str) -> Callable[[Any, str], int | None]:
    def parse(payload: Any, model: str) -> int | None:
        entry = _entry_for(payload, provider, model)
        return _positive_int(entry.get(field)) if entry else None

    return parse


parse_groq_context = _field_of_entry("groq", "context_window")
parse_mistral_context = _field_of_entry("mistral", "max_context_length")
parse_openrouter_context = _field_of_entry("openrouter", "context_length")


def parse_anthropic_context(payload: Any) -> int | None:
    """Anthropic answers about one model, not a list."""
    return _positive_int(payload.get("max_input_tokens")) if isinstance(payload, dict) else None


def parse_ollama_context(payload: Any) -> int | None:
    """
    What a local model runs with.

    A `num_ctx` in the Modelfile is what the server loads the model with, so it
    wins; otherwise the architecture's maximum from `model_info`.
    """
    if not isinstance(payload, dict):
        return None

    parameters = payload.get("parameters")
    if isinstance(parameters, str):
        match = _OLLAMA_NUM_CTX.search(parameters)
        if match:
            return _positive_int(int(match.group(1)))

    model_info = payload.get("model_info")
    if isinstance(model_info, dict):
        for key, value in model_info.items():
            if key.endswith(".context_length"):
                return _positive_int(value)
    return None


_CONTEXT_PARSERS: dict[str, Callable[[Any, str], int | None]] = {
    "groq": parse_groq_context,
    "mistral": parse_mistral_context,
    "openrouter": parse_openrouter_context,
}


# Providers that answer a single GET with a bearer token: where to ask, and how to read the answer.
_BEARER_CATALOGS: dict[str, tuple[str, Callable[[Any], list[str]]]] = {
    "openai": (_OPENAI_URL, parse_openai_models),
    "groq": (_GROQ_URL, parse_groq_models),
    "mistral": (_MISTRAL_URL, parse_mistral_models),
    "openrouter": (_OPENROUTER_URL, parse_openrouter_models),
}


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class ModelCatalogService:
    """Lists the models a provider exposes to a given set of credentials."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # Only tests pass a transport (httpx.MockTransport) — production uses the real network.
        self._transport = transport

    def _transport_for(self, provider: AIProvider) -> httpx.AsyncBaseTransport | None:
        """An address typed by the user goes through the guard, the others are ours."""
        if self._transport is not None or provider not in _WITH_ADDRESS:
            return self._transport
        return guarded_transport()

    @staticmethod
    def resolve_credentials(
        provider: AIProvider,
        preferences: Preference | None,
        draft_api_key: str | None,
        draft_base_url: str | None,
    ) -> tuple[str, str]:
        """
        Picks the API key and base URL to query with.

        What the user just typed in the form wins — it is not saved yet, so the
        page could not list models for a freshly selected provider otherwise.
        Otherwise the saved settings are used, but only when they belong to the
        requested provider: another provider's key is useless here.

        Returns:
            (api_key, base_url) — base_url is only meaningful for Ollama and a custom service.

        Raises:
            BadRequestError: the stored key can no longer be decrypted.
        """
        saved = preferences
        if saved is not None and saved.ai_provider != provider:
            saved = None

        # A saved key only ever goes to the address it was saved with.
        typed_url = (draft_base_url or "").strip().rstrip("/")
        saved_url = ((saved.ai_base_url if saved is not None else None) or "").strip().rstrip("/")
        moved = provider in _WITH_ADDRESS and typed_url not in ("", saved_url)

        api_key = (draft_api_key or "").strip()
        if not api_key and not moved and saved is not None and saved.ai_api_key_encrypted:
            try:
                api_key = ProviderService.decrypt_api_key(saved.ai_api_key_encrypted)
            except InvalidToken as exc:
                raise BadRequestError(
                    "The saved API key can no longer be read — enter it again."
                ) from exc

        base_url = ""
        if provider == "ollama":
            base_url = typed_url or saved_url or settings.default_ai_base_url
        elif provider == "custom":
            base_url = typed_url or saved_url
        return api_key, base_url

    async def list_models(
        self,
        provider: AIProvider,
        api_key: str = "",
        base_url: str = "",
    ) -> list[str]:
        """
        Fetches the chat models `provider` offers, sorted alphabetically.

        Raises:
            BadRequestError: a required API key or a valid URL is missing, or the URL is refused.
            AIProviderError: the provider is unreachable, rejects the key, or answers nonsense.
        """
        if provider in _KEY_REQUIRED and not api_key:
            raise BadRequestError(
                f"An API key is required to list {_PROVIDER_LABELS[provider]} models"
            )

        ollama_url = self._validated_ollama_url(base_url) if provider == "ollama" else ""
        custom_url = normalize_custom_endpoint(base_url) if provider == "custom" else ""
        await ensure_endpoint_allowed(ollama_url or custom_url)

        async with httpx.AsyncClient(
            timeout=_TIMEOUT, transport=self._transport_for(provider)
        ) as client:
            if provider == "anthropic":
                ids = await self._list_anthropic(client, api_key)
            elif provider == "ollama":
                # A bearer token is only needed for Ollama Cloud; a local server ignores it.
                payload = await self._get_json(
                    client, provider, f"{ollama_url}/api/tags", headers=_bearer(api_key)
                )
                ids = parse_ollama_models(payload)
            elif provider == "custom":
                payload = await self._get_json(
                    client, provider, f"{custom_url}/models", headers=_bearer(api_key)
                )
                ids = parse_custom_models(payload)
            else:
                url, parse = _BEARER_CATALOGS[provider]
                payload = await self._get_json(client, provider, url, headers=_bearer(api_key))
                ids = parse(payload)

        models = sorted(set(ids), key=str.lower)
        logger.info(
            "Provider models listed",
            extra={"provider": provider, "count": len(models)},
        )
        return models

    async def context_window(
        self,
        provider: AIProvider,
        model: str,
        api_key: str = "",
        base_url: str = "",
    ) -> int | None:
        """
        The context window of `model`, in tokens, or None when it is not known.

        Never raises: this only decorates a screen, and a provider that is down,
        rejects the key or does not publish a size must not break it. "Not
        known" and "could not be asked" both come back as None; only a real
        answer is cached.
        """
        cache_key = (provider, model, base_url if provider == "ollama" else "")
        cached = _context_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < _CONTEXT_TTL_SECONDS:
            return cached[1]

        try:
            window = await self._fetch_context_window(provider, model, api_key, base_url)
        except (AIProviderError, BadRequestError) as exc:
            logger.info(
                "Context window not available",
                extra={"provider": provider, "model": model, "reason": str(exc)},
            )
            return None

        if window is not None:
            _context_cache[cache_key] = (time.monotonic(), window)
        return window

    async def _fetch_context_window(
        self, provider: AIProvider, model: str, api_key: str, base_url: str
    ) -> int | None:
        # Neither says how large its models are.
        if provider in ("openai", "custom"):
            return None
        if provider in _KEY_REQUIRED and not api_key:
            return None

        # Checked before the client opens: a bad URL needs no connection.
        ollama_url = self._validated_ollama_url(base_url) if provider == "ollama" else ""

        async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as client:
            if provider == "anthropic":
                payload = await self._get_json(
                    client,
                    provider,
                    f"{_ANTHROPIC_URL}/{quote(model, safe='')}",
                    headers=_anthropic_headers(api_key),
                )
                return parse_anthropic_context(payload)

            if provider == "ollama":
                payload = await self._get_json(
                    client,
                    provider,
                    f"{ollama_url}/api/show",
                    headers=_bearer(api_key),
                    json_body={"model": model},
                )
                return parse_ollama_context(payload)

            url, _ = _BEARER_CATALOGS[provider]
            payload = await self._get_json(client, provider, url, headers=_bearer(api_key))
            return _CONTEXT_PARSERS[provider](payload, model)

    async def _list_anthropic(self, client: httpx.AsyncClient, api_key: str) -> list[str]:
        headers = _anthropic_headers(api_key)
        ids: list[str] = []
        after_id: str | None = None

        for _ in range(_ANTHROPIC_MAX_PAGES):
            params: dict[str, Any] = {"limit": _ANTHROPIC_PAGE_SIZE}
            if after_id:
                params["after_id"] = after_id

            payload = await self._get_json(
                client, "anthropic", _ANTHROPIC_URL, headers=headers, params=params
            )
            ids.extend(item["id"] for item in _items(payload, "data", "anthropic"))

            last_id = payload.get("last_id")
            if not payload.get("has_more") or not isinstance(last_id, str):
                break
            after_id = last_id

        return ids

    @staticmethod
    def _validated_ollama_url(raw: str) -> str:
        parsed = urlparse(raw.strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise BadRequestError("The Ollama server URL must start with http:// or https://")
        return raw.strip().rstrip("/")

    @staticmethod
    async def _get_json(
        client: httpx.AsyncClient,
        provider: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        """
        GETs `url` — POSTs `json_body` when one is given — and returns the decoded
        JSON, mapping every failure to AIProviderError.
        """
        label = _PROVIDER_LABELS[provider]
        try:
            if json_body is None:
                response = await client.get(url, headers=headers, params=params)
            else:
                response = await client.post(url, headers=headers, json=json_body)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                detail = f"{label} rejected the API key"
            elif status == 429:
                detail = f"{label} rate limit reached — try again shortly"
            else:
                detail = f"{label} returned HTTP {status}"
            raise AIProviderError(provider=provider, detail=detail) from exc
        except httpx.TimeoutException as exc:
            raise AIProviderError(
                provider=provider, detail=f"{label} did not answer in time"
            ) from exc
        except httpx.HTTPError as exc:
            hint = (
                " — check the URL and that the server is running" if provider in _WITH_ADDRESS else ""
            )
            raise AIProviderError(provider=provider, detail=f"Cannot reach {label}{hint}") from exc
        except ValueError as exc:
            raise AIProviderError(
                provider=provider, detail=f"{label} returned an unreadable response"
            ) from exc


def _anthropic_headers(api_key: str) -> dict[str, str]:
    return {"x-api-key": api_key, "anthropic-version": _ANTHROPIC_VERSION}


def _bearer(api_key: str) -> dict[str, str]:
    """Authorization header, or none at all when there is no key."""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}
