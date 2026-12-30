"""
Follows the calls to the AI services with Langfuse: which model, at which step,
how long, how many tokens, and how it ended (decision-25).

Everything sent is written here, field by field. Langfuse's LangChain callback is
not used: it copies the graph state, API key and CV included. Texts go only when
LANGFUSE_CAPTURE_CONTENT is on, which development alone allows.

Without the two Langfuse keys nothing is created. Nothing here may make a request
fail or wait: every call to the library is guarded, and it sends from a thread of
its own.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from langchain_core.messages import BaseMessage
from langfuse import Langfuse, propagate_attributes
from langfuse.span_filter import is_langfuse_span
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from app.agents.state import UNUSABLE_ANSWER
from app.core.config import settings
from app.core.logging import get_logger
from app.services.reasoning_service import reasoning_text

logger = get_logger(__name__)

OK = "ok"
INTERRUPTED = "interrupted"
# Stopped by its user: not a failure, and not a connection lost either.
CANCELED = "canceled"
FAILED = "failed"
# What calls for a look without the service being down.
_WARNINGS = frozenset({UNUSABLE_ANSWER, INTERRUPTED, CANCELED})

# How long a send may take, in the library's own thread, and the stop of the API.
_SEND_TIMEOUT_SECONDS = 5

# Langfuse keeps everything on the free plan and only lists the last 30 days:
# traces are deleted two days before they could leave that window.
_PURGE_AFTER = timedelta(days=28)
_PURGE_EVERY_SECONDS = 24 * 60 * 60
_PAGE_SIZE = 1000

_client: Langfuse | None = None


def start(**options: Any) -> None:
    """Opens the client when the keys are set. `options` lets a test read what is sent."""
    global _client
    public_key = settings.langfuse_public_key
    secret_key = settings.langfuse_secret_key.get_secret_value()
    if not (public_key and secret_key):
        return

    try:
        _client = Langfuse(
            public_key=public_key,
            secret_key=secret_key,
            base_url=settings.langfuse_base_url,
            environment=settings.environment,
            release=settings.app_version,
            timeout=_SEND_TIMEOUT_SECONDS,
            # Its own provider, and only its own spans: nothing another library
            # records leaves with them.
            tracer_provider=TracerProvider(
                resource=Resource.create({"service.name": "cv-analyser-api"})
            ),
            should_export_span=is_langfuse_span,
            **options,
        )
    except Exception as exc:
        logger.warning("Langfuse could not start, calls are not followed", exc_info=exc)


async def stop() -> None:
    """Sends what is waiting, without holding the shutdown when Langfuse is away."""
    global _client
    client, _client = _client, None
    if client is None:
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(client.shutdown), _SEND_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.warning("Langfuse did not take the last traces", exc_info=exc)


def usage_details(
    *, input: int, output: int, total: int, cached: int = 0, reasoning: int = 0
) -> dict[str, int]:
    """
    Tokens as Langfuse counts them: each in one bucket only.

    LangChain counts cached tokens inside the input and thinking inside the
    output; Langfuse wants them apart, or they would be priced twice.
    """
    details = {"input": input - cached, "output": output - reasoning, "total": total}
    if cached:
        details["cache_read_input_tokens"] = cached
    if reasoning:
        details["output_reasoning_tokens"] = reasoning
    return details


def usage_of(message: Any) -> dict[str, int] | None:
    """The tokens of an answer, when its service reports them."""
    usage = getattr(message, "usage_metadata", None)
    if not usage:
        return None
    return usage_details(
        input=usage.get("input_tokens", 0),
        output=usage.get("output_tokens", 0),
        total=usage.get("total_tokens", 0),
        cached=(usage.get("input_token_details") or {}).get("cache_read", 0),
        reasoning=(usage.get("output_token_details") or {}).get("reasoning", 0),
    )


def captures_content() -> bool:
    """Whether the texts are sent too: development only, and only when asked."""
    return _client is not None and settings.langfuse_capture_content


# LangChain's names for the roles Langfuse knows.
_ROLES = {"human": "user", "ai": "assistant"}


def _said(role: str, text: str, thinking: str = "") -> dict[str, Any]:
    """One message as Langfuse reads it. Thinking goes in a block of its own."""
    if not thinking:
        return {"role": role, "content": text}
    return {
        "role": role,
        "content": [{"type": "thinking", "thinking": thinking}, {"type": "text", "text": text}],
    }


def _content(value: Any) -> Any:
    """What to show of a value, or None where content stays here."""
    if value is None or not captures_content():
        return None
    if isinstance(value, BaseMessage):
        return _said(_ROLES.get(value.type, value.type), value.text, reasoning_text(value))
    if isinstance(value, list):
        return [_content(item) for item in value]
    return value


class Span:
    """A trace, one of its steps or one model call. Without Langfuse it does nothing."""

    def __init__(self, observation: Any = None, attributes: dict[str, Any] | None = None) -> None:
        self._observation = observation
        # Repeated on every observation, so that each can be filtered by them.
        self._attributes = attributes or {}
        self._ended = False

    def step(self, name: str, *, input: Any = None) -> "Span":
        return self._child(name=name, as_type="span", input=_content(input))

    def generation(
        self,
        name: str,
        *,
        provider: str,
        model: str,
        attempt: int = 1,
        messages: list | None = None,
    ) -> "Span":
        return self._child(
            name=name,
            as_type="generation",
            model=model,
            metadata={"provider": provider, "attempt": attempt},
            input=_content(messages),
        )

    def _child(self, **fields: Any) -> "Span":
        if self._observation is None:
            return Span()
        try:
            with propagate_attributes(**self._attributes):
                return Span(self._observation.start_observation(**fields), self._attributes)
        except Exception as exc:
            logger.warning("Langfuse observation not created", exc_info=exc)
            return Span()

    def first_token(self) -> None:
        """When the answer began to arrive."""
        self._update(completion_start_time=datetime.now(UTC))

    def end(
        self,
        outcome: str = OK,
        *,
        usage: dict[str, int] | None = None,
        answer: Any = None,
        reasoning: str = "",
    ) -> None:
        """
        Closes it with how it ended: a code, never the words of an error. Once only.

        `answer` goes only where content may (see _content): a message, a text or
        plain values. `reasoning` is for a streamed text, whose thinking came apart.
        """
        if self._observation is None or self._ended:
            return
        self._ended = True
        if reasoning:
            answer = _said("assistant", answer or "", reasoning)

        level = "DEFAULT"
        if outcome != OK:
            level = "WARNING" if outcome in _WARNINGS else "ERROR"
        self._update(
            level=level,
            status_message=None if outcome == OK else outcome,
            metadata={"outcome": outcome},
            usage_details=usage,
            output=_content(answer),
        )
        try:
            self._observation.end()
        except Exception as exc:
            logger.warning("Langfuse observation not closed", exc_info=exc)

    def _update(self, **fields: Any) -> None:
        if self._observation is None:
            return
        try:
            self._observation.update(**{k: v for k, v in fields.items() if v is not None})
        except Exception as exc:
            logger.warning("Langfuse observation not updated", exc_info=exc)


# What a node or a service gets when no trace was opened.
NO_TRACE = Span()


def start_trace(
    name: str,
    *,
    provider: str,
    model: str,
    key: uuid.UUID | str | None = None,
    conversation_id: uuid.UUID | None = None,
    input: Any = None,
) -> Span:
    """
    Opens the trace of one analysis, chat answer or summary.

    `key` is what the trace is found back by: its id is drawn from it. The user
    is never named. `input` is what the trace shows at a glance, where content
    may go (see _content).
    """
    if _client is None:
        return NO_TRACE

    attributes: dict[str, Any] = {"trace_name": name, "tags": [provider, model]}
    if conversation_id is not None:
        attributes["session_id"] = str(conversation_id)
    metadata = {"provider": provider, "model": model}
    if key is not None:
        metadata["id"] = str(key)

    try:
        context = None
        if key is not None:
            context = {"trace_id": Langfuse.create_trace_id(seed=str(key))}
        with propagate_attributes(**attributes):
            observation = _client.start_observation(
                name=name, trace_context=context, metadata=metadata, input=_content(input)
            )
        return Span(observation, attributes)
    except Exception as exc:
        logger.warning("Langfuse trace not created", exc_info=exc)
        return NO_TRACE


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

def purge_old_traces(client: Langfuse, now: datetime) -> int:
    """Deletes the traces older than the retention, and returns how many."""
    trace_ids: set[str] = set()
    cursor = None
    while True:
        page = client.api.observations.get_many(
            to_start_time=now - _PURGE_AFTER, fields="core", limit=_PAGE_SIZE, cursor=cursor
        )
        trace_ids.update(row.trace_id for row in page.data if row.trace_id)
        cursor = page.meta.cursor
        if not cursor:
            break

    found = sorted(trace_ids)
    for first in range(0, len(found), _PAGE_SIZE):
        client.api.trace.delete_multiple(trace_ids=found[first : first + _PAGE_SIZE])
    return len(found)


async def purge_daily() -> None:
    """Runs for as long as the API does. A failed day is tried again the next one."""
    while _client is not None:
        try:
            deleted = await asyncio.to_thread(
                purge_old_traces, _client, datetime.now(UTC)
            )
            logger.info("Old Langfuse traces deleted", extra={"traces": deleted})
        except Exception as exc:
            # An error, not a warning: the privacy page promises this deletion.
            logger.error(
                "Old Langfuse traces could not be deleted: does the key have full access?",
                exc_info=exc,
            )
        await asyncio.sleep(_PURGE_EVERY_SECONDS)
