"""
Counts the tokens a model reads and writes, whatever the provider.

LangChain puts the usage on the message every chat model returns
(`usage_metadata`: input_tokens, output_tokens, total_tokens, plus details),
in the same shape for Ollama, Anthropic, Groq, Mistral and OpenAI, streamed or
not. A callback sees that message at the end of every call, including the calls
that run inside a LangGraph node or behind an output parser — the scorer and the
recommender return parsed JSON, so their message never reaches our code.

LangChain's own `UsageMetadataCallbackHandler` is not used: it drops any call
whose response has no `model_name`, and ChatOllama puts it under `model`.

Counting never gets in the way of a request. A handler's exceptions are
swallowed and logged by LangChain (`raise_error` is False), and what it reads
is read defensively.
"""

import logging
import threading
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata, add_usage
from langchain_core.outputs import ChatGeneration, LLMResult


def _usage_of(response: LLMResult) -> UsageMetadata | None:
    """The usage a finished call reported, or None when the provider sent none."""
    try:
        generation = response.generations[0][0]
    except IndexError:
        return None

    if not isinstance(generation, ChatGeneration):
        return None
    message = generation.message
    if not isinstance(message, AIMessage):
        return None
    return message.usage_metadata or None


class TokenUsageTracker(BaseCallbackHandler):
    """
    Adds up the usage of every model call made under it.

    Pass it to a graph or a chain as `config={"callbacks": [tracker]}`: it then
    sees the calls of every node, however deep, and sums them. One tracker per
    request — it is not reset.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._usage: UsageMetadata | None = None
        self.calls = 0
        # Calls that finished without any usage: a provider that does not report
        # it. Kept apart so "0 tokens" is never shown for "not reported".
        self.unreported = 0

    # -- collecting ---------------------------------------------------------

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        usage = _usage_of(response)
        with self._lock:
            self.calls += 1
            if usage is None:
                self.unreported += 1
            else:
                self._usage = add_usage(self._usage, usage)

    @property
    def config(self) -> dict[str, list["TokenUsageTracker"]]:
        """Ready to pass as the `config` of a graph or a chain."""
        return {"callbacks": [self]}

    # -- reading ------------------------------------------------------------

    @property
    def reported(self) -> bool:
        """At least one call came back with its usage."""
        return self._usage is not None

    @property
    def input_tokens(self) -> int:
        return self._usage["input_tokens"] if self._usage else 0

    @property
    def output_tokens(self) -> int:
        return self._usage["output_tokens"] if self._usage else 0

    @property
    def total_tokens(self) -> int:
        return self._usage["total_tokens"] if self._usage else 0

    @property
    def reasoning_tokens(self) -> int:
        """Thinking tokens, for the providers that split them out of the output."""
        details = (self._usage or {}).get("output_token_details") or {}
        return int(details.get("reasoning", 0))

    @property
    def cached_tokens(self) -> int:
        """Input tokens served from the provider's prompt cache."""
        details = (self._usage or {}).get("input_token_details") or {}
        return int(details.get("cache_read", 0))

    def summary(self) -> str:
        """One readable line: what the console shows."""
        calls = f"{self.calls} call{'s' if self.calls != 1 else ''}"
        if not self.reported:
            return f"usage not reported by the provider ({calls})"

        parts = [
            f"in {self.input_tokens}",
            f"out {self.output_tokens}",
            f"total {self.total_tokens}",
        ]
        if self.reasoning_tokens:
            parts.append(f"reasoning {self.reasoning_tokens}")
        if self.cached_tokens:
            parts.append(f"cached {self.cached_tokens}")
        parts.append(calls)
        if self.unreported:
            parts.append(f"{self.unreported} without usage")
        return " | ".join(parts)

    def log(
        self,
        logger: logging.Logger,
        scope: str,
        *,
        provider: str,
        model: str,
        **context: Any,
    ) -> None:
        """
        Writes the usage to the logs: readable on the console, and as fields in
        the JSON log so it can be queried.

        Nothing is logged when no call finished, e.g. the model was never reached.
        """
        if self.calls == 0:
            return

        logger.info(
            "Tokens [%s] %s/%s — %s",
            scope,
            provider,
            model,
            self.summary(),
            extra={
                "scope": scope,
                "provider": provider,
                "model": model,
                "usage_reported": self.reported,
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
                "total_tokens": self.total_tokens,
                "reasoning_tokens": self.reasoning_tokens,
                "cached_tokens": self.cached_tokens,
                "llm_calls": self.calls,
                "llm_calls_without_usage": self.unreported,
                **context,
            },
        )
