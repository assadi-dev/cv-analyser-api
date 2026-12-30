"""
Unit tests for the temporary-analysis SSE stream.

Two contracts are covered:
- the producer always terminates the queue with the _STREAM_END sentinel,
  otherwise the consumer blocks forever on queue.get();
- the endpoint's consumer yields every queued frame before finishing.
"""

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import analyses
from app.api.v1.analyses import _STREAM_END, analyse_temporary_task, stream_analyse_temporary
from app.core.exceptions import CVTextUnreadableError, InternalError, NotFoundError, UnprocessableError
from app.schemas.analyse import AnalyseRequestTemporary

USER_ID = str(uuid.uuid4())
JOB_TEXT = "Développeur Full Stack TypeScript React PostgreSQL"

# The fake service ignores both, but the signatures are typed.
NO_DB = cast(AsyncSession, None)
REQUEST = AnalyseRequestTemporary(cv_text="CV text", job_description=JOB_TEXT)


class _FakeService:
    """Stands in for AnalyseService, replaying a scripted event sequence."""

    events: list[dict] = []
    raises: Exception | None = None

    def __init__(self, db):
        self.db = db

    # Which pipeline ran, and with what — lets tests assert on the routing.
    calls: list[tuple[str, dict]] = []

    async def run_stream_anonymous(self, user_id, request, cv_id=None):
        self.calls.append(("anonymous", {"user_id": user_id, "request": request, "cv_id": cv_id}))
        for event in self.events:
            yield event
        if self.raises is not None:
            raise self.raises

    async def run_stream_candidature(self, *, user_id, candidature, request):
        self.calls.append(
            ("candidature", {"user_id": user_id, "candidature": candidature, "request": request})
        )
        for event in self.events:
            yield event
        if self.raises is not None:
            raise self.raises


class _FakeCVService:
    """Stands in for CVService — returns CV text without touching the disk."""

    text = "Développeur Full Stack, 4 ans d'expérience React et PostgreSQL."

    def __init__(self, db):
        self.db = db

    resolved: list[tuple] = []
    extracted = 0

    async def extract_cv_text(self, cv_file, user_id) -> str:
        type(self).extracted += 1
        return self.text

    async def resolve_text(self, user_id, cv_id) -> str:
        type(self).resolved.append((user_id, cv_id))
        return "Texte du CV stocké"


def _payload(frame: str | bytes | memoryview) -> dict:
    """Parses one `data: {...}\\n\\n` SSE frame."""
    text = frame if isinstance(frame, str) else bytes(frame).decode()
    parsed: dict = json.loads(text.removeprefix("data: ").strip())
    return parsed


async def _drain(queue: asyncio.Queue) -> list[str]:
    """Reads frames until the sentinel, like the endpoint's consumer loop."""
    frames: list[str] = []
    while True:
        frame = await queue.get()
        if frame is _STREAM_END:
            return frames
        frames.append(frame)


@pytest.fixture
def fake_service(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(analyses, "AnalyseService", _FakeService)
    monkeypatch.setattr(analyses, "CVService", _FakeCVService)
    _FakeService.events = []
    _FakeService.raises = None
    _FakeService.calls = []
    _FakeCVService.resolved = []
    _FakeCVService.extracted = 0
    return _FakeService


class TestAnalyseTemporaryTask:
    """Producer contract."""

    async def test_queues_every_event_then_the_sentinel(self, fake_service):
        fake_service.events = [
            {"type": "progress", "step": "ats", "progress": 35},
            {"type": "result", "score_global": 76},
            {"type": "done"},
        ]
        queue: asyncio.Queue = asyncio.Queue()

        await analyse_temporary_task(queue, NO_DB, uuid.uuid4(), REQUEST)
        frames = await _drain(queue)

        assert [_payload(f)["type"] for f in frames] == ["progress", "result", "done"]
        assert queue.empty()

    async def test_emits_error_frame_then_sentinel_on_failure(self, fake_service):
        fake_service.events = [{"type": "progress", "progress": 10}]
        fake_service.raises = RuntimeError("provider exploded")
        queue: asyncio.Queue = asyncio.Queue()

        await analyse_temporary_task(queue, NO_DB, uuid.uuid4(), REQUEST)
        frames = await _drain(queue)

        assert len(frames) == 2
        error = _payload(frames[-1])
        assert error["type"] == "error"
        assert error["error_code"] == "ANALYSIS_FAILED"

    async def test_sentinel_sent_even_when_nothing_was_produced(self, fake_service):
        """Without the sentinel on the empty path, the consumer would hang."""
        queue: asyncio.Queue = asyncio.Queue()

        await analyse_temporary_task(queue, NO_DB, uuid.uuid4(), REQUEST)

        assert await asyncio.wait_for(_drain(queue), timeout=1) == []


class TestStreamEndpointConsumer:
    """Consumer contract — exercises the endpoint's own event_generator()."""

    async def _collect(self) -> list[dict]:
        response = await stream_analyse_temporary(
            job_description=JOB_TEXT,
            cv_file=cast(analyses.UploadFile, object()),
            user_id=USER_ID,
            db=NO_DB,
        )
        return [_payload(chunk) async for chunk in response.body_iterator]

    async def test_yields_every_frame_including_the_last(self, fake_service):
        """
        Regression: the consumer looped on `while not analyse_task.done()`, so
        the frames still queued when the producer finished were dropped.
        """
        fake_service.events = [{"type": "progress", "progress": i} for i in range(20)]
        fake_service.events.append({"type": "done"})

        received = await self._collect()

        assert len(received) == 21
        assert received[-1] == {"type": "done"}
        assert [e["progress"] for e in received[:-1]] == list(range(20))

    async def test_stream_terminates_on_producer_failure(self, fake_service):
        fake_service.events = [{"type": "progress", "progress": 10}]
        fake_service.raises = RuntimeError("provider exploded")

        received = await asyncio.wait_for(self._collect(), timeout=2)

        assert [e["type"] for e in received] == ["progress", "error"]


class _FakeCandidature:
    """Only the id is read by the producer."""

    def __init__(self):
        self.id = uuid.uuid4()


def _fake_candidature_repo(owned: _FakeCandidature | None):
    """A CandidatureRepository that finds `owned` (or nothing) for any lookup."""

    class _FakeRepo:
        looked_up: list[tuple[uuid.UUID, uuid.UUID]] = []

        def __init__(self, db):
            self.db = db

        async def get_by_user_and_id(self, user_id, candidature_id):
            self.looked_up.append((user_id, candidature_id))
            return owned

    return _FakeRepo


class TestAttachingToACandidature:
    """The analysis is recorded on the candidature only when one is given."""

    async def test_standalone_analysis_stays_on_the_anonymous_pipeline(self, fake_service):
        fake_service.events = [{"type": "done"}]
        queue: asyncio.Queue = asyncio.Queue()

        await analyse_temporary_task(queue, NO_DB, uuid.uuid4(), REQUEST)

        assert [name for name, _ in fake_service.calls] == ["anonymous"]

    async def test_candidature_analysis_uses_the_candidature_pipeline(self, fake_service):
        fake_service.events = [{"type": "done"}]
        candidature = _FakeCandidature()
        queue: asyncio.Queue = asyncio.Queue()

        await analyse_temporary_task(
            queue, NO_DB, uuid.uuid4(), REQUEST, cast(analyses.Candidature, candidature)
        )
        frames = await _drain(queue)

        assert [name for name, _ in fake_service.calls] == ["candidature"]
        _, call = fake_service.calls[0]
        assert call["candidature"] is candidature
        request = call["request"]
        assert request.candidature_id == candidature.id
        # The CV text and offer extracted for the temporary flow travel along.
        assert request.cv_text == REQUEST.cv_text
        assert request.job_description == REQUEST.job_description
        assert [_payload(f)["type"] for f in frames] == ["done"]

    async def test_endpoint_attaches_an_owned_candidature(self, fake_service, monkeypatch):
        candidature = _FakeCandidature()
        repo = _fake_candidature_repo(candidature)
        monkeypatch.setattr(analyses, "CandidatureRepository", repo)
        fake_service.events = [{"type": "done"}]

        response = await stream_analyse_temporary(
            job_description=JOB_TEXT,
            cv_file=cast(analyses.UploadFile, object()),
            candidature_id=candidature.id,
            user_id=USER_ID,
            db=NO_DB,
        )
        [_payload(chunk) async for chunk in response.body_iterator]

        assert repo.looked_up == [(uuid.UUID(USER_ID), candidature.id)]
        assert [name for name, _ in fake_service.calls] == ["candidature"]

    async def test_endpoint_refuses_a_candidature_the_user_does_not_own(
        self, fake_service, monkeypatch
    ):
        """Reported as a 404 before streaming starts, and nothing is analysed."""
        monkeypatch.setattr(analyses, "CandidatureRepository", _fake_candidature_repo(None))

        with pytest.raises(NotFoundError):
            await stream_analyse_temporary(
                job_description=JOB_TEXT,
                cv_file=cast(analyses.UploadFile, object()),
                candidature_id=uuid.uuid4(),
                user_id=USER_ID,
                db=NO_DB,
            )

        assert fake_service.calls == []


class TestAnalysingAStoredCv:
    """The CV comes from `cv_id` when no file is sent."""

    async def _run(self, **kwargs) -> list[dict]:
        response = await stream_analyse_temporary(
            job_description=JOB_TEXT, user_id=USER_ID, db=NO_DB, **kwargs
        )
        return [_payload(chunk) async for chunk in response.body_iterator]

    async def test_a_stored_cv_is_used_without_any_file(self, fake_service):
        fake_service.events = [{"type": "done"}]
        cv_id = uuid.uuid4()

        received = await self._run(cv_file=None, cv_id=cv_id)

        assert received == [{"type": "done"}]
        assert _FakeCVService.resolved == [(uuid.UUID(USER_ID), cv_id)]
        assert _FakeCVService.extracted == 0
        # The text read from the stored CV is what the pipeline analyses.
        _, call = fake_service.calls[0]
        assert call["request"].cv_text == "Texte du CV stocké"

    async def test_the_stored_cv_is_recorded_on_a_standalone_analysis(self, fake_service):
        fake_service.events = [{"type": "done"}]
        cv_id = uuid.uuid4()

        await self._run(cv_file=None, cv_id=cv_id)

        _, call = fake_service.calls[0]
        assert call["cv_id"] == cv_id

    async def test_neither_a_file_nor_a_cv_is_refused(self, fake_service):
        with pytest.raises(UnprocessableError):
            await self._run(cv_file=None, cv_id=None)
        assert fake_service.calls == []

    async def test_a_file_wins_over_a_stored_cv(self, fake_service):
        fake_service.events = [{"type": "done"}]

        await self._run(cv_file=cast(analyses.UploadFile, object()), cv_id=uuid.uuid4())

        assert _FakeCVService.extracted == 1
        assert _FakeCVService.resolved == []

    async def test_the_stored_cv_is_recorded_on_a_candidature_analysis(
        self, fake_service, monkeypatch
    ):
        candidature = _FakeCandidature()
        monkeypatch.setattr(analyses, "CandidatureRepository", _fake_candidature_repo(candidature))
        fake_service.events = [{"type": "done"}]
        cv_id = uuid.uuid4()

        await self._run(cv_file=None, cv_id=cv_id, candidature_id=candidature.id)

        _, call = fake_service.calls[0]
        assert call["request"].cv_id == cv_id

    async def test_a_file_upload_records_no_stored_cv(self, fake_service, monkeypatch):
        candidature = _FakeCandidature()
        monkeypatch.setattr(analyses, "CandidatureRepository", _fake_candidature_repo(candidature))
        fake_service.events = [{"type": "done"}]

        await self._run(
            cv_file=cast(analyses.UploadFile, object()),
            cv_id=uuid.uuid4(),
            candidature_id=candidature.id,
        )

        _, call = fake_service.calls[0]
        assert call["request"].cv_id is None


class TestUnreadableCv:
    """A CV the server cannot read is reported as such, not as a generic failure."""

    async def _run(self, **kwargs):
        # The error context reads the file's name, as a real UploadFile has.
        return await stream_analyse_temporary(
            job_description=JOB_TEXT,
            cv_file=cast(analyses.UploadFile, SimpleNamespace(filename="cv.pdf")),
            user_id=USER_ID,
            db=NO_DB,
            **kwargs,
        )

    async def test_a_file_with_no_text_in_it(self, fake_service, monkeypatch):
        monkeypatch.setattr(_FakeCVService, "text", "  \n ")

        with pytest.raises(CVTextUnreadableError) as caught:
            await self._run()

        assert caught.value.status_code == 422
        assert caught.value.error_code == "CV_TEXT_UNREADABLE"
        assert fake_service.calls == []

    async def test_a_file_that_cannot_be_parsed(self, fake_service, monkeypatch):
        async def broken(self, cv_file, user_id):
            raise InternalError(detail="parser exploded")

        monkeypatch.setattr(_FakeCVService, "extract_cv_text", broken)

        with pytest.raises(CVTextUnreadableError) as caught:
            await self._run()

        # Not a server fault: the 500 became a 422 the user can act on.
        assert caught.value.status_code == 422
        assert caught.value.error_code == "CV_TEXT_UNREADABLE"

    def test_it_stays_an_unprocessable_error(self):
        assert issubclass(CVTextUnreadableError, UnprocessableError)
        assert UnprocessableError.error_code == "UNPROCESSABLE"


def test_the_analysis_route_is_the_one_that_checks_the_cv_owner():
    """The JSON route that took anyone's cv_id is gone: the address is the multipart one."""
    from app.main import app

    paths = app.openapi()["paths"]
    body = paths["/api/v1/analyses/stream"]["post"]["requestBody"]["content"]
    assert list(body) == ["multipart/form-data"]
    assert "/api/v1/analyses/temporary/stream" not in paths
