"""
Reasoning for the chat: can the model think, what did it think, and how it is asked.

Chunks are built the way each integration emits them, so what is checked is the
extraction the stream relies on. The network is replaced by httpx.MockTransport.
"""

from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessageChunk, HumanMessage

from app.services.provider_service import ProviderService
from app.services.reasoning_service import ReasoningService, reasoning_text

# ---------------------------------------------------------------------------
# reasoning_text — what one streamed chunk says about the model's thinking
# ---------------------------------------------------------------------------


def test_ollama_thinking_is_read_from_its_own_field():
    chunk = AIMessageChunk(
        content="",
        additional_kwargs={"reasoning_content": "Je calcule 17 x 23."},
        response_metadata={"model_provider": "ollama"},
    )

    assert reasoning_text(chunk) == "Je calcule 17 x 23."


def test_thinking_is_found_even_when_the_chunk_names_no_provider():
    chunk = AIMessageChunk(content="", additional_kwargs={"reasoning_content": "Je calcule."})

    assert reasoning_text(chunk) == "Je calcule."


def test_anthropic_thinking_block_is_read():
    chunk = AIMessageChunk(
        content=[{"type": "thinking", "thinking": "Je pèse les options.", "index": 0}],
        response_metadata={"model_provider": "anthropic"},
    )

    assert reasoning_text(chunk) == "Je pèse les options."


def test_mistral_thinking_block_is_read_as_text():
    chunk = AIMessageChunk(
        content=[
            {
                "type": "thinking",
                "thinking": [
                    {"type": "text", "text": "Je "},
                    {"type": "text", "text": "réfléchis."},
                ],
            }
        ]
    )

    assert reasoning_text(chunk) == "Je réfléchis."


@pytest.mark.parametrize(
    "chunk",
    [
        AIMessageChunk(content="Bonjour"),
        AIMessageChunk(content=""),
        AIMessageChunk(content=[{"type": "text", "text": "Salut", "index": 1}]),
        AIMessageChunk(
            content=[{"type": "text", "text": "Salut"}],
            response_metadata={"model_provider": "anthropic"},
        ),
    ],
    ids=["plain answer", "empty", "answer block", "anthropic answer block"],
)
def test_an_answer_is_never_taken_for_thinking(chunk):
    assert reasoning_text(chunk) == ""


def test_thinking_is_not_counted_twice_when_two_shapes_carry_it():
    # Ollama's chunk holds it in additional_kwargs *and* as a standard block.
    chunk = AIMessageChunk(
        content="",
        additional_kwargs={"reasoning_content": "Une fois."},
        response_metadata={"model_provider": "ollama"},
    )

    assert reasoning_text(chunk) == "Une fois."


def test_an_object_that_is_not_a_chunk_has_no_thinking():
    assert reasoning_text(object()) == ""


# ---------------------------------------------------------------------------
# supports_reasoning — Ollama answers for itself, the others by model name
# ---------------------------------------------------------------------------


def ollama_replying(handler) -> ReasoningService:
    return ReasoningService(transport=httpx.MockTransport(handler))


async def test_ollama_model_with_the_thinking_capability_can_reason():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"capabilities": ["completion", "tools", "thinking"]})

    can = await ollama_replying(handler).supports_reasoning(
        "ollama", "gemma4:e4b", "http://ollama.lan:11434/"
    )

    assert can is True
    assert seen[0].method == "POST"
    assert str(seen[0].url) == "http://ollama.lan:11434/api/show"
    assert seen[0].content == b'{"model":"gemma4:e4b"}'


async def test_ollama_model_without_it_is_not_asked_to_think():
    # Sending `think` to such a model is an error on Ollama's side.
    service = ollama_replying(lambda r: httpx.Response(200, json={"capabilities": ["completion"]}))

    assert await service.supports_reasoning("ollama", "llama3", "") is False


async def test_ollama_default_url_is_used_when_none_is_set():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"capabilities": ["thinking"]})

    await ollama_replying(handler).supports_reasoning("ollama", "m", "")

    assert str(seen[0].url) == "http://localhost:11434/api/show"


@pytest.mark.parametrize(
    "reply",
    [
        lambda r: httpx.Response(404, json={"error": "model not found"}),
        lambda r: httpx.Response(200, text="not json"),
        lambda r: httpx.Response(200, json=["unexpected"]),
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused")),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
    ],
    ids=["unknown model", "unreadable", "wrong shape", "unreachable", "timeout"],
)
async def test_a_failed_lookup_only_leaves_reasoning_off(reply):
    # The chat must keep working, exactly as it did before reasoning existed.
    assert await ollama_replying(reply).supports_reasoning("ollama", "m", "") is False


async def test_an_unusable_ollama_url_is_not_called():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made")

    assert (
        await ollama_replying(handler).supports_reasoning("ollama", "m", "ftp://somewhere") is False
    )


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("anthropic", "claude-3-7-sonnet-20250219"),
        ("anthropic", "claude-sonnet-4-5"),
        ("anthropic", "claude-opus-4-1-20250805"),
        ("anthropic", "claude-haiku-4-5"),
        ("anthropic", "claude-opus-5-5"),
        ("groq", "qwen/qwen3-32b"),
        ("groq", "deepseek-r1-distill-llama-70b"),
        ("mistral", "magistral-medium-latest"),
    ],
)
async def test_models_known_to_think_are_asked_to(provider, model):
    assert await ReasoningService().supports_reasoning(provider, model) is True


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("anthropic", "claude-3-5-sonnet-20241022"),
        ("anthropic", "claude-3-haiku-20240307"),
        ("anthropic", "claude-3-opus-20240229"),
        ("anthropic", "claude-2.1"),
        ("groq", "llama-3.3-70b-versatile"),
        ("mistral", "mistral-large-latest"),
        # Left out on purpose: their chat client does not expose the thinking.
        ("openai", "o3"),
        ("openai", "gpt-5"),
        ("openrouter", "deepseek/deepseek-r1"),
        ("unknown", "anything"),
    ],
)
async def test_other_models_are_left_alone(provider, model):
    assert await ReasoningService().supports_reasoning(provider, model) is False


# ---------------------------------------------------------------------------
# get_llm — how each provider is asked to think
# ---------------------------------------------------------------------------


def test_ollama_is_told_to_think_only_when_asked_to():
    assert ProviderService.get_llm("ollama", "gemma4:e4b", "", reasoning=True).reasoning is True
    # None rather than False: a model asked nothing keeps its own default.
    assert ProviderService.get_llm("ollama", "gemma4:e4b", "").reasoning is None


def test_ollama_uses_the_configured_server():
    llm = ProviderService.get_llm("ollama", "m", "", base_url="http://ollama.lan:11434")

    assert llm.base_url == "http://ollama.lan:11434"


def test_anthropic_thinking_respects_the_rules_of_extended_thinking():
    llm = ProviderService.get_llm("anthropic", "claude-sonnet-4-5", "sk-test", reasoning=True)

    payload: dict[str, Any] = llm._get_request_payload([HumanMessage(content="Bonjour")])

    assert payload["thinking"]["type"] == "enabled"
    assert payload["thinking"]["budget_tokens"] >= 1024
    # The reply ceiling must stay above the thinking budget, and the temperature
    # must be 1: the API refuses the request otherwise.
    assert payload["max_tokens"] > payload["thinking"]["budget_tokens"]
    assert payload["temperature"] == 1


def test_anthropic_without_reasoning_is_unchanged():
    payload = ProviderService.get_llm(
        "anthropic", "claude-sonnet-4-5", "sk-test"
    )._get_request_payload([HumanMessage(content="Bonjour")])

    assert "thinking" not in payload
    assert payload["temperature"] != 1


def test_groq_puts_the_thinking_in_its_own_field_when_asked():
    assert (
        ProviderService.get_llm(
            "groq", "qwen/qwen3-32b", "gsk-test", reasoning=True
        ).reasoning_format
        == "parsed"
    )
    assert ProviderService.get_llm("groq", "qwen/qwen3-32b", "gsk-test").reasoning_format is None


@pytest.mark.parametrize("provider", ["openai", "openrouter", "mistral"])
def test_providers_that_take_no_switch_ignore_the_request(provider):
    # Asking must never break the construction of a provider that cannot comply.
    assert ProviderService.get_llm(provider, "some-model", "key", reasoning=True) is not None
