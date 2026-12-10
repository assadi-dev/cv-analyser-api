"""
A chat reply logs the tokens it cost: read from what the model reports, for
whichever provider the conversation uses.

The graph is replaced by a script (see test_chat_reasoning), so the whole of
stream_chat runs without a model; the script ends its "call" the way LangChain
does, by telling the callbacks it was given.
"""

from langchain_core.messages.ai import UsageMetadata

from app.services.chat_agent_services import ChatAgentService
from tests.integration.test_chat_reasoning import (
    QUESTION,
    ScriptedGraph,
    answer,
)
from tests.integration.test_chat_reasoning import thread as chat_thread  # noqa: F401  (a fixture)


class RecordingLogger:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, extra=None, **kwargs):
        self.records.append((msg % args if args else msg, extra or {}))

    def token_lines(self) -> list[tuple[str, dict]]:
        return [r for r in self.records if r[0].startswith("Tokens [")]


async def run_chat(thread) -> RecordingLogger:
    service = ChatAgentService(thread.db)
    service.logger = RecordingLogger()
    _ = [e async for e in service.stream_chat(thread.conversation, QUESTION, thread.user_seq)]
    return service.logger


async def test_a_reply_logs_the_tokens_the_model_reported(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    graph = ScriptedGraph(
        [answer("Ajoutez "), answer("Docker.")],
        usage=UsageMetadata(input_tokens=353, output_tokens=476, total_tokens=829),
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    logger = await run_chat(chat_thread)

    [(message, extra)] = logger.token_lines()
    assert message == "Tokens [chat] ollama/gemma4:e4b — in 353 | out 476 | total 829 | 1 call"
    assert extra["input_tokens"] == 353
    assert extra["output_tokens"] == 476
    assert extra["conversation_id"] == str(chat_thread.conversation.id)


async def test_the_graph_is_given_the_counter_through_its_config(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    graph = ScriptedGraph(
        [answer("Oui.")], usage=UsageMetadata(input_tokens=1, output_tokens=1, total_tokens=2)
    )
    chat_thread.with_graph(monkeypatch, graph, can_think=False)

    await run_chat(chat_thread)

    # Without it the call inside the node would never be seen.
    assert len(graph.config["callbacks"]) == 1


async def test_a_provider_that_reports_nothing_is_logged_as_such(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    chat_thread.with_graph(
        monkeypatch, ScriptedGraph([answer("Oui.")], usage=None), can_think=False
    )

    logger = await run_chat(chat_thread)

    [(message, extra)] = logger.token_lines()
    assert "usage not reported by the provider" in message
    assert extra["usage_reported"] is False
