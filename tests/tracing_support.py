"""Reads what would be sent to Langfuse, without an account nor a network."""

import json
import uuid

from langfuse._client.resource_manager import LangfuseResourceManager
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from app.core import tracing
from app.core.config import settings


def use_keys(monkeypatch, *, base_url: str = "http://127.0.0.1:9", capture: bool = False) -> None:
    # A new public key each time: the library keeps one client per key.
    monkeypatch.setattr(settings, "langfuse_public_key", f"pk-test-{uuid.uuid4()}")
    monkeypatch.setattr(settings, "langfuse_secret_key", SecretStr("sk-test-langfuse"))
    monkeypatch.setattr(settings, "langfuse_base_url", base_url)
    monkeypatch.setattr(settings, "langfuse_capture_content", capture)


class Sent:
    def __init__(self) -> None:
        self.exporter = InMemorySpanExporter()

    def spans(self) -> list:
        tracing._client.flush()
        return list(self.exporter.get_finished_spans())

    def named(self, name: str, kind: str | None = None) -> list:
        return [
            span for span in self.spans()
            if span.name == name
            and (kind is None or span.attributes.get("langfuse.observation.type") == kind)
        ]

    def everything(self) -> str:
        """All that leaves: names, attributes, events, statuses and resource."""
        return json.dumps(
            [
                [
                    span.name,
                    dict(span.attributes),
                    [[event.name, dict(event.attributes)] for event in span.events],
                    span.status.description,
                    dict(span.resource.attributes),
                ]
                for span in self.spans()
            ],
            default=str,
            ensure_ascii=False,
        )


def open_tracing(monkeypatch, *, capture: bool = False) -> Sent:
    use_keys(monkeypatch, capture=capture)
    sent = Sent()
    tracing.start(span_exporter=sent.exporter)
    return sent


def close_tracing() -> None:
    tracing._client = None
    LangfuseResourceManager.reset()
