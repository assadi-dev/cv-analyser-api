"""
Reasoning ("thinking") for the chat — can the model do it, and what did it think.

Two questions, kept apart:

- `supports_reasoning` — is this model able to think, so that asking for it is
  worth it? It never raises: a failed lookup only means the chat runs without
  reasoning, as it did before.
- `reasoning_text` — what did the model think in this streamed chunk?

Reasoning is asked for only where the answer to the first question is known:

- Ollama says so itself (`/api/show` lists a `thinking` capability), so that one
  is exact. Sending `think` to a model without the capability is an error.
- Anthropic, Groq and Mistral publish no capability flag in their model lists, so
  the model name decides. A wrong guess costs one refused request, after which
  the chat retries without reasoning (see agent_chat.py).
- OpenAI and OpenRouter are left out on purpose. Their chat-completions client
  does not extract the thinking, and OpenAI only exposes reasoning *summaries*
  through another API that requires a verified organisation.
"""

import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.logging import get_logger

logger = get_logger(__name__)

_TIMEOUT = httpx.Timeout(5.0, connect=3.0)

DEFAULT_OLLAMA_URL = "http://localhost:11434"

# Anthropic: extended thinking starts with Claude 3.7 and covers every family
# from version 4 on (claude-sonnet-4-5, claude-opus-4-1, claude-haiku-4-5, ...).
# Earlier ones (claude-3-5-sonnet, claude-3-haiku, claude-3-opus) cannot think.
_ANTHROPIC_THINKING = re.compile(r"^claude-(3-7|[a-z]+-[4-9]|[4-9])")

# Groq: the families whose thinking it can return in a field of its own.
_GROQ_THINKING = re.compile(r"qwen3|deepseek-r1|qwq", re.IGNORECASE)

# Mistral: Magistral models think natively and return it as `thinking` blocks.
_MISTRAL_THINKING = re.compile(r"magistral", re.IGNORECASE)

_BY_NAME: dict[str, re.Pattern[str]] = {
    "anthropic": _ANTHROPIC_THINKING,
    "groq": _GROQ_THINKING,
    "mistral": _MISTRAL_THINKING,
}


class ReasoningService:
    """Answers whether a model can think. Only tests pass a transport."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def supports_reasoning(self, provider: str, model: str, base_url: str = "") -> bool:
        if provider == "ollama":
            return await self._ollama_can_think(model, base_url)

        pattern = _BY_NAME.get(provider)
        return bool(pattern and pattern.search(model))

    async def _ollama_can_think(self, model: str, base_url: str) -> bool:
        url = (base_url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            logger.warning("Ollama URL is not usable, reasoning left off", extra={"url": url})
            return False

        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, transport=self._transport) as client:
                response = await client.post(f"{url}/api/show", json={"model": model})
                response.raise_for_status()
                capabilities = response.json().get("capabilities") or []
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.warning(
                "Could not read the Ollama model's capabilities, reasoning left off",
                extra={"model": model, "error": str(exc)},
            )
            return False

        return "thinking" in capabilities


def _as_text(value: Any) -> str:
    """A thinking payload as text: a string, or Mistral's list of {"type": "text"} parts."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_as_text(part.get("text", "")) for part in value if isinstance(part, dict))
    return ""


def reasoning_text(chunk: Any) -> str:
    """
    The thinking carried by one streamed chunk, or "" when it carries none.

    LangChain's standard `content_blocks` already normalise Ollama, Anthropic,
    Groq and OpenAI's Responses API into `{"type": "reasoning"}` blocks (the
    `reasoning_content` field included, with or without a named provider), so
    they are read first. Mistral is the exception: it streams `{"type":
    "thinking"}` blocks that LangChain leaves untranslated.
    """
    try:
        blocks = chunk.content_blocks
    except Exception:  # a translator can choke on a shape it does not know
        blocks = []

    text = "".join(
        _as_text(block.get("reasoning"))
        for block in blocks
        if isinstance(block, dict) and block.get("type") == "reasoning"
    )
    if text:
        return text

    content = getattr(chunk, "content", "")
    if isinstance(content, list):
        return "".join(
            _as_text(part.get("thinking"))
            for part in content
            if isinstance(part, dict) and part.get("type") == "thinking"
        )

    return ""
