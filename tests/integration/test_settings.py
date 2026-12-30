"""What the settings page changes: the AI service and its key, the CVs, the profile, the candidatures."""

import json
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.agents.nodes.recommender import _build_recommender_system_prompt
from app.api.v1 import cvs as cvs_router
from app.api.v1 import preferences as router
from app.api.v1.candidatures import delete_all_user_candidature
from app.core.exceptions import BadRequestError, NotFoundError
from app.models import CV, CandidatureStatusEvent, Contact, Kanban, Preference
from app.schemas.candidature import CandidatureCreate
from app.schemas.cv import CVUpdateRequest
from app.schemas.cv_upload import CVUploadResult
from app.schemas.preference import PreferenceUpdateRequest
from app.schemas.user import AIProviderUpdate, UserProfileUpdate, UserResponse
from app.repositories.user_repo import UserRepository
from app.services.candidature_services import CandidatureService
from app.services.cv_service import CVService
from app.services.provider_service import ProviderService


@pytest.fixture
async def settings_of(db_session, test_user):
    """The saved AI settings of the user, once `save` has run."""
    db_session.add(Preference(user_id=test_user.id))
    await db_session.flush()
    user_id = str(test_user.id)
    db_session.expunge(test_user)

    async def save(**fields):
        await router.update_ai_provider(body=AIProviderUpdate(**fields), user_id=user_id, db=db_session)
        return await read()

    async def read() -> Preference:
        result = await db_session.execute(select(Preference).where(Preference.user_id == uuid.UUID(user_id)))
        return result.scalar_one()

    save.user_id = user_id
    return save


def key_of(preferences: Preference) -> str | None:
    encrypted = preferences.ai_api_key_encrypted
    return ProviderService.decrypt_api_key(encrypted) if encrypted else None


class TestAiService:
    async def test_another_model_keeps_the_key(self, settings_of):
        await settings_of(ai_provider="mistral", ai_model="small", ai_api_key="sk-one")
        saved = await settings_of(ai_provider="mistral", ai_model="large", keep_ai_key=True)
        assert (saved.ai_model, key_of(saved)) == ("large", "sk-one")

    async def test_another_service_never_gets_the_key(self, settings_of):
        await settings_of(ai_provider="mistral", ai_model="small", ai_api_key="sk-one")
        with pytest.raises(BadRequestError):
            await settings_of(ai_provider="openai", ai_model="gpt", keep_ai_key=True)
        saved = await settings_of(ai_provider="ollama", ai_model="llama")
        assert key_of(saved) is None

    async def test_another_address_never_gets_the_key(self, settings_of):
        custom = {"ai_provider": "custom", "ai_model": "m"}
        await settings_of(**custom, ai_base_url="http://localhost:9001/v1", ai_api_key="sk-one")
        with pytest.raises(BadRequestError):
            await settings_of(**custom, ai_base_url="http://localhost:9002/v1", keep_ai_key=True)
        # The same address, typed with a slash at the end.
        saved = await settings_of(**custom, ai_base_url="http://localhost:9001/v1/", keep_ai_key=True)
        assert key_of(saved) == "sk-one"

    async def test_nothing_to_keep(self, settings_of):
        with pytest.raises(BadRequestError):
            await settings_of(ai_provider="custom", ai_model="m", ai_base_url="http://localhost:9001/v1", keep_ai_key=True)

    async def test_the_key_never_comes_back(self, settings_of, db_session):
        await settings_of(ai_provider="mistral", ai_model="small", ai_api_key="sk-one")
        user = await UserRepository(db_session).get_by_id_with_preferences(uuid.UUID(settings_of.user_id))
        answer = json.loads(UserResponse.model_validate(user).model_dump_json())
        assert answer["has_ai_key"] is True and answer["ai_configured"] is True
        assert user.preferences.ai_api_key_encrypted not in json.dumps(answer)


class TestAnalysisPreferences:
    async def test_only_known_values(self, settings_of, db_session):
        answer = await router.update_preferences(
            body=PreferenceUpdateRequest(preferred_language="en", recommendation_detail="concise"),
            user_id=settings_of.user_id, db=db_session,
        )
        assert (answer.preferred_language, answer.recommendation_detail) == ("en", "concise")
        with pytest.raises(ValidationError):
            PreferenceUpdateRequest(preferred_language="de")

    def test_the_ai_service_is_out_of_reach(self):
        body = PreferenceUpdateRequest(ai_provider="custom", ai_base_url="http://10.0.0.5")
        assert body.model_dump(exclude_none=True) == {}

    def test_the_detail_reaches_the_model(self):
        assert "max 120 chars" in _build_recommender_system_prompt("fr", "concise")
        assert "max 400 chars" in _build_recommender_system_prompt("fr", "detailed")


class TestProfile:
    async def test_the_title_can_be_cleared_and_nothing_else_moves(self, db_session, test_user):
        user_id = str(test_user.id)
        await router.update_profile(
            body=UserProfileUpdate(first_name="Camille", last_name="Martin", professional_title="Dev"),
            user_id=user_id, db=db_session,
        )
        answer = await router.update_profile(
            body=UserProfileUpdate(professional_title=None, email="other@example.test"), user_id=user_id, db=db_session,
        )
        assert (answer.first_name, answer.professional_title) == ("Camille", None)
        assert test_user.email != "other@example.test"


async def upload(db, user, name: str) -> CV:
    return await CVService(db).create_cv(
        str(user.id),
        CVUploadResult(id=name, filename=name, extension=".pdf", mime_type="application/pdf", file_size_kb=1, key=name, file_path=name),
    )


async def defaults(db, user) -> list[str]:
    return [cv.name for cv in await cvs_router.list_cvs(user_id=str(user.id), db=db) if cv.is_default]


class TestCvs:
    async def test_there_is_always_one_default(self, db_session, test_user):
        first = await upload(db_session, test_user, "one.pdf")
        second = await upload(db_session, test_user, "two.pdf")
        assert await defaults(db_session, test_user) == ["one.pdf"]

        await cvs_router.set_default_cv(cv_id=str(second.id), user_id=str(test_user.id), db=db_session)
        await db_session.refresh(second)
        assert await defaults(db_session, test_user) == ["two.pdf"]

        await cvs_router.delete_cv(cv_id=second.id, user_id=str(test_user.id), db=db_session)
        await db_session.refresh(first)
        assert await defaults(db_session, test_user) == ["one.pdf"]

    async def test_rename(self, db_session, test_user):
        cv = await upload(db_session, test_user, "one.pdf")
        answer = await cvs_router.rename_cv(
            cv_id=cv.id, body=CVUpdateRequest(name="  CV backend "), user_id=str(test_user.id), db=db_session
        )
        assert answer.name == "CV backend"
        with pytest.raises(ValidationError):
            CVUpdateRequest(name="   ")

    async def test_somebody_elses_cv(self, db_session, test_user, other_user):
        cv = await upload(db_session, other_user, "theirs.pdf")
        user_id = str(test_user.id)
        with pytest.raises(NotFoundError):
            await cvs_router.rename_cv(cv_id=cv.id, body=CVUpdateRequest(name="mine"), user_id=user_id, db=db_session)
        with pytest.raises(NotFoundError):
            await cvs_router.delete_cv(cv_id=cv.id, user_id=user_id, db=db_session)
        with pytest.raises(NotFoundError):
            await cvs_router.set_default_cv(cv_id=str(cv.id), user_id=user_id, db=db_session)


async def test_clearing_the_candidatures_leaves_nothing_of_them(db_session, test_user, other_user):
    await upload(db_session, test_user, "one.pdf")
    for user in (test_user, other_user):
        await CandidatureService(db_session).create_candidature(
            CandidatureCreate(
                company_name="Acme", job_title="dev", job_description="Offre",
                contacts=[{"name": "Lea", "contact_type": "email", "value": "lea@example.test"}],
            ),
            user.id,
        )
    await db_session.flush()
    before = {}
    for model in (Contact, CandidatureStatusEvent, Kanban):
        before[model] = await db_session.scalar(select(func.count()).select_from(model))

    await delete_all_user_candidature(user_id=str(test_user.id), db=db_session)

    for model, count in before.items():
        assert await db_session.scalar(select(func.count()).select_from(model)) == count - 1
    assert await defaults(db_session, test_user) == ["one.pdf"]
