"""An analysis launched without a candidature remembers the stored CV it read."""

import asyncio
import json
import uuid

import pytest

from app.api.v1 import analyses
from app.api.v1.analyses import analyse_temporary_task, get_analyse
from app.core.config import settings
from app.models.cv import CV as CVModel
from app.models.preference import Preference
from app.schemas.analyse import AnalyseRequestTemporary
from app.services import analyse_service
from app.services.cv_service import CVService
from app.services.provider_service import ProviderService

CV_TEXT = "Développeur Python, 3 ans, Django."
OFFER = "Développeur backend Python — FastAPI, Docker."


class FinishedGraph:
    async def astream(self, _state, config=None):
        yield {"node": {"score_global": 81, "stream_events": []}}


@pytest.fixture
async def stored_cv(db_session, test_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(analyse_service, "analyse_graph", FinishedGraph())
    db_session.add(Preference(
        user_id=test_user.id, ai_provider="mistral", ai_model="m",
        ai_api_key_encrypted=ProviderService.encrypt_api_key("k"),
    ))
    # Not the default one: the reload must give back this CV, not another.
    cv = CVModel(user_id=test_user.id, name="cv.pdf", key="cv.pdf", extracted_text=CV_TEXT, is_default=False)
    db_session.add(cv)
    await db_session.flush()
    return cv


def last_analyse_id(queue: asyncio.Queue) -> uuid.UUID:
    """The id carried by the closing "done" event."""
    events = []
    while (frame := queue.get_nowait()) is not analyses._STREAM_END:
        events.append(json.loads(frame.removeprefix("data: ")))
    assert events[-1]["type"] == "done"
    return uuid.UUID(events[-1]["analyse_id"])


async def test_it_is_kept_and_read_back(db_session, test_user, stored_cv):
    queue: asyncio.Queue = asyncio.Queue()
    await analyse_temporary_task(
        queue, db_session, test_user.id,
        AnalyseRequestTemporary(cv_text=CV_TEXT, job_description=OFFER), None, stored_cv.id,
    )
    analyse_id = last_analyse_id(queue)

    read = await get_analyse(analyse_id, user_id=str(test_user.id), db=db_session)

    assert read.cv_id == stored_cv.id


async def test_deleting_the_cv_keeps_the_analysis(db_session, test_user, stored_cv):
    queue: asyncio.Queue = asyncio.Queue()
    await analyse_temporary_task(
        queue, db_session, test_user.id,
        AnalyseRequestTemporary(cv_text=CV_TEXT, job_description=OFFER), None, stored_cv.id,
    )
    analyse_id, user_id = last_analyse_id(queue), test_user.id

    assert (await get_analyse(analyse_id, user_id=str(user_id), db=db_session)).cv_id == stored_cv.id

    await CVService(db_session).delete_cv(test_user.id, stored_cv.id)
    db_session.expire_all()

    read = await get_analyse(analyse_id, user_id=str(user_id), db=db_session)
    assert read.cv_id is None
    assert read.score_global == 81
