"""
The tokens a model reads and writes are counted for every provider, wherever
the call is made — in a stream, inside a graph node, behind an output parser.

The model here is a real LangChain chat model, so the callbacks run through
LangChain's own machinery; only the network is replaced. It reports usage the
way the providers do, and puts no `model_name` in its response metadata (as
ChatOllama does), which is what LangChain's stock usage handler cannot cope with.
"""

from typing import Annotated, TypedDict

import pytest
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.output_parsers import JsonOutputParser
from langchain_core.outputs import (
    ChatGeneration,
    ChatGenerationChunk,
    ChatResult,
    Generation,
    LLMResult,
)
from langgraph.graph import END, START, StateGraph

from app.services.provider_service import ProviderService
from app.services.token_usage_service import TokenUsageTracker

USAGE = UsageMetadata(input_tokens=120, output_tokens=30, total_tokens=150)


class FakeChat(BaseChatModel):
    """A chat model that answers `reply` and reports `usage`, with no network."""

    reply: str = '{"score": 7}'
    usage: UsageMetadata | None = USAGE
    # Anthropic reports the input at the start of the stream and the output at the end.
    split_usage: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        message = AIMessage(content=self.reply, usage_metadata=self.usage)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        if self.split_usage:
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    usage_metadata=UsageMetadata(
                        input_tokens=120, output_tokens=0, total_tokens=120
                    ),
                )
            )
            yield ChatGenerationChunk(message=AIMessageChunk(content=self.reply))
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    usage_metadata=UsageMetadata(input_tokens=0, output_tokens=30, total_tokens=30),
                )
            )
            return
        yield ChatGenerationChunk(message=AIMessageChunk(content=self.reply))
        # The last chunk carries the usage, as Ollama, OpenAI, Groq and Mistral do.
        yield ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=self.usage))


def result_with(usage: UsageMetadata | None) -> LLMResult:
    message = AIMessage(content="ok", usage_metadata=usage)
    return LLMResult(generations=[[ChatGeneration(message=message)]])


class NodeState(TypedDict):
    answer: str
    messages: Annotated[list, lambda a, b: a + b]


def one_node_graph(node) -> object:
    graph = StateGraph(NodeState)
    graph.add_node("node", node)
    graph.add_edge(START, "node")
    graph.add_edge("node", END)
    return graph.compile()


class RecordingLogger:
    def __init__(self):
        self.records: list[tuple[str, dict]] = []

    def info(self, msg, *args, extra=None, **kwargs):
        self.records.append((msg % args if args else msg, extra or {}))


# ---------------------------------------------------------------------------
# Adding up
# ---------------------------------------------------------------------------


class TestCounting:
    def test_adds_up_every_call(self):
        tracker = TokenUsageTracker()

        tracker.on_llm_end(result_with(USAGE))
        tracker.on_llm_end(
            result_with(UsageMetadata(input_tokens=10, output_tokens=5, total_tokens=15))
        )

        assert (tracker.input_tokens, tracker.output_tokens, tracker.total_tokens) == (130, 35, 165)
        assert tracker.calls == 2
        assert tracker.reported

    def test_reads_the_thinking_and_cached_tokens_when_the_provider_splits_them_out(self):
        tracker = TokenUsageTracker()

        tracker.on_llm_end(
            result_with(
                UsageMetadata(
                    input_tokens=100,
                    output_tokens=40,
                    total_tokens=140,
                    input_token_details={"cache_read": 64},
                    output_token_details={"reasoning": 25},
                )
            )
        )

        assert tracker.reasoning_tokens == 25
        assert tracker.cached_tokens == 64
        assert "reasoning 25" in tracker.summary()
        assert "cached 64" in tracker.summary()

    def test_a_provider_that_reports_nothing_is_not_shown_as_zero_tokens(self):
        tracker = TokenUsageTracker()

        tracker.on_llm_end(result_with(None))

        assert not tracker.reported
        assert tracker.unreported == 1
        assert tracker.summary() == "usage not reported by the provider (1 call)"

    def test_a_call_without_usage_among_others_is_flagged(self):
        tracker = TokenUsageTracker()

        tracker.on_llm_end(result_with(USAGE))
        tracker.on_llm_end(result_with(None))

        assert tracker.total_tokens == 150
        assert "1 without usage" in tracker.summary()

    @pytest.mark.parametrize(
        "response",
        [
            LLMResult(generations=[]),
            LLMResult(generations=[[]]),
            LLMResult(generations=[[Generation(text="plain text model")]]),
        ],
        ids=["no generation", "empty generation", "a text-completion model"],
    )
    def test_an_odd_response_is_counted_as_a_call_and_never_raises(self, response):
        tracker = TokenUsageTracker()

        tracker.on_llm_end(response)

        assert tracker.calls == 1
        assert not tracker.reported


# ---------------------------------------------------------------------------
# Through LangChain's own machinery
# ---------------------------------------------------------------------------


class TestThroughLangChain:
    async def test_a_streamed_answer_is_counted(self):
        tracker = TokenUsageTracker()

        chunks = [c async for c in FakeChat().astream("Bonjour", config=tracker.config)]

        assert "".join(c.content for c in chunks) == '{"score": 7}'
        assert (tracker.input_tokens, tracker.output_tokens, tracker.total_tokens) == (120, 30, 150)
        assert tracker.calls == 1

    async def test_usage_split_across_the_stream_is_summed(self):
        tracker = TokenUsageTracker()

        _ = [c async for c in FakeChat(split_usage=True).astream("Bonjour", config=tracker.config)]

        assert (tracker.input_tokens, tracker.output_tokens, tracker.total_tokens) == (120, 30, 150)
        assert tracker.calls == 1

    async def test_a_call_inside_a_graph_node_is_counted_through_the_graph_config(self):
        # The chat: the node streams the model, the tracker only rides on the graph config.
        llm = FakeChat()

        async def node(state: NodeState) -> dict:
            text = ""
            async for chunk in llm.astream([HumanMessage(content="Bonjour")]):
                text += chunk.content
            return {"answer": text}

        tracker = TokenUsageTracker()
        async for _ in one_node_graph(node).astream(
            {"answer": "", "messages": []}, stream_mode="messages", config=tracker.config
        ):
            pass

        assert (tracker.input_tokens, tracker.output_tokens) == (120, 30)
        assert tracker.calls == 1

    async def test_a_call_behind_an_output_parser_is_counted(self):
        # The scorer and the recommender: only the parsed JSON comes out of the
        # chain, so the usage is out of reach for the code that makes the call.
        chain = FakeChat() | JsonOutputParser()

        async def node(state: NodeState) -> dict:
            parsed = await chain.ainvoke([HumanMessage(content="Note ce CV")])
            return {"answer": str(parsed["score"])}

        tracker = TokenUsageTracker()
        final = await one_node_graph(node).ainvoke(
            {"answer": "", "messages": []}, config=tracker.config
        )

        assert final["answer"] == "7"
        assert (tracker.input_tokens, tracker.output_tokens) == (120, 30)

    async def test_every_call_of_a_pipeline_is_summed(self):
        scorer = FakeChat() | JsonOutputParser()
        recommender = (
            FakeChat(
                reply='[{"title": "Docker"}]',
                usage=UsageMetadata(input_tokens=200, output_tokens=80, total_tokens=280),
            )
            | JsonOutputParser()
        )

        async def node(state: NodeState) -> dict:
            await scorer.ainvoke("score")
            await recommender.ainvoke("recommend")
            return {"answer": "done"}

        tracker = TokenUsageTracker()
        await one_node_graph(node).ainvoke({"answer": "", "messages": []}, config=tracker.config)

        assert tracker.calls == 2
        assert (tracker.input_tokens, tracker.output_tokens, tracker.total_tokens) == (
            320,
            110,
            430,
        )

    async def test_a_model_that_reports_no_usage_stays_unreported(self):
        tracker = TokenUsageTracker()

        await FakeChat(usage=None).ainvoke("Bonjour", config=tracker.config)

        assert tracker.calls == 1
        assert not tracker.reported

    async def test_langchains_stock_handler_loses_a_response_with_no_model_name(self):
        # Why there is a handler of our own: the stock one needs `model_name`,
        # which ChatOllama does not set. Both see the same call here.
        stock = UsageMetadataCallbackHandler()
        ours = TokenUsageTracker()

        await FakeChat().ainvoke("Bonjour", config={"callbacks": [stock, ours]})

        assert stock.usage_metadata == {}
        assert ours.total_tokens == 150


# ---------------------------------------------------------------------------
# What is written to the logs
# ---------------------------------------------------------------------------


class TestLogging:
    def test_the_console_line_carries_the_numbers(self):
        tracker = TokenUsageTracker()
        tracker.on_llm_end(result_with(USAGE))
        logger = RecordingLogger()

        tracker.log(logger, "chat", provider="ollama", model="gemma4:e4b", conversation_id="c1")

        message, extra = logger.records[0]
        assert message == "Tokens [chat] ollama/gemma4:e4b — in 120 | out 30 | total 150 | 1 call"
        # And the same figures as fields, so they can be queried in the JSON log.
        assert extra["input_tokens"] == 120
        assert extra["output_tokens"] == 30
        assert extra["total_tokens"] == 150
        assert extra["usage_reported"] is True
        assert extra["conversation_id"] == "c1"
        assert extra["scope"] == "chat"

    def test_an_unreported_usage_says_so_instead_of_logging_zeros(self):
        tracker = TokenUsageTracker()
        tracker.on_llm_end(result_with(None))
        logger = RecordingLogger()

        tracker.log(logger, "analysis", provider="openrouter", model="x/y")

        message, extra = logger.records[0]
        assert "usage not reported by the provider" in message
        assert extra["usage_reported"] is False

    def test_nothing_is_logged_when_no_model_was_reached(self):
        logger = RecordingLogger()

        TokenUsageTracker().log(logger, "chat", provider="ollama", model="m")

        assert logger.records == []


# ---------------------------------------------------------------------------
# Asking the provider for it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider", ["openai", "openrouter"])
def test_openai_compatible_providers_are_asked_for_the_usage_while_streaming(provider):
    # LangChain turns it on by itself only for the default OpenAI endpoint;
    # OpenRouter has its own base_url, so without it the stream carries no usage.
    llm = ProviderService.get_llm(provider, "some/model", "sk-test")

    assert llm.stream_usage is True
