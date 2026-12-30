"""What the Candidatures page reads: the board with its scores and dates, and the CV file."""

import pytest
from pydantic import ValidationError

from app.api.v1.cvs import read_cv_file, upload_cv
from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.models.analyse import Analyse
from app.schemas.candidature import CandidatureCreate, CandidatureMove, CandidatureUpdate
from app.services.candidature_services import CandidatureService
from tests.integration.test_cv_upload_endpoint import PDF, pdf_upload


async def add(db, user, name="Belvo", **fields):
    inputs = CandidatureCreate(company_name=name, job_title="Dev", job_description="Offre", **fields)
    return await CandidatureService(db).create_candidature(inputs, user.id)


async def add_analysis(db, user, score: int):
    analyse = Analyse(user_id=user.id, job_description="Offre", score_global=score, score_ats=score, status="completed" if score else "canceled")
    db.add(analyse)
    await db.flush()
    return analyse


async def card(db, user, candidature_id):
    board = await CandidatureService(db).get_board(user.id)
    return next(c for column in board.columns.values() for c in column if c.id == candidature_id)


class TestBoardCard:
    async def test_the_score_is_the_one_of_its_analysis(self, db_session, test_user):
        analyse = await add_analysis(db_session, test_user, 74)
        created = await add(db_session, test_user, analyse_id=analyse.id)
        assert (await card(db_session, test_user, created.id)).score == 74

    async def test_an_interrupted_analysis_gives_no_score(self, db_session, test_user):
        analyse = await add_analysis(db_session, test_user, 0)
        created = await add(db_session, test_user, analyse_id=analyse.id)
        found = await card(db_session, test_user, created.id)
        assert found.score is None
        assert found.analyse_id is not None

    async def test_dated_when_sent_and_undated_when_brought_back(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await add(db_session, test_user)
        assert (await card(db_session, test_user, created.id)).sent_at is None

        await service.move_candidature(created.id, test_user.id, CandidatureMove(status="sent"))
        assert (await card(db_session, test_user, created.id)).sent_at is not None

        await service.move_candidature(created.id, test_user.id, CandidatureMove(status="to_send"))
        assert (await card(db_session, test_user, created.id)).sent_at is None

    async def test_carries_the_name_of_the_offer(self, db_session, test_user):
        created = await add(db_session, test_user, source_name="Backend Python H/F")
        assert (await card(db_session, test_user, created.id)).source_name == "Backend Python H/F"


class TestUnknownContract:
    async def test_nothing_is_assumed(self, db_session, test_user):
        created = await add(db_session, test_user)
        assert (created.contract_type, created.work_mode) == (None, None)

    async def test_can_be_cleared(self, db_session, test_user):
        created = await add(db_session, test_user, contract_type="CDI", work_mode="remote")
        updated = await CandidatureService(db_session).update_user_candidature(
            created.id, CandidatureUpdate(contract_type=None, work_mode=None), test_user.id
        )
        assert (updated.contract_type, updated.work_mode) == (None, None)

    def test_other_values_are_still_refused(self):
        with pytest.raises(ValidationError):
            CandidatureCreate(company_name="A", job_title="B", job_description="C", contract_type="Intérim")


class TestCvFile:
    @pytest.fixture(autouse=True)
    def upload_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    async def test_the_owner_reads_it(self, db_session, test_user):
        cv = await upload_cv(file=pdf_upload("Mon CV été.pdf"), user_id=str(test_user.id), db=db_session)
        response = await read_cv_file(cv.id, user_id=str(test_user.id), db=db_session)
        assert open(response.path, "rb").read() == PDF
        assert response.media_type == "application/pdf"
        assert response.headers["content-disposition"].startswith("inline")
        assert response.headers["x-content-type-options"] == "nosniff"

    async def test_nobody_else_does(self, db_session, test_user, other_user):
        cv = await upload_cv(file=pdf_upload(), user_id=str(test_user.id), db=db_session)
        with pytest.raises(NotFoundError):
            await read_cv_file(cv.id, user_id=str(other_user.id), db=db_session)

    async def test_the_type_declared_by_the_browser_is_not_trusted(self, db_session, test_user):
        page = pdf_upload("cv.txt")
        cv = await upload_cv(file=page, user_id=str(test_user.id), db=db_session)
        response = await read_cv_file(cv.id, user_id=str(test_user.id), db=db_session)
        assert response.media_type.startswith("text/plain")
        assert response.headers["content-disposition"].startswith("attachment")

    async def test_a_missing_file_is_not_found(self, db_session, test_user, tmp_path):
        cv = await upload_cv(file=pdf_upload(), user_id=str(test_user.id), db=db_session)
        for path in tmp_path.rglob("*.pdf"):
            path.unlink()
        with pytest.raises(NotFoundError):
            await read_cv_file(cv.id, user_id=str(test_user.id), db=db_session)
