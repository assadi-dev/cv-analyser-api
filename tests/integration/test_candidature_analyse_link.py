"""
Creating a candidature from an analysis gives it its own copy of the analysis.

One analysis record per candidature, even for the same offer: scores,
recommendations and the chat conversation are copied at that moment, never
shared. Nothing done later on one side — a new message, a new analysis — can
change the other.
"""

import uuid

import pytest
from sqlalchemy import func, select

from app.core.exceptions import NotFoundError
from app.models.analyse import Analyse
from app.models.candidature import Candidature
from app.models.chat_conversation import ChatConversation
from app.repositories.analyse_repo import AnalyseRepository
from app.repositories.candidature_repo import CandidatureRepository
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.schemas.candidature import CandidatureCreate, CandidatureDetail
from app.services.candidature_services import CandidatureService

OFFER = "Développeur IA agentique — Python, LangChain, FastAPI."
RECOMMENDATIONS = [
    {
        "type": "warning",
        "title": "ATS",
        "description": "Ajoutez les mots-clés manquants.",
        "impact": "high",
    },
]
EXCHANGE = [
    ("user", "Que dois-je améliorer ?"),
    ("assistant", "Votre stack est alignée, mais le CV manque de mots-clés."),
]


def new_candidature(**overrides) -> CandidatureCreate:
    return CandidatureCreate(
        **{"company_name": "Datameid", "job_title": "Dev IA", "job_description": OFFER, **overrides}
    )


async def analysis_for(db_session, user, *, chat: bool = False) -> Analyse:
    """A standalone analysis, optionally with a chat started on it."""
    conversation_id = None
    if chat:
        conversation = ChatConversation(
            user_id=user.id,
            title=EXCHANGE[0][1],
            cv_text="CV",
            job_description=OFFER,
            score_global=70,
            recommandations=RECOMMENDATIONS,
        )
        db_session.add(conversation)
        await db_session.flush()
        conversation_id = conversation.id
        repo = ChatConversationRepository(db_session)
        for role, content in EXCHANGE:
            await repo.add_message(conversation.id, role=role, content=content)
        await repo.touch(conversation, message_delta=len(EXCHANGE))

    return await AnalyseRepository(db_session).create_analyse(
        user_id=user.id,
        job_description=OFFER,
        cv_text="CV",
        score_global=70,
        score_ats=32,
        status="completed",
        keywords_missing=["agents"],
        recommandations=RECOMMENDATIONS,
        conversation_id=conversation_id,
    )


async def create_from(db_session, user, analyse):
    return await CandidatureService(db_session).create_candidature(
        new_candidature(analyse_id=analyse.id), user.id
    )


async def messages_of(db_session, conversation_id):
    items, _ = await ChatConversationRepository(db_session).list_messages(conversation_id)
    return [(m.role, m.content) for m in items]


async def count(db_session, model, **filters) -> int:
    query = select(func.count()).select_from(model)
    for column, value in filters.items():
        query = query.where(getattr(model, column) == value)
    return await db_session.scalar(query)


async def test_the_candidature_gets_its_own_copy_of_the_analysis(db_session, test_user):
    source = await analysis_for(db_session, test_user)

    created = await create_from(db_session, test_user, source)

    assert created.analyse_id is not None
    assert created.analyse_id != source.id
    stored = await CandidatureRepository(db_session).get_by_user_and_id(test_user.id, created.id)
    assert stored is not None
    # What the Analyser reads back when the candidature is opened.
    assert CandidatureDetail.model_validate(stored).analyse_id == created.analyse_id

    copy = await AnalyseRepository(db_session).get_for_candidature(created.id)
    assert copy is not None
    assert (copy.user_id, copy.job_description, copy.cv_text) == (test_user.id, OFFER, "CV")
    assert (copy.score_global, copy.score_ats) == (70, 32)
    assert copy.recommandations == RECOMMENDATIONS
    assert copy.keywords_missing == ["agents"]


async def test_the_original_analysis_is_left_as_it_was(db_session, test_user):
    source = await analysis_for(db_session, test_user, chat=True)
    conversation_id = source.conversation_id

    await create_from(db_session, test_user, source)

    assert await AnalyseRepository(db_session).get_by_id(source.id) is not None
    assert source.conversation_id == conversation_id
    assert await messages_of(db_session, conversation_id) == EXCHANGE
    # Still standalone: no candidature points at it.
    assert await count(db_session, Candidature, analyse_id=source.id) == 0


async def test_the_conversation_is_copied_with_its_messages(db_session, test_user):
    source = await analysis_for(db_session, test_user, chat=True)

    created = await create_from(db_session, test_user, source)

    copy = await AnalyseRepository(db_session).get_for_candidature(created.id)
    assert copy is not None
    assert copy.conversation_id is not None
    assert copy.conversation_id != source.conversation_id

    conversation = await ChatConversationRepository(db_session).get_for_user(
        copy.conversation_id, test_user.id
    )
    assert conversation is not None
    assert conversation.title == EXCHANGE[0][1]
    assert conversation.message_count == len(EXCHANGE)
    assert conversation.recommandations == RECOMMENDATIONS
    assert await messages_of(db_session, copy.conversation_id) == EXCHANGE


async def test_a_message_sent_later_on_one_side_never_reaches_the_other(db_session, test_user):
    source = await analysis_for(db_session, test_user, chat=True)
    created = await create_from(db_session, test_user, source)
    copy = await AnalyseRepository(db_session).get_for_candidature(created.id)
    assert copy is not None and copy.conversation_id is not None
    chat = ChatConversationRepository(db_session)

    await chat.add_message(source.conversation_id, role="user", content="Et pour le salaire ?")
    await chat.add_message(copy.conversation_id, role="user", content="Et pour le télétravail ?")

    assert await messages_of(db_session, source.conversation_id) == [
        *EXCHANGE, ("user", "Et pour le salaire ?"),
    ]
    assert await messages_of(db_session, copy.conversation_id) == [
        *EXCHANGE, ("user", "Et pour le télétravail ?"),
    ]


async def test_the_same_analysis_added_twice_gives_two_independent_records(db_session, test_user):
    # Same offer, same analysis, two candidatures: nothing is shared between them.
    source = await analysis_for(db_session, test_user, chat=True)

    first = await create_from(db_session, test_user, source)
    second = await create_from(db_session, test_user, source)

    repo = AnalyseRepository(db_session)
    first_copy = await repo.get_for_candidature(first.id)
    second_copy = await repo.get_for_candidature(second.id)
    assert first_copy is not None and second_copy is not None
    assert len({source.id, first_copy.id, second_copy.id}) == 3
    assert len({source.conversation_id, first_copy.conversation_id, second_copy.conversation_id}) == 3
    assert first.id != second.id


async def test_an_analysis_without_a_conversation_is_copied_without_one(db_session, test_user):
    source = await analysis_for(db_session, test_user)

    created = await create_from(db_session, test_user, source)

    copy = await AnalyseRepository(db_session).get_for_candidature(created.id)
    assert copy is not None
    assert copy.conversation_id is None


async def test_a_candidature_without_analysis_is_unchanged(db_session, test_user):
    created = await CandidatureService(db_session).create_candidature(
        new_candidature(), test_user.id
    )

    assert created.analyse_id is None
    assert await AnalyseRepository(db_session).get_for_candidature(created.id) is None
    assert await count(db_session, Analyse, user_id=test_user.id) == 0


async def test_someone_elses_analysis_is_refused_and_nothing_is_created(
    db_session, test_user, other_user
):
    foreign = await analysis_for(db_session, other_user, chat=True)

    with pytest.raises(NotFoundError):
        await create_from(db_session, test_user, foreign)

    assert await count(db_session, Candidature, user_id=test_user.id) == 0
    # Nothing was copied for the caller either — not the analysis, not the chat.
    assert await count(db_session, Analyse, user_id=test_user.id) == 0
    assert await count(db_session, ChatConversation, user_id=test_user.id) == 0


async def test_an_unknown_analysis_is_refused(db_session, test_user):
    with pytest.raises(NotFoundError):
        await CandidatureService(db_session).create_candidature(
            new_candidature(analyse_id=uuid.uuid4()), test_user.id
        )
