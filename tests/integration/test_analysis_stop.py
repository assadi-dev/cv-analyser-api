"""An analysis takes the id its client chose, and can be stopped wherever it is."""

import asyncio
import json
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.database import get_db
from app.core.dependencies import get_current_user_id
from app.main import app
from app.models.analyse import Analyse
from app.models.candidature import Candidature
from app.models.preference import Preference
from app.repositories.analyse_repo import AnalyseRepository
from app.services import analyse_service, run_registry
from app.services.cv_service import CVService
from app.services.provider_service import ProviderService
from tests.tracing_support import close_tracing, open_tracing

OFFER = "Développeur backend Python — FastAPI, Docker."
PROGRESS = {"type": "progress", "step": "ats", "progress": 35, "data": {}}


class Graph:
    """Sends one step, then finishes, waits for ever or breaks."""

    def __init__(self, then: str = "waits"):
        self.then = then
        self.reached = asyncio.Event()
        self.dropped = False

    async def astream(self, _state, config=None):
        yield {"node": {"stream_events": [PROGRESS]}}
        self.reached.set()
        if self.then == "breaks":
            raise RuntimeError("node exploded")
        if self.then == "waits":
            try:
                await asyncio.Event().wait()
            finally:
                # Where the real graph drops its call to the AI service.
                self.dropped = True
        yield {"node": {"score_global": 81}}


@pytest.fixture(autouse=True)
def _no_run_left_over():
    run_registry._runs.clear()


@pytest.fixture
async def api(db_session, test_user, monkeypatch):
    db_session.add(Preference(user_id=test_user.id, ai_provider="ollama", ai_model="m"))
    await db_session.flush()
    user_id = str(test_user.id)

    async def read_cv(self, file, user_id):
        return "Développeur Python"

    async def session():
        yield db_session

    monkeypatch.setattr(CVService, "extract_cv_text", read_cv)
    monkeypatch.setitem(app.dependency_overrides, get_current_user_id, lambda: user_id)
    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def graph(monkeypatch):
    def use(then: str = "waits") -> Graph:
        scripted = Graph(then)
        monkeypatch.setattr(analyse_service, "analyse_graph", scripted)
        return scripted

    return use


async def analyse(api, analyse_id=None, **fields) -> tuple[int, list[dict]]:
    data = {"job_description": OFFER, **fields}
    if analyse_id is not None:
        data["analyse_id"] = str(analyse_id)
    cv = ("cv.pdf", b"%PDF", "application/pdf")
    response = await api.post("/api/v1/analyses/stream", data=data, files={"cv_file": cv})
    lines = response.text.splitlines()
    events = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
    return response.status_code, events


async def stop(api, analyse_id) -> dict:
    return (await api.post(f"/api/v1/analyses/{analyse_id}/stop")).json()


async def statuses(db) -> dict[uuid.UUID, str]:
    return dict((await db.execute(select(Analyse.id, Analyse.status))).all())


async def test_the_analysis_takes_the_id_of_the_client(api, graph, db_session):
    graph("finishes")
    chosen = uuid.uuid4()

    _, events = await analyse(api, chosen)

    assert [e["type"] for e in events] == ["progress", "done"]
    assert {e["analyse_id"] for e in events} == {str(chosen)}
    assert (await statuses(db_session))[chosen] == "completed"


async def test_without_an_id_one_is_made(api, graph, db_session):
    graph("finishes")

    _, events = await analyse(api)

    assert list(await statuses(db_session)) == [uuid.UUID(events[-1]["analyse_id"])]


async def test_an_id_already_taken_is_refused(api, graph, db_session):
    graph("finishes")
    chosen = uuid.uuid4()
    await analyse(api, chosen)

    status, events = await analyse(api, chosen)

    assert (status, events) == (409, [])
    assert len(await statuses(db_session)) == 1


async def test_an_id_that_is_not_a_uuid_is_refused(api):
    status, _ = await analyse(api, "abc")
    assert status == 422


async def test_stopping_drops_the_work_and_keeps_it_as_canceled(api, graph, db_session, test_user):
    waiting, chosen, user_id = graph(), uuid.uuid4(), test_user.id
    earlier = await AnalyseRepository(db_session).create_analyse(
        user_id=user_id, job_description=OFFER, score_global=78, status="completed"
    )
    candidature = Candidature(
        user_id=user_id, company_name="Lumeo", job_title="Dev", analyse_id=earlier.id
    )
    db_session.add(candidature)
    await db_session.commit()
    candidature_id, earlier_id = candidature.id, earlier.id

    stream = asyncio.create_task(analyse(api, chosen, candidature_id=str(candidature_id)))
    await asyncio.wait_for(waiting.reached.wait(), timeout=2)
    answer = await stop(api, chosen)
    _, events = await asyncio.wait_for(stream, timeout=2)

    assert answer == {"cancelled": True, "message": "Traitement annulé par l'utilisateur"}
    assert [e["type"] for e in events] == ["progress", "cancelled"]
    assert events[-1]["message"] == "Traitement annulé par l'utilisateur"
    assert waiting.dropped
    assert (await statuses(db_session))[chosen] == "canceled"
    query = select(Candidature.analyse_id).where(Candidature.id == candidature_id)
    assert (await db_session.execute(query)).scalar_one() == earlier_id


async def test_a_stop_that_overtakes_its_analysis_stops_it_as_it_starts(api, graph, db_session):
    graph()
    chosen = uuid.uuid4()

    assert (await stop(api, chosen))["cancelled"]
    _, events = await asyncio.wait_for(analyse(api, chosen), timeout=2)

    assert [e["type"] for e in events] == ["cancelled"]
    assert await statuses(db_session) == {}


async def test_too_late_to_stop_a_finished_analysis(api, graph, db_session):
    graph("finishes")
    chosen = uuid.uuid4()
    await analyse(api, chosen)
    run_registry._runs.clear()  # long after: the run is forgotten, the row says it

    assert await stop(api, chosen) == {"cancelled": False, "message": None}
    assert (await statuses(db_session))[chosen] == "completed"


async def test_a_broken_analysis_keeps_nothing(api, graph, db_session):
    graph("breaks")

    _, events = await analyse(api, uuid.uuid4())

    assert events[-1]["error_code"] == "ANALYSIS_FAILED"
    assert await statuses(db_session) == {}


async def test_those_left_running_are_canceled(db_session, test_user):
    repo = AnalyseRepository(db_session)
    left = await repo.create_analyse(user_id=test_user.id, job_description=OFFER)
    done = await repo.create_analyse(
        user_id=test_user.id, job_description=OFFER, status="completed"
    )
    ids = left.id, done.id

    await repo.cancel_leftovers()

    kept = await statuses(db_session)
    assert (kept[ids[0]], kept[ids[1]]) == ("canceled", "completed")


async def test_a_stop_shows_in_langfuse_as_canceled_at_every_level(api, monkeypatch):
    """The real graph, stopped while the model is asked for the scores."""
    asked = asyncio.Event()

    class Model:
        async def ainvoke(self, messages, config=None):
            asked.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(ProviderService, "get_llm", lambda **kwargs: Model())
    sent = open_tracing(monkeypatch)
    try:
        chosen = uuid.uuid4()
        stream = asyncio.create_task(analyse(api, chosen))
        await asyncio.wait_for(asked.wait(), timeout=2)
        await stop(api, chosen)
        await asyncio.wait_for(stream, timeout=2)

        ended = {
            span.name: (
                json.loads(span.attributes["langfuse.observation.metadata.outcome"]),
                span.attributes.get("langfuse.observation.level"),
            )
            for span in sent.spans()
        }
    finally:
        close_tracing()

    assert ended["analyze-cv"] == ended["generate-scores"] == ("canceled", "WARNING")
    # The trace, the step under way and its call to the model; the earlier steps are done.
    assert sum(outcome == "canceled" for outcome, _ in ended.values()) == 3
    assert {outcome for outcome, _ in ended.values()} == {"ok", "canceled"}
