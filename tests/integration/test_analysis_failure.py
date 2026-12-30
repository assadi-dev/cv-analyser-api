"""An analysis the AI service stopped leaves nothing behind."""

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from app.models.analyse import Analyse
from app.models.candidature import Candidature
from app.models.preference import Preference
from app.repositories.analyse_repo import AnalyseRepository
from app.schemas.analyse import AnalyseRequest
from app.services import analyse_service
from app.services.analyse_service import AnalyseService
from app.services.provider_service import ProviderService

CV = "Développeur Python, 3 ans, Django."
OFFER = "Développeur backend Python — FastAPI, Docker."


class ScriptedGraph:
    def __init__(self, *updates: dict):
        self.updates = updates

    async def astream(self, _state, config=None):
        for update in self.updates:
            yield {"node": update}


PROGRESS = {"type": "progress", "step": "ats", "progress": 35, "data": {}}


@pytest.fixture
async def candidature(db_session, test_user):
    db_session.add(Preference(
        user_id=test_user.id, ai_provider="mistral", ai_model="m",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("k"),
    ))
    earlier = await AnalyseRepository(db_session).create_analyse(
        user_id=test_user.id, job_description=OFFER, score_global=78, status="completed"
    )
    row = Candidature(
        user_id=test_user.id, company_name="Lumeo", job_title="Dev", analyse_id=earlier.id
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def run(db, user, candidature) -> list[dict]:
    return [
        event
        async for event in AnalyseService(db).run_stream_candidature(
            user_id=user.id,
            candidature=candidature,
            request=AnalyseRequest(cv_text=CV, job_description=OFFER),
        )
    ]


async def count(db) -> int:
    return (await db.execute(select(func.count()).select_from(Analyse))).scalar_one()


async def test_the_candidature_keeps_the_analysis_it_had(db_session, test_user, candidature, monkeypatch):
    earlier, before = candidature.analyse_id, await count(db_session)
    monkeypatch.setattr(analyse_service, "analyse_graph", ScriptedGraph(
        {"stream_events": [PROGRESS]}, {"error": "key_rejected", "failed_step": "scoring"},
    ))

    events = await run(db_session, test_user, candidature)

    assert [e["type"] for e in events] == ["progress", "error"]
    assert events[-1] == {
        "type": "error", "message": "The AI service could not be used.",
        "error_code": "AI_PROVIDER_ERROR", "cause": "key_rejected",
        "provider": "mistral", "step": "scoring",
    }
    assert candidature.analyse_id == earlier
    assert await count(db_session) == before


async def test_a_finished_analysis_takes_the_place_of_the_earlier_one(
    db_session, test_user, candidature, monkeypatch
):
    earlier = candidature.analyse_id
    monkeypatch.setattr(analyse_service, "analyse_graph", ScriptedGraph(
        {"score_global": 81, "stream_events": [PROGRESS]},
    ))

    events = await run(db_session, test_user, candidature)

    assert events[-1]["type"] == "done"
    assert str(candidature.analyse_id) == events[-1]["analyse_id"]
    assert candidature.analyse_id != earlier


async def test_no_key_was_ever_set(db_session, test_user, candidature):
    preference = (await db_session.execute(
        select(Preference).where(Preference.user_id == test_user.id)
    )).scalar_one()
    preference.ai_api_key_encrypted = None

    [event] = await run(db_session, test_user, candidature)
    assert event["cause"] == "key_missing"


async def test_a_saved_key_that_can_no_longer_be_read_counts_as_refused(
    db_session, test_user, candidature
):
    preference = (await db_session.execute(
        select(Preference).where(Preference.user_id == test_user.id)
    )).scalar_one()
    preference.ai_api_key_encrypted = Fernet(Fernet.generate_key()).encrypt(b"k").decode()

    [event] = await run(db_session, test_user, candidature)
    assert (event["cause"], event["step"]) == ("key_rejected", "scoring")
