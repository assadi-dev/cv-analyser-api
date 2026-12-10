"""
The pure rules of chat compaction: what gets summarized, what a summary may
claim, and how it is merged and rendered. No database and no model.

The point of most of these is the same: a summary the assistant will later hold
as fact must never say more than the messages it was drawn from.
"""

import pytest

from app.core.config import settings
from app.models.chat_message import ChatMessage
from app.services.chat_compaction_service import (
    MAX_ITEM_CHARS,
    MAX_ITEMS_PER_SECTION,
    ChatCompactionService,
    ConversationSummary,
    LLMTarget,
    SummaryItem,
    estimate_tokens,
    fit_history,
    merge_summaries,
    render_summary,
    select_span,
    unsupported_terms,
    validate_delta,
)


def msg(seq: int, role: str, content: str, *, partial: bool = False) -> ChatMessage:
    return ChatMessage(seq=seq, role=role, content=content, is_partial=partial)


def thread_of(count: int, content: str = "x" * 35) -> list[ChatMessage]:
    """user, assistant, user, ... starting at seq 0."""
    return [msg(i, "user" if i % 2 == 0 else "assistant", content) for i in range(count)]


def summary_of(**sections: list[str]) -> ConversationSummary:
    return ConversationSummary(
        **{name: [SummaryItem(text=t) for t in texts] for name, texts in sections.items()}
    )


# ---------------------------------------------------------------------------
# Sizing
# ---------------------------------------------------------------------------
def test_an_empty_text_costs_nothing_and_a_longer_one_costs_more():
    assert estimate_tokens("") == 0
    assert estimate_tokens("x" * 35) == 10
    assert estimate_tokens("x" * 36) == 11


def test_history_that_fits_is_kept_whole():
    history = thread_of(4)

    assert fit_history(history, 10_000) == history


def test_history_over_budget_loses_its_oldest_messages_first():
    history = thread_of(5)  # 10 tokens + 4 framing each

    kept = fit_history(history, 30)

    assert [m.seq for m in kept] == [3, 4]


def test_the_newest_message_is_kept_even_when_it_alone_is_over_budget():
    assert [m.seq for m in fit_history(thread_of(3), 1)] == [2]
    assert [m.seq for m in fit_history(thread_of(3), -500)] == [2]


def test_no_history_stays_no_history():
    assert fit_history([], 100) == []


# ---------------------------------------------------------------------------
# What a run summarizes
# ---------------------------------------------------------------------------
def test_a_short_thread_has_nothing_to_summarize():
    assert select_span(thread_of(6), keep=6, max_tokens=10_000) == []
    assert select_span(thread_of(3), keep=6, max_tokens=10_000) == []


def test_the_most_recent_messages_are_never_part_of_the_span():
    span = select_span(thread_of(10), keep=4, max_tokens=10_000)

    assert [m.seq for m in span] == [0, 1, 2, 3, 4, 5]
    assert all(m.seq < 6 for m in span)


def test_the_span_ends_on_an_answer_so_a_question_is_not_parted_from_it():
    # keep=3 would end the span on seq 6, a question; its answer (seq 7) stays
    # in the window, so the question has to stay with it.
    span = select_span(thread_of(10), keep=3, max_tokens=10_000)

    assert span[-1].role == "assistant"
    assert [m.seq for m in span] == [0, 1, 2, 3, 4, 5]


def test_a_run_reads_no_more_than_its_token_budget():
    span = select_span(thread_of(20), keep=2, max_tokens=30)  # 14 tokens a message

    assert [m.seq for m in span] == [0, 1]


def test_a_run_always_takes_at_least_one_message_however_big():
    huge = [msg(0, "user", "x" * 100_000), msg(1, "assistant", "ok")] + thread_of(10)[2:]

    span = select_span(huge, keep=2, max_tokens=10)

    assert [m.seq for m in span][:1] == [0]


# ---------------------------------------------------------------------------
# Grounding: a summary may only state what the messages contain
# ---------------------------------------------------------------------------
def test_a_figure_that_is_not_in_the_source_is_caught():
    missing = unsupported_terms("Le candidat a 8 ans d'expérience.", "J'ai 5 ans d'expérience.")

    assert missing == ["8"]


def test_a_figure_that_is_in_the_source_passes_whatever_its_decimal_mark():
    assert unsupported_terms("Salaire visé : 2,5 k€.", "Je vise 2.5 k€.") == []
    assert unsupported_terms("Score de 62.", "Votre score est 62 sur 100.") == []


def test_a_figure_is_not_matched_inside_a_longer_number():
    # "5" must not be backed by "2025".
    assert unsupported_terms("Le candidat a 5 ans.", "Depuis 2025.") == ["5"]


def test_a_technology_the_candidate_never_mentioned_is_caught():
    missing = unsupported_terms(
        "Le candidat maîtrise Kubernetes et Docker.", "Je connais Docker et Python."
    )

    assert missing == ["Kubernetes"]


def test_names_are_matched_whatever_their_case_and_as_a_part_of_a_longer_word():
    assert unsupported_terms("Il a conseillé Docker.", "ajoutez un DOCKERFILE") == []


def test_the_first_word_of_a_sentence_is_not_a_name():
    # Capitalized by grammar, absent from the source: must not count as invented.
    assert unsupported_terms("Candidate asked about it. Then left.", "il a posé une question") == []


def test_a_plain_summary_with_nothing_checkable_passes():
    assert unsupported_terms("Le candidat veut améliorer son profil.", "") == []


def test_the_apps_own_vocabulary_is_not_a_claim_to_verify():
    # "CV" and "ATS" are what every thread here is about, said or not.
    assert unsupported_terms("Le candidat veut un meilleur CV et score ATS.", "mon profil") == []


# ---------------------------------------------------------------------------
# Keeping only what the excerpt supports
# ---------------------------------------------------------------------------
SPAN = [
    msg(0, "user", "J'ai 5 ans d'expérience en Python."),
    msg(1, "assistant", "Ajoutez Docker, présent dans 3 offres sur 4."),
]


def test_items_backed_by_the_messages_they_cite_are_kept():
    raw = ConversationSummary(
        candidate_facts=[SummaryItem(text="Le candidat a 5 ans de Python.", sources=[0])],
        advice=[SummaryItem(text="Il faut ajouter Docker, dans 3 offres.", sources=[1])],
    )

    cleaned, rejected = validate_delta(raw, SPAN)

    assert [i.text for i in cleaned.candidate_facts] == ["Le candidat a 5 ans de Python."]
    assert [i.text for i in cleaned.advice] == ["Il faut ajouter Docker, dans 3 offres."]
    assert rejected == []


def test_an_invented_figure_is_dropped_and_reported():
    raw = ConversationSummary(
        candidate_facts=[SummaryItem(text="Le candidat a 8 ans de Python.", sources=[0])]
    )

    cleaned, rejected = validate_delta(raw, SPAN)

    assert cleaned.is_empty()
    assert len(rejected) == 1 and "8" in rejected[0]


def test_a_fact_is_checked_against_the_message_it_cites_not_the_whole_excerpt():
    # "Docker" is in the excerpt, but message 0 — the one cited — never says it.
    raw = ConversationSummary(
        candidate_facts=[SummaryItem(text="Le candidat connaît Docker.", sources=[0])]
    )

    cleaned, _ = validate_delta(raw, SPAN)

    assert cleaned.is_empty()


def test_an_item_citing_a_message_outside_the_excerpt_is_dropped():
    raw = ConversationSummary(
        goals=[SummaryItem(text="Le candidat veut changer de poste.", sources=[0, 42])]
    )

    cleaned, rejected = validate_delta(raw, SPAN)

    assert cleaned.is_empty()
    assert "outside the excerpt" in rejected[0]


def test_an_item_without_sources_is_checked_against_the_messages_of_its_own_side():
    # A model that forgets to cite is not a model that lies.
    grounded = ConversationSummary(advice=[SummaryItem(text="Ajouter Docker.")])
    invented = ConversationSummary(advice=[SummaryItem(text="Ajouter Terraform.")])

    assert not validate_delta(grounded, SPAN)[0].is_empty()
    assert validate_delta(invented, SPAN)[0].is_empty()


def test_open_points_may_come_from_either_side_of_the_conversation():
    raw = ConversationSummary(open_points=[SummaryItem(text="Vérifier Docker pour 5 ans.")])

    assert not validate_delta(raw, SPAN)[0].is_empty()


def test_a_fact_filed_under_the_candidate_must_cite_something_the_candidate_said():
    # True to the messages, but it is the assistant who said it: stored as a
    # candidate fact, the assistant would later believe the candidate claimed it.
    raw = ConversationSummary(
        candidate_facts=[SummaryItem(text="Le candidat connaît Docker.", sources=[1])]
    )

    cleaned, rejected = validate_delta(raw, SPAN)

    assert cleaned.is_empty()
    assert "cites no message from the user" in rejected[0]


def test_advice_must_cite_something_the_assistant_said():
    raw = ConversationSummary(
        advice=[SummaryItem(text="Il faut mentionner 5 ans de Python.", sources=[0])]
    )

    assert validate_delta(raw, SPAN)[0].is_empty()


def test_one_message_from_the_right_speaker_is_enough_when_several_are_cited():
    raw = ConversationSummary(
        candidate_facts=[SummaryItem(text="Le candidat a 5 ans de Python.", sources=[0, 1])]
    )

    assert not validate_delta(raw, SPAN)[0].is_empty()


def test_an_uncited_fact_is_checked_against_what_the_candidate_said_not_the_assistant():
    # "Docker" is in the excerpt, but only in the assistant's message.
    raw = ConversationSummary(candidate_facts=[SummaryItem(text="Le candidat connaît Docker.")])

    assert validate_delta(raw, SPAN)[0].is_empty()


def test_items_are_tidied_before_they_are_stored():
    raw = ConversationSummary(
        goals=[
            SummaryItem(text="  Le   candidat\nveut   un poste.  "),
            SummaryItem(text="   "),
            SummaryItem(text="Le candidat " + "veut " * 200),
        ]
    )

    cleaned, _ = validate_delta(raw, SPAN)

    assert cleaned.goals[0].text == "Le candidat veut un poste."
    assert len(cleaned.goals) == 2
    assert len(cleaned.goals[1].text) <= MAX_ITEM_CHARS


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------
def test_new_items_go_after_the_stored_ones_which_are_left_untouched():
    stored = summary_of(goals=["Premier objectif."], advice=["Premier conseil."])
    delta = summary_of(goals=["Deuxième objectif."], open_points=["Une question."])

    merged = merge_summaries(stored, delta)

    assert [i.text for i in merged.goals] == ["Premier objectif.", "Deuxième objectif."]
    assert [i.text for i in merged.advice] == ["Premier conseil."]
    assert [i.text for i in merged.open_points] == ["Une question."]


def test_an_item_already_stored_is_not_added_twice():
    stored = summary_of(goals=["Le candidat veut un poste."])
    delta = summary_of(goals=["  le candidat  VEUT un poste. "])

    assert len(merge_summaries(stored, delta).goals) == 1


def test_a_full_section_loses_its_oldest_items_so_the_summary_stays_bounded():
    stored = summary_of(advice=[f"Conseil {i}." for i in range(MAX_ITEMS_PER_SECTION)])
    delta = summary_of(advice=["Conseil neuf."])

    advice = [i.text for i in merge_summaries(stored, delta).advice]

    assert len(advice) == MAX_ITEMS_PER_SECTION
    assert advice[0] == "Conseil 1."
    assert advice[-1] == "Conseil neuf."


# ---------------------------------------------------------------------------
# Reading what a model sends
# ---------------------------------------------------------------------------
def test_a_bare_string_is_read_as_an_item():
    summary = ConversationSummary.model_validate({"goals": ["Trouver un poste."]})

    assert summary.goals[0].text == "Trouver un poste."
    assert summary.goals[0].sources == []


@pytest.mark.parametrize(
    ("given", "expected"),
    [([3, 5], [3, 5]), (["#12"], [12]), (["msg 4-5"], [4, 5]), ("3", []), (None, []), ([True], [])],
)
def test_sources_are_read_whatever_way_the_model_writes_them(given, expected):
    item = SummaryItem.model_validate({"text": "x", "sources": given})

    assert item.sources == expected


# ---------------------------------------------------------------------------
# What goes into the prompt
# ---------------------------------------------------------------------------
def test_no_summary_renders_as_nothing():
    assert render_summary(None) == ""
    assert render_summary({}) == ""
    assert render_summary(ConversationSummary().model_dump()) == ""


def test_only_the_sections_that_have_items_are_rendered():
    stored = summary_of(goals=["Trouver un poste."], open_points=["Quel salaire ?"]).model_dump()

    rendered = render_summary(stored)

    assert "- Trouver un poste." in rendered
    assert "- Quel salaire ?" in rendered
    assert "Advice and conclusions" not in rendered


def test_a_stored_summary_that_cannot_be_read_is_ignored_not_fatal():
    assert render_summary({"goals": "not a list"}) == ""


# ---------------------------------------------------------------------------
# When to compact
# ---------------------------------------------------------------------------
def test_compaction_starts_at_the_trigger_share_of_the_budget(monkeypatch):
    monkeypatch.setattr(settings, "chat_compaction_enabled", True)
    monkeypatch.setattr(settings, "chat_context_budget_tokens", 1_000)
    monkeypatch.setattr(settings, "chat_compaction_trigger_ratio", 0.7)

    assert ChatCompactionService.should_compact(699) is False
    assert ChatCompactionService.should_compact(700) is True


def test_compaction_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(settings, "chat_compaction_enabled", False)

    assert ChatCompactionService.should_compact(10**9) is False


def test_the_api_key_never_shows_in_a_repr():
    target = LLMTarget(provider="openai", model="gpt-4o", api_key="sk-secret-value")

    assert "sk-secret-value" not in repr(target)
