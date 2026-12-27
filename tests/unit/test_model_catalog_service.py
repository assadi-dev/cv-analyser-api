"""
Unit tests for the provider model catalog.

The network is replaced by httpx.MockTransport, so each test checks both what
is sent to the provider (URL, auth header, pagination) and how its answer is
turned into a model list.
"""

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from app.core.config import settings
from app.core.exceptions import AIProviderError, BadRequestError
from app.models.preference import Preference
from app.services import model_catalog_service
from app.services.model_catalog_service import ModelCatalogService
from app.services.provider_service import ProviderService


def service_replying(handler: Callable[[httpx.Request], httpx.Response]) -> ModelCatalogService:
    return ModelCatalogService(transport=httpx.MockTransport(handler))


def json_reply(body: Any, status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(status, json=body)


def preferences(**fields: Any) -> Preference:
    """A stand-in for the ORM row — resolve_credentials only reads attributes."""
    defaults = {"ai_provider": "openai", "ai_api_key_encrypted": None, "ai_base_url": None}
    return cast(Preference, SimpleNamespace(**{**defaults, **fields}))


# ---------------------------------------------------------------------------
# Per-provider requests and parsing
# ---------------------------------------------------------------------------

async def test_openai_keeps_chat_models_only_and_sends_the_key():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        ids = ["gpt-4o", "text-embedding-3-small", "whisper-1", "tts-1", "dall-e-3",
               "gpt-4o-realtime-preview", "gpt-3.5-turbo-instruct", "o3-mini", "gpt-4o-mini"]
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    models = await service_replying(handler).list_models("openai", api_key="sk-test")

    assert models == ["gpt-4o", "gpt-4o-mini", "o3-mini"]
    assert str(seen[0].url) == "https://api.openai.com/v1/models"
    assert seen[0].headers["authorization"] == "Bearer sk-test"


async def test_anthropic_follows_pagination_and_uses_its_own_auth_headers():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "after_id" not in request.url.params:
            return httpx.Response(200, json={
                "data": [{"id": "claude-opus-5"}, {"id": "claude-3-haiku"}],
                "has_more": True,
                "last_id": "claude-3-haiku",
            })
        return httpx.Response(200, json={
            "data": [{"id": "claude-fable-5-1"}], "has_more": False, "last_id": "claude-fable-5-1",
        })

    models = await service_replying(handler).list_models("anthropic", api_key="sk-ant")

    assert models == ["claude-3-haiku", "claude-fable-5-1", "claude-opus-5"]
    assert len(seen) == 2
    assert seen[0].url.params["limit"] == "1000"
    assert seen[1].url.params["after_id"] == "claude-3-haiku"
    assert seen[0].headers["x-api-key"] == "sk-ant"
    assert seen[0].headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in seen[0].headers


async def test_anthropic_stops_when_the_cursor_never_ends():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json={"data": [{"id": f"m-{calls}"}], "has_more": True, "last_id": f"m-{calls}"}
        )

    models = await service_replying(handler).list_models("anthropic", api_key="sk-ant")

    assert calls == 5
    assert len(models) == 5


async def test_groq_drops_speech_guard_and_inactive_models():
    body = {"data": [
        {"id": "llama-3.3-70b-versatile", "active": True},
        {"id": "whisper-large-v3", "active": True},
        {"id": "meta-llama/llama-guard-4-12b", "active": True},
        {"id": "old-model", "active": False},
    ]}

    models = await service_replying(json_reply(body)).list_models("groq", api_key="gsk")

    assert models == ["llama-3.3-70b-versatile"]


async def test_mistral_trusts_the_chat_capability_flag():
    body = {"data": [
        {"id": "mistral-large-latest", "capabilities": {"completion_chat": True}},
        {"id": "mistral-embed", "capabilities": {"completion_chat": False}},
        {"id": "mistral-ocr-latest", "capabilities": {"completion_chat": False}},
    ]}

    models = await service_replying(json_reply(body)).list_models("mistral", api_key="key")

    assert models == ["mistral-large-latest"]


async def test_openrouter_needs_no_key_and_keeps_text_only_models():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [
            {"id": "meta-llama/llama-3.3-70b-instruct",
             "architecture": {"output_modalities": ["text"]}},
            {"id": "google/image-maker",
             "architecture": {"output_modalities": ["image", "text"]}},
        ]})

    models = await service_replying(handler).list_models("openrouter")

    assert models == ["meta-llama/llama-3.3-70b-instruct"]
    assert "authorization" not in seen[0].headers


async def test_ollama_lists_local_tags_and_skips_embedding_models():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"models": [
            {"name": "gemma4:latest"}, {"name": "nomic-embed-text:latest"}, {"name": "llama3.2:1b"},
        ]})

    models = await service_replying(handler).list_models("ollama", base_url="http://localhost:11434/")

    assert models == ["gemma4:latest", "llama3.2:1b"]
    assert str(seen[0].url) == "http://localhost:11434/api/tags"
    assert "authorization" not in seen[0].headers


async def test_ollama_cloud_key_is_sent_as_bearer():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"models": [{"name": "gpt-oss:120b"}]})

    await service_replying(handler).list_models("ollama", api_key="cloud-key", base_url="https://ollama.com")

    assert seen[0].headers["authorization"] == "Bearer cloud-key"


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("provider", ["openai", "anthropic", "groq", "mistral"])
async def test_a_missing_key_is_rejected_before_any_request(provider):
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("no request should be sent without a key")

    with pytest.raises(BadRequestError):
        await service_replying(handler).list_models(provider)


@pytest.mark.parametrize("url", ["", "localhost:11434", "ftp://host", "http://"])
async def test_an_invalid_ollama_url_is_rejected(url):
    with pytest.raises(BadRequestError):
        await service_replying(json_reply({"models": []})).list_models("ollama", base_url=url)


@pytest.mark.parametrize("status", [401, 403])
async def test_a_rejected_key_is_a_bad_gateway_never_a_401(status):
    # A 401 from here would make the web client think the *user's session* expired
    # and bounce them to the login page — it must stay a provider error.
    with pytest.raises(AIProviderError) as exc_info:
        await service_replying(json_reply({"error": "nope"}, status)).list_models(
            "openai", api_key="bad"
        )

    assert exc_info.value.status_code == 502
    assert "rejected the API key" in exc_info.value.detail


async def test_rate_limit_and_server_errors_are_explained():
    with pytest.raises(AIProviderError, match="rate limit"):
        await service_replying(json_reply({}, 429)).list_models("groq", api_key="k")
    with pytest.raises(AIProviderError, match="HTTP 500"):
        await service_replying(json_reply({}, 500)).list_models("groq", api_key="k")


async def test_an_unreachable_provider_is_an_ai_provider_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(AIProviderError, match="Cannot reach Ollama"):
        await service_replying(handler).list_models("ollama", base_url="http://localhost:11434")


async def test_a_timeout_is_an_ai_provider_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(AIProviderError, match="did not answer in time"):
        await service_replying(handler).list_models("openai", api_key="k")


@pytest.mark.parametrize("body", [{"unexpected": []}, ["not", "an", "object"], {"data": "nope"}])
async def test_an_unexpected_payload_is_an_ai_provider_error(body):
    with pytest.raises(AIProviderError, match="unreadable"):
        await service_replying(json_reply(body)).list_models("openai", api_key="k")


async def test_a_non_json_answer_is_an_ai_provider_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>maintenance</html>")

    with pytest.raises(AIProviderError, match="unreadable"):
        await service_replying(handler).list_models("openai", api_key="k")


async def test_the_api_key_never_appears_in_an_error_message():
    with pytest.raises(AIProviderError) as exc_info:
        await service_replying(json_reply({}, 401)).list_models("openai", api_key="sk-super-secret")

    assert "sk-super-secret" not in exc_info.value.detail


# ---------------------------------------------------------------------------
# Which credentials are used
# ---------------------------------------------------------------------------

def test_what_was_typed_in_the_form_wins_over_the_saved_key():
    saved = preferences(ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-saved"))

    api_key, _ = ModelCatalogService.resolve_credentials("openai", saved, "  sk-typed  ", None)

    assert api_key == "sk-typed"


def test_the_saved_key_is_used_when_nothing_was_typed():
    saved = preferences(ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-saved"))

    api_key, _ = ModelCatalogService.resolve_credentials("openai", saved, None, None)

    assert api_key == "sk-saved"


def test_another_providers_saved_key_is_never_reused():
    saved = preferences(
        ai_provider="openai", ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-openai")
    )

    api_key, _ = ModelCatalogService.resolve_credentials("anthropic", saved, None, None)

    assert api_key == ""


def test_an_unreadable_saved_key_asks_the_user_to_enter_it_again():
    saved = preferences(ai_api_key_encrypted="not-a-fernet-token")

    with pytest.raises(BadRequestError, match="enter it again"):
        ModelCatalogService.resolve_credentials("openai", saved, None, None)


def test_no_saved_preferences_at_all_is_fine():
    assert ModelCatalogService.resolve_credentials("groq", None, None, None) == ("", "")


def test_ollama_url_falls_back_from_form_to_saved_to_default():
    saved = preferences(ai_provider="ollama", ai_base_url="http://saved:11434")

    def base_url(prefs, draft):
        return ModelCatalogService.resolve_credentials("ollama", prefs, None, draft)[1]

    assert base_url(saved, "http://typed:11434") == "http://typed:11434"
    assert base_url(saved, None) == "http://saved:11434"
    assert base_url(None, None) == settings.default_ai_base_url


def test_the_base_url_is_ignored_for_providers_other_than_ollama():
    assert ModelCatalogService.resolve_credentials("openai", None, "k", "http://evil.test")[1] == ""


# ---------------------------------------------------------------------------
# Context window
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh_context_cache():
    """The window cache is module-wide: one test's answer must not feed the next."""
    model_catalog_service._context_cache.clear()
    yield
    model_catalog_service._context_cache.clear()


async def test_openrouter_reads_context_length_from_the_public_catalog():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [
            {"id": "meta-llama/llama-3.3-70b-instruct", "context_length": 131072},
            {"id": "qwen/qwen3-32b", "context_length": 40960},
        ]})

    window = await service_replying(handler).context_window("openrouter", "qwen/qwen3-32b")

    assert window == 40960
    assert str(seen[0].url) == "https://openrouter.ai/api/v1/models"
    assert "authorization" not in seen[0].headers  # public catalog: no key, none sent


async def test_groq_reads_context_window():
    body = {"data": [{"id": "llama-3.3-70b-versatile", "context_window": 131072}]}

    window = await service_replying(json_reply(body)).context_window(
        "groq", "llama-3.3-70b-versatile", api_key="gsk-test"
    )

    assert window == 131072


async def test_mistral_reads_max_context_length_and_matches_an_alias():
    body = {"data": [{
        "id": "mistral-small-2603", "aliases": ["mistral-small-latest"],
        "max_context_length": 262144,
    }]}

    window = await service_replying(json_reply(body)).context_window(
        "mistral", "mistral-small-latest", api_key="k"
    )

    assert window == 262144


async def test_anthropic_asks_about_that_one_model_and_reads_max_input_tokens():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "claude-sonnet-4-5", "max_input_tokens": 200000})

    window = await service_replying(handler).context_window(
        "anthropic", "claude-sonnet-4-5", api_key="sk-ant"
    )

    assert window == 200000
    assert str(seen[0].url) == "https://api.anthropic.com/v1/models/claude-sonnet-4-5"
    assert seen[0].headers["x-api-key"] == "sk-ant"


async def test_ollama_posts_the_model_to_api_show_and_reads_the_architecture_maximum():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={
            "parameters": "temperature 1\ntop_k 64",
            "model_info": {"general.architecture": "gemma4", "gemma4.context_length": 131072},
        })

    window = await service_replying(handler).context_window(
        "ollama", "gemma4:e4b", base_url="http://ollama.lan:11434/"
    )

    assert window == 131072
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "http://ollama.lan:11434/api/show"
    assert json.loads(seen[0].content) == {"model": "gemma4:e4b"}


async def test_ollama_prefers_the_num_ctx_the_modelfile_sets():
    # The server loads the model with that value, whatever the architecture allows.
    body = {
        "parameters": "min_p 0\nnum_ctx                        16384\ntemperature 1",
        "model_info": {"qwen35.context_length": 262144},
    }

    window = await service_replying(json_reply(body)).context_window(
        "ollama", "bonsai:16k", base_url="http://x:11434"
    )

    assert window == 16384


async def test_openai_publishes_no_size_so_it_is_never_asked():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made for OpenAI")

    assert await service_replying(handler).context_window("openai", "gpt-4o", api_key="k") is None


@pytest.mark.parametrize("provider", ["anthropic", "groq", "mistral"])
async def test_a_provider_that_needs_a_key_is_not_asked_without_one(provider):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made without a key")

    assert await service_replying(handler).context_window(provider, "some-model") is None


@pytest.mark.parametrize("status", [401, 404, 429, 500])
async def test_a_provider_error_means_unknown_not_a_crash(status):
    window = await service_replying(json_reply({"error": "no"}, status)).context_window(
        "groq", "llama-3.3-70b-versatile", api_key="k"
    )

    assert window is None


async def test_an_unreachable_provider_means_unknown_not_a_crash():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert await service_replying(handler).context_window(
        "ollama", "gemma4:e4b", base_url="http://x:11434"
    ) is None


async def test_a_model_the_catalog_does_not_list_is_unknown():
    body = {"data": [{"id": "other-model", "context_window": 8192}]}

    assert await service_replying(json_reply(body)).context_window(
        "groq", "missing-model", api_key="k"
    ) is None


@pytest.mark.parametrize("value", [0, -5, "131072", True, None, 1.5])
async def test_a_value_that_is_not_a_token_count_is_unknown(value):
    body = {"data": [{"id": "m", "context_window": value}]}

    assert await service_replying(json_reply(body)).context_window("groq", "m", api_key="k") is None


async def test_an_invalid_ollama_url_is_unknown_without_a_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made for a bad URL")

    assert await service_replying(handler).context_window(
        "ollama", "gemma4:e4b", base_url="ftp://nope"
    ) is None


async def test_an_answer_is_cached_so_reopening_the_screen_asks_nobody():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"data": [{"id": "m", "context_window": 8192}]})

    service = service_replying(handler)
    assert await service.context_window("groq", "m", api_key="k") == 8192
    assert await service.context_window("groq", "m", api_key="k") == 8192

    assert calls == 1


async def test_a_failure_is_not_cached_so_the_next_try_asks_again():
    replies = [
        httpx.Response(500),
        httpx.Response(200, json={"data": [{"id": "m", "context_window": 8192}]}),
    ]

    service = service_replying(lambda request: replies.pop(0))

    assert await service.context_window("groq", "m", api_key="k") is None
    assert await service.context_window("groq", "m", api_key="k") == 8192


async def test_ollama_answers_are_cached_per_server():
    # The same model name on two servers can run with two different windows.
    windows = {"http://a:11434": 4096, "http://b:11434": 32768}

    def handler(request: httpx.Request) -> httpx.Response:
        base = f"{request.url.scheme}://{request.url.host}:{request.url.port}"
        return httpx.Response(200, json={"parameters": f"num_ctx {windows[base]}"})

    service = service_replying(handler)

    assert await service.context_window("ollama", "m", base_url="http://a:11434") == 4096
    assert await service.context_window("ollama", "m", base_url="http://b:11434") == 32768


# ---------------------------------------------------------------------------
# Custom service
# ---------------------------------------------------------------------------

async def test_a_custom_service_lists_the_models_it_announces():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"data": [{"id": "qwen3-32b"}, {"id": "bge-embed"}]})

    models = await service_replying(handler).list_models("custom", base_url="https://llm.example.com/v1/")

    assert models == ["bge-embed", "qwen3-32b"]
    assert seen == [("https://llm.example.com/v1/models", None)]


async def test_a_custom_service_needs_an_https_address():
    with pytest.raises(BadRequestError):
        await service_replying(json_reply({"data": []})).list_models("custom", base_url="http://llm.example.com")


@pytest.mark.parametrize("provider", ["custom", "ollama"])
def test_a_saved_key_never_follows_the_user_to_another_address(provider):
    saved = preferences(
        ai_provider=provider,
        ai_base_url="https://saved.example.com/v1",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("sk-saved"),
    )

    def key(url):
        return ModelCatalogService.resolve_credentials(provider, saved, None, url)[0]

    assert key(None) == "sk-saved"
    assert key("https://saved.example.com/v1/") == "sk-saved"
    assert key("https://other.example.com/v1") == ""


async def test_the_context_window_of_a_custom_service_is_not_known():
    assert await service_replying(json_reply({})).context_window("custom", "m", base_url="https://x.test") is None
