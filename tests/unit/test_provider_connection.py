"""Testing AI settings before they are saved, and what a failure is called."""

import httpx
import pytest
from pydantic import ValidationError

from app.api.v1 import preferences as router
from app.core.config import settings
from app.core.endpoint_guard import EndpointRefusedError
from app.schemas.user import AIProviderUpdate
from app.services import provider_service
from app.services.provider_service import ProviderService, provider_error_code


class Llm:
    def __init__(self, error: Exception | None = None):
        self.error = error

    async def ainvoke(self, _prompt):
        if self.error:
            raise self.error
        return "OK"


@pytest.fixture
def llm_calls(monkeypatch):
    calls: list[tuple] = []

    def get_llm(provider, model, api_key, base_url=""):
        calls.append((provider, model, api_key, base_url))
        return Llm()

    monkeypatch.setattr(ProviderService, "get_llm", staticmethod(get_llm))
    return calls


def status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://llm.example.com")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(status, request=request))


def caused_by(cause: Exception) -> Exception:
    error = RuntimeError("wrapped by an SDK")
    error.__cause__ = cause
    return error


@pytest.mark.parametrize("error, code", [
    (status_error(401), "key_rejected"),
    (status_error(403), "key_rejected"),
    (status_error(404), "model_not_found"),
    (status_error(429), "rate_limited"),
    (status_error(500), "failed"),
    (caused_by(httpx.ConnectError("refused")), "unreachable"),
    (ConnectionError("Failed to connect to Ollama"), "unreachable"),
    (caused_by(httpx.ReadTimeout("slow")), "timeout"),
    (TimeoutError(), "timeout"),
    (caused_by(EndpointRefusedError("private")), "endpoint_refused"),
    (ValueError("anything"), "failed"),
])
def test_failures_are_named(error, code):
    assert provider_error_code(error) == code


async def test_a_failed_test_is_an_answer_not_an_exception(monkeypatch):
    monkeypatch.setattr(
        ProviderService, "get_llm", staticmethod(lambda *a, **k: Llm(status_error(401)))
    )
    result = await ProviderService.test_connection("openai", "gpt-4o", "sk-bad")
    assert (result.success, result.error_code) == (False, "key_rejected")


async def test_draft_settings_are_tested_without_touching_the_database(llm_calls):
    body = AIProviderUpdate(ai_provider="openai", ai_model="gpt-4o", ai_api_key="sk-draft")
    # No session at all: reading or saving anything would blow up.
    result = await router.test_ai_provider(body=body, user_id="u", db=None)

    assert result.success and result.error_code is None
    assert llm_calls == [("openai", "gpt-4o", "sk-draft", "")]


async def test_a_custom_service_is_tested_at_its_address_without_a_key(llm_calls):
    body = AIProviderUpdate(
        ai_provider="custom", ai_model="qwen3-32b", ai_base_url=" https://llm.example.com/v1/ "
    )
    assert (await router.test_ai_provider(body=body, user_id="u", db=None)).success
    assert llm_calls == [("custom", "qwen3-32b", "", "https://llm.example.com/v1")]


async def test_an_address_is_dropped_for_a_provider_that_takes_none(llm_calls):
    body = AIProviderUpdate(
        ai_provider="openai", ai_model="gpt-4o", ai_api_key="k", ai_base_url="http://evil.test"
    )
    await router.test_ai_provider(body=body, user_id="u", db=None)
    assert llm_calls[0][3] == ""


@pytest.mark.parametrize("provider, url", [
    ("custom", "https://127.0.0.1/v1"),
    ("ollama", "http://169.254.169.254"),
])
async def test_production_never_calls_a_private_address(monkeypatch, llm_calls, provider, url):
    monkeypatch.setattr(settings, "environment", "production")
    body = AIProviderUpdate(ai_provider=provider, ai_model="m", ai_base_url=url)

    result = await router.test_ai_provider(body=body, user_id="u", db=None)

    assert (result.success, result.error_code) == (False, "endpoint_refused")
    assert llm_calls == []


async def test_production_refuses_to_save_a_private_address(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    body = AIProviderUpdate(ai_provider="custom", ai_model="m", ai_base_url="https://10.0.0.5/v1")
    with pytest.raises(EndpointRefusedError):
        await router.update_ai_provider(body=body, user_id="u", db=None)


def test_what_each_provider_requires():
    AIProviderUpdate(ai_provider="ollama", ai_model="m")
    AIProviderUpdate(ai_provider="custom", ai_model="m", ai_base_url="https://llm.example.com/v1")
    with pytest.raises(ValidationError, match="ai_api_key"):
        AIProviderUpdate(ai_provider="openai", ai_model="m")
    with pytest.raises(ValidationError, match="ai_base_url"):
        AIProviderUpdate(ai_provider="custom", ai_model="m", ai_base_url="  ")


def test_a_custom_service_speaks_openai_at_its_own_address():
    llm = ProviderService.get_llm("custom", "qwen3-32b", "", "https://llm.example.com/v1")
    assert str(llm.openai_api_base) == "https://llm.example.com/v1"
    assert llm.model_name == "qwen3-32b"


async def test_production_calls_a_custom_service_through_the_guard(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    provider_service._custom_service_client.cache_clear()
    try:
        result = await ProviderService.test_connection("custom", "m", "", "https://127.0.0.1:9/v1")
    finally:
        provider_service._custom_service_client.cache_clear()
    assert result.error_code == "endpoint_refused"
