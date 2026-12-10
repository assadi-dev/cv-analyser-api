"""
Compaction of a long thread, end to end: the summary a run stores, what it is
allowed to say, what happens when the model fails, and what the next turn then
sends to the model.

The summarizer is a script (no real model); the database is the real one, rolled
back after each test.
"""

import json

import pytest
from langchain_core.messages import AIMessage
from langchain_core.messages.ai import UsageMetadata

from app.agents.agent_chat import build_system_prompt
from app.core.config import settings
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.services import chat_agent_services, chat_compaction_service
from app.services.chat_agent_services import ChatAgentService
from app.services.chat_compaction_service import (
    ChatCompactionService,
    ConversationSummary,
    LLMTarget,
    SummaryItem,
    estimate_tokens,
    load_summary,
)
from tests.integration.test_chat_reasoning import QUESTION, SameSession, ScriptedGraph, answer
from tests.integration.test_chat_reasoning import thread as chat_thread  # noqa: F401  (a fixture)

TARGET = LLMTarget(provider="ollama", model="gemma4:e4b", api_key="sk-test", base_url="http://x")

# seq 0 is QUESTION, stored by the fixture. The rest of a six-message exchange:
EXCHANGE = [
    "Ajoutez Docker, présent dans 3 offres sur 4.",  # 1 assistant
    "J'ai 5 ans d'expérience en Python.",  # 2 user
    "Mettez en avant vos 5 ans de Python.",  # 3 assistant
    "Et pour la lettre de motivation ?",  # 4 user
    "Citez Docker et votre projet Airbus.",  # 5 assistant
]

GOOD_SUMMARY = {
    "goals": [{"text": "Le candidat cherche le mot-clé à ajouter en priorité.", "sources": [0]}],
    "advice": [{"text": "L'assistant a conseillé d'ajouter Docker, dans 3 offres.", "sources": [1]}],
    "candidate_facts": [{"text": "Le candidat a 5 ans d'expérience en Python.", "sources": [2]}],
    "open_points": [],
}


class FakeSummarizer:
    """Answers with each reply in turn: a JSON-able dict, a raw string, or an error to raise."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[list] = []

    async def ainvoke(self, messages, config=None):
        self.calls.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return AIMessage(content=reply if isinstance(reply, str) else json.dumps(reply))

    def transcript(self, call: int = 0) -> str:
        return self.calls[call][1].content


def service_with(summarizer: FakeSummarizer) -> tuple[ChatCompactionService, list[dict]]:
    factory_calls: list[dict] = []

    def factory(**kwargs):
        factory_calls.append(kwargs)
        return summarizer

    return ChatCompactionService(llm_factory=factory), factory_calls


@pytest.fixture
def long_thread(chat_thread, monkeypatch):  # noqa: F811  (the imported fixture)
    """Six messages in the database; compaction keeps the last two word for word."""
    monkeypatch.setattr(chat_compaction_service, "AsyncSessionFactory", SameSession(chat_thread.db))
    monkeypatch.setattr(settings, "chat_compaction_keep_messages", 2)
    return chat_thread


async def add_messages(thread, texts: list[str], *, first_role: str) -> None:
    repo = ChatConversationRepository(thread.db)
    roles = ["user", "assistant"] if first_role == "user" else ["assistant", "user"]
    for i, text in enumerate(texts):
        await repo.add_message(thread.conversation.id, role=roles[i % 2], content=text)


async def fill_exchange(thread) -> None:
    await add_messages(thread, EXCHANGE, first_role="assistant")


async def stored(thread):
    await thread.db.refresh(thread.conversation)
    return thread.conversation


# ---------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------
async def test_a_run_stores_the_summary_and_moves_the_cursor(long_thread):
    await fill_exchange(long_thread)
    summarizer = FakeSummarizer(GOOD_SUMMARY)
    service, _ = service_with(summarizer)

    assert await service.compact(long_thread.conversation.id, TARGET) is True

    conversation = await stored(long_thread)
    assert conversation.summarized_up_to_seq == 3
    summary = load_summary(conversation.summary)
    assert [i.text for i in summary.candidate_facts] == ["Le candidat a 5 ans d'expérience en Python."]
    assert [i.text for i in summary.advice] == ["L'assistant a conseillé d'ajouter Docker, dans 3 offres."]


async def test_compacting_never_deletes_or_edits_a_message(long_thread):
    await fill_exchange(long_thread)
    repo = ChatConversationRepository(long_thread.db)
    before, _ = await repo.list_messages(long_thread.conversation.id)
    service, _ = service_with(FakeSummarizer(GOOD_SUMMARY))

    await service.compact(long_thread.conversation.id, TARGET)

    after, total = await repo.list_messages(long_thread.conversation.id)
    assert total == 6
    assert [(m.seq, m.role, m.content) for m in after] == [
        (m.seq, m.role, m.content) for m in before
    ]


async def test_the_most_recent_messages_are_never_shown_to_the_summarizer(long_thread):
    await fill_exchange(long_thread)
    summarizer = FakeSummarizer(GOOD_SUMMARY)
    service, _ = service_with(summarizer)

    await service.compact(long_thread.conversation.id, TARGET)

    transcript = summarizer.transcript()
    assert "[#0 candidate]" in transcript and "[#3 assistant]" in transcript
    assert "#4" not in transcript and "#5" not in transcript
    assert "lettre de motivation" not in transcript


async def test_the_summarizer_is_asked_for_extraction_not_creativity(long_thread):
    await fill_exchange(long_thread)
    service, factory_calls = service_with(FakeSummarizer(GOOD_SUMMARY))

    await service.compact(long_thread.conversation.id, TARGET)

    [call] = factory_calls
    assert call["temperature"] == 0.0
    assert call["reasoning"] is False
    assert (call["provider"], call["model"], call["api_key"]) == ("ollama", "gemma4:e4b", "sk-test")


async def test_the_cv_and_the_offer_are_never_given_to_the_summarizer(long_thread):
    await fill_exchange(long_thread)
    summarizer = FakeSummarizer(GOOD_SUMMARY)
    service, _ = service_with(summarizer)

    await service.compact(long_thread.conversation.id, TARGET)

    everything = " ".join(m.content for m in summarizer.calls[0])
    assert long_thread.conversation.cv_text not in everything
    assert long_thread.conversation.job_description not in everything


# ---------------------------------------------------------------------------
# Hallucinations never reach the stored summary
# ---------------------------------------------------------------------------
async def test_invented_figures_and_names_are_left_out_of_the_summary(long_thread):
    await fill_exchange(long_thread)
    lying = {
        **GOOD_SUMMARY,
        "candidate_facts": [
            {"text": "Le candidat a 5 ans d'expérience en Python.", "sources": [2]},
            {"text": "Le candidat a 8 ans d'expérience en Python.", "sources": [2]},
            {"text": "Le candidat maîtrise Kubernetes.", "sources": [2]},
        ],
        "advice": [
            *GOOD_SUMMARY["advice"],
            {"text": "L'assistant a promis un score de 95.", "sources": [1]},
            {"text": "L'assistant a cité un message qui n'existe pas.", "sources": [99]},
        ],
    }
    service, _ = service_with(FakeSummarizer(lying))

    await service.compact(long_thread.conversation.id, TARGET)

    summary = load_summary((await stored(long_thread)).summary)
    assert [i.text for i in summary.candidate_facts] == ["Le candidat a 5 ans d'expérience en Python."]
    assert [i.text for i in summary.advice] == ["L'assistant a conseillé d'ajouter Docker, dans 3 offres."]


async def test_the_cursor_still_moves_when_nothing_in_the_excerpt_could_be_verified(long_thread):
    # Left where it was, the same excerpt would be re-read, and re-paid for, every turn.
    await fill_exchange(long_thread)
    all_invented = {"goals": [{"text": "Le candidat veut 12 entretiens.", "sources": [0]}]}
    service, _ = service_with(FakeSummarizer(all_invented))

    assert await service.compact(long_thread.conversation.id, TARGET) is True

    conversation = await stored(long_thread)
    assert conversation.summarized_up_to_seq == 3
    assert load_summary(conversation.summary).is_empty()


# ---------------------------------------------------------------------------
# Failing is a no-op
# ---------------------------------------------------------------------------
async def test_an_answer_that_is_not_json_is_asked_for_again_once(long_thread):
    await fill_exchange(long_thread)
    summarizer = FakeSummarizer("Voici le résumé : ...", GOOD_SUMMARY)
    service, _ = service_with(summarizer)

    assert await service.compact(long_thread.conversation.id, TARGET) is True

    assert len(summarizer.calls) == 2
    assert (await stored(long_thread)).summarized_up_to_seq == 3


async def test_a_json_answer_of_the_wrong_shape_counts_as_unusable(long_thread):
    await fill_exchange(long_thread)
    summarizer = FakeSummarizer(["a", "list"], {"goals": "not a list"})
    service, _ = service_with(summarizer)

    assert await service.compact(long_thread.conversation.id, TARGET) is False

    assert len(summarizer.calls) == 2


async def test_two_unusable_answers_leave_the_thread_exactly_as_it_was(long_thread):
    await fill_exchange(long_thread)
    service, _ = service_with(FakeSummarizer("pas du json", "toujours pas"))

    assert await service.compact(long_thread.conversation.id, TARGET) is False

    conversation = await stored(long_thread)
    assert conversation.summary is None
    assert conversation.summarized_up_to_seq is None


async def test_a_provider_error_is_swallowed_and_changes_nothing(long_thread):
    await fill_exchange(long_thread)
    service, _ = service_with(FakeSummarizer(RuntimeError("401: bad key")))

    assert await service.compact(long_thread.conversation.id, TARGET) is False

    conversation = await stored(long_thread)
    assert (conversation.summary, conversation.summarized_up_to_seq) == (None, None)


async def test_a_short_thread_is_left_alone_without_calling_the_model(long_thread):
    await add_messages(long_thread, ["Une réponse."], first_role="assistant")  # 2 messages in all
    summarizer = FakeSummarizer()
    service, factory_calls = service_with(summarizer)

    assert await service.compact(long_thread.conversation.id, TARGET) is False

    assert summarizer.calls == [] and factory_calls == []


async def test_a_thread_already_being_compacted_is_not_started_twice(long_thread):
    await fill_exchange(long_thread)
    summarizer = FakeSummarizer(GOOD_SUMMARY)
    service, _ = service_with(summarizer)
    chat_compaction_service._in_flight.add(long_thread.conversation.id)
    try:
        assert await service.compact(long_thread.conversation.id, TARGET) is False
    finally:
        chat_compaction_service._in_flight.discard(long_thread.conversation.id)

    assert summarizer.calls == []


async def test_a_run_is_released_after_it_so_the_next_one_can_start(long_thread):
    await fill_exchange(long_thread)
    service, _ = service_with(FakeSummarizer(RuntimeError("boom")))

    await service.compact(long_thread.conversation.id, TARGET)

    assert long_thread.conversation.id not in chat_compaction_service._in_flight


# ---------------------------------------------------------------------------
# Later runs add to the summary, they do not rewrite it
# ---------------------------------------------------------------------------
async def test_a_later_run_adds_to_the_summary_and_never_re_reads_it(long_thread):
    await fill_exchange(long_thread)
    first = FakeSummarizer(GOOD_SUMMARY)
    await service_with(first)[0].compact(long_thread.conversation.id, TARGET)

    await add_messages(
        long_thread,
        ["Je vise 45 k€.", "Notez ce salaire.", "Merci.", "De rien."],
        first_role="user",
    )
    second = FakeSummarizer(
        {"candidate_facts": [{"text": "Le candidat vise 45 k€.", "sources": [6]}]}
    )
    assert await service_with(second)[0].compact(long_thread.conversation.id, TARGET) is True

    conversation = await stored(long_thread)
    summary = load_summary(conversation.summary)
    # What the first run stored is still there, word for word...
    assert summary.candidate_facts[0].text == "Le candidat a 5 ans d'expérience en Python."
    assert summary.advice[0].text == "L'assistant a conseillé d'ajouter Docker, dans 3 offres."
    # ...the new fact follows it...
    assert summary.candidate_facts[1].text == "Le candidat vise 45 k€."
    # ...and the second run only ever saw the messages the first did not cover.
    assert "5 ans" not in second.transcript()
    assert "[#4 candidate]" in second.transcript()
    assert conversation.summarized_up_to_seq == 7


async def test_a_run_that_lost_the_race_does_not_overwrite_the_winner(long_thread):
    await fill_exchange(long_thread)
    repo = ChatConversationRepository(long_thread.db)
    winner = ConversationSummary(goals=[SummaryItem(text="Le gagnant.")]).model_dump()
    assert await repo.store_summary(
        long_thread.conversation.id, summary=winner, up_to_seq=3, expected_cursor=None
    )

    # A second run that read the thread before the first one wrote.
    lost = await repo.store_summary(
        long_thread.conversation.id,
        summary=ConversationSummary(goals=[SummaryItem(text="Le perdant.")]).model_dump(),
        up_to_seq=3,
        expected_cursor=None,
    )

    assert lost is False
    assert [i.text for i in load_summary((await stored(long_thread)).summary).goals] == ["Le gagnant."]


# ---------------------------------------------------------------------------
# What the next turn sends to the model
# ---------------------------------------------------------------------------
async def set_summary(thread, *, up_to_seq: int) -> None:
    thread.conversation.summary = GOOD_SUMMARY
    thread.conversation.summarized_up_to_seq = up_to_seq
    await thread.db.flush()


async def run_turn(thread, monkeypatch, graph: ScriptedGraph, question="Dernière question ?") -> int:
    """Answers `question`, stored as a new user message. Returns its seq."""
    thread.with_graph(monkeypatch, graph, can_think=False)
    seq = (await ChatConversationRepository(thread.db).add_message(
        thread.conversation.id, role="user", content=question
    )).seq
    service = ChatAgentService(thread.db)
    _ = [e async for e in service.stream_chat(thread.conversation, question, seq)]
    return seq


async def test_a_compacted_thread_sends_the_recap_and_only_the_messages_after_the_cursor(
    long_thread, monkeypatch
):
    await fill_exchange(long_thread)
    await set_summary(long_thread, up_to_seq=3)
    graph = ScriptedGraph([answer("Oui.")])

    await run_turn(long_thread, monkeypatch, graph)

    assert [m.content for m in graph.state["messages"]] == [EXCHANGE[3], EXCHANGE[4]]
    assert "5 ans d'expérience en Python" in graph.state["summary"]
    # Never twice: summarized messages are not also sent word for word.
    assert not any(EXCHANGE[0] in m.content for m in graph.state["messages"])


async def test_the_prompt_frames_the_recap_as_secondary_to_the_cv_and_the_offer(
    long_thread, monkeypatch
):
    await fill_exchange(long_thread)
    await set_summary(long_thread, up_to_seq=3)
    graph = ScriptedGraph([answer("Oui.")])

    await run_turn(long_thread, monkeypatch, graph)

    prompt = build_system_prompt(graph.state)
    assert "condensed recap" in prompt and "may be incomplete" in prompt
    assert "source of truth" in prompt
    assert "Never reconstruct it" in prompt
    # The facts the model must stay anchored to are still all there, untouched.
    assert "Dev Python" in prompt and "Dev backend Python" in prompt


async def test_a_thread_that_was_never_compacted_gets_the_prompt_it_always_had(
    long_thread, monkeypatch
):
    await fill_exchange(long_thread)
    graph = ScriptedGraph([answer("Oui.")])

    await run_turn(long_thread, monkeypatch, graph)

    assert graph.state["summary"] == ""
    prompt = build_system_prompt(graph.state)
    assert "recap" not in prompt and "source of truth" not in prompt
    assert len(graph.state["messages"]) == 6


async def test_history_is_cut_to_the_token_budget_even_when_there_is_no_summary(
    long_thread, monkeypatch
):
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 1_000)
    monkeypatch.setattr(settings, "chat_reply_reserve_tokens", 0)
    await add_messages(long_thread, ["x" * 700] * 8, first_role="assistant")
    graph = ScriptedGraph([answer("Oui.")])

    await run_turn(long_thread, monkeypatch, graph)

    sent = graph.state["messages"]
    assert 1 <= len(sent) < 9
    # What was cut is the oldest: the question just asked is never the one dropped.
    assert sent[-1].content == "x" * 700
    prompt_tokens = estimate_tokens(build_system_prompt(graph.state))
    assert prompt_tokens <= settings.chat_context_budget_tokens


# ---------------------------------------------------------------------------
# When a turn starts a compaction
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def scheduled(monkeypatch):
    """
    The compactions a turn started, instead of running them.

    Automatic for every test here: a turn that crosses the threshold would
    otherwise start a real one, on the test's session and against a real provider.
    """
    started: list = []

    def run_in_background(coroutine):
        started.append(coroutine.cr_frame.f_locals)
        coroutine.close()

    monkeypatch.setattr(chat_agent_services, "run_in_background", run_in_background)
    return started


async def test_a_turn_close_to_the_budget_starts_a_compaction(long_thread, monkeypatch, scheduled):
    monkeypatch.setattr(settings, "chat_compaction_enabled", True)
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 1_000)
    monkeypatch.setattr(settings, "chat_compaction_trigger_ratio", 0.01)

    await run_turn(long_thread, monkeypatch, ScriptedGraph([answer("Oui.")]))

    [call] = scheduled
    assert call["conversation_id"] == long_thread.conversation.id
    assert call["target"].model == "gemma4:e4b"


async def test_a_turn_far_from_the_budget_does_not(long_thread, monkeypatch, scheduled):
    monkeypatch.setattr(settings, "chat_compaction_enabled", True)
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 10**9)

    await run_turn(long_thread, monkeypatch, ScriptedGraph([answer("Oui.")]))

    assert scheduled == []


async def test_compaction_can_be_switched_off_even_past_the_threshold(
    long_thread, monkeypatch, scheduled
):
    monkeypatch.setattr(settings, "chat_compaction_enabled", False)
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 1_000)
    monkeypatch.setattr(settings, "chat_compaction_trigger_ratio", 0.01)

    await run_turn(long_thread, monkeypatch, ScriptedGraph([answer("Oui.")]))

    assert scheduled == []


async def test_the_size_the_provider_reports_wins_over_our_estimate(
    long_thread, monkeypatch, scheduled
):
    # Our estimate of this prompt is several hundred tokens: over the 100-token
    # threshold. The provider says it read 10, so there is nothing to do.
    monkeypatch.setattr(settings, "chat_compaction_enabled", True)
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 1_000)
    monkeypatch.setattr(settings, "chat_compaction_trigger_ratio", 0.1)
    graph = ScriptedGraph(
        [answer("Oui.")], usage=UsageMetadata(input_tokens=10, output_tokens=1, total_tokens=11)
    )

    await run_turn(long_thread, monkeypatch, graph)

    assert scheduled == []


async def test_a_reported_size_over_the_threshold_starts_a_compaction(
    long_thread, monkeypatch, scheduled
):
    monkeypatch.setattr(settings, "chat_compaction_enabled", True)
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 10_000)
    monkeypatch.setattr(settings, "chat_compaction_trigger_ratio", 0.5)
    graph = ScriptedGraph(
        [answer("Oui.")],
        usage=UsageMetadata(input_tokens=5_200, output_tokens=1, total_tokens=5_201),
    )

    await run_turn(long_thread, monkeypatch, graph)

    assert len(scheduled) == 1


# ---------------------------------------------------------------------------
# Copying a thread
# ---------------------------------------------------------------------------
async def test_a_copied_thread_keeps_its_summary_and_where_it_stops(long_thread):
    await fill_exchange(long_thread)
    await set_summary(long_thread, up_to_seq=3)
    repo = ChatConversationRepository(long_thread.db)
    source = await repo.get_for_user_with_messages(
        long_thread.conversation.id, long_thread.conversation.user_id
    )

    copy = await repo.duplicate(source)

    assert copy.summarized_up_to_seq == 3
    assert copy.summary == GOOD_SUMMARY
    # Independent: changing the copy's summary does not touch the original.
    copy.summary["goals"].clear()
    assert source.summary["goals"] != []
