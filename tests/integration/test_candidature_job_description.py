"""
Integration tests for the job description kept on a candidature.

Two contracts:
- it is required when a candidature is created, and is stored and returned;
- a PATCH leaves absent fields alone, clears optional ones sent as null, and
  never writes a null into a required column.
"""

import uuid

import pytest
from pydantic import ValidationError

from app.core.exceptions import NotFoundError
from app.models.cv import CV
from app.models.user import User
from app.repositories.candidature_repo import CandidatureRepository
from app.schemas.candidature import (
    CandidatureCreate,
    CandidatureDetail,
    CandidatureResponse,
    CandidatureUpdate,
    ContactCreate,
)
from app.services.candidature_services import CandidatureService

OFFER = "Développeur IA agentique — Python, LangChain, FastAPI."


def new_candidature(**overrides) -> CandidatureCreate:
    return CandidatureCreate(
        **{
            "company_name": "Datameid",
            "job_title": "Dev IA",
            "job_description": OFFER,
            "notes": "Relancer vendredi",
            "company_city": "Paris",
            **overrides,
        }
    )


class TestRequiredOnCreate:
    def test_missing_job_description_is_rejected(self):
        with pytest.raises(ValidationError):
            CandidatureCreate(company_name="Datameid", job_title="Dev IA")  # type: ignore[call-arg]

    @pytest.mark.parametrize("blank", ["", "   ", "\n\t "])
    def test_blank_job_description_is_rejected(self, blank):
        with pytest.raises(ValidationError):
            new_candidature(job_description=blank)

    def test_surrounding_whitespace_is_trimmed(self):
        assert new_candidature(job_description=f"  {OFFER}\n").job_description == OFFER

    async def test_is_stored_and_returned_by_the_single_candidature_read(
        self, db_session, test_user
    ):
        created = await CandidatureService(db_session).create_candidature(
            new_candidature(), test_user.id
        )
        assert created.job_description == OFFER

        # The single-candidature endpoint is what the Analyser pre-fills from.
        stored = await CandidatureRepository(db_session).get_by_user_and_id(
            test_user.id, created.id
        )
        assert stored is not None
        assert CandidatureResponse.model_validate(stored).job_description == OFFER


class TestPatchSemantics:
    async def _create(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_candidature(), test_user.id)
        return service, created

    async def test_absent_fields_are_left_alone(self, db_session, test_user):
        service, created = await self._create(db_session, test_user)

        updated = await service.update_user_candidature(
            created.id, CandidatureUpdate(job_title="Lead IA"), test_user.id
        )

        assert updated.job_title == "Lead IA"
        assert updated.notes == "Relancer vendredi"
        assert updated.company_city == "Paris"
        assert updated.job_description == OFFER

    async def test_an_optional_field_sent_as_null_is_cleared(self, db_session, test_user):
        """Regression: nulls used to be dropped, so a field could never be emptied."""
        service, created = await self._create(db_session, test_user)

        updated = await service.update_user_candidature(
            created.id, CandidatureUpdate(notes=None, company_city=None), test_user.id
        )

        assert updated.notes is None
        assert updated.company_city is None
        # Untouched neighbours stay as they were.
        assert updated.job_description == OFFER

    async def test_a_required_field_sent_as_null_is_ignored(self, db_session, test_user):
        service, created = await self._create(db_session, test_user)

        updated = await service.update_user_candidature(
            created.id, CandidatureUpdate(company_name=None, job_title="Lead IA"), test_user.id
        )

        assert updated.company_name == "Datameid"
        assert updated.job_title == "Lead IA"

    async def test_the_job_description_can_be_replaced(self, db_session, test_user):
        service, created = await self._create(db_session, test_user)

        updated = await service.update_user_candidature(
            created.id, CandidatureUpdate(job_description="Nouvelle offre."), test_user.id
        )

        assert updated.job_description == "Nouvelle offre."


# ---------------------------------------------------------------------------
# Contacts and the linked CV
# ---------------------------------------------------------------------------

def contact(name: str, value: str = "x@example.test", kind: str = "email") -> ContactCreate:
    return ContactCreate(name=name, contact_type=kind, value=value)  # type: ignore[arg-type]


async def read_detail(db_session, user, candidature_id) -> CandidatureDetail:
    """The single-candidature read, as the GET endpoint builds it."""
    # A fresh request has a fresh session; here the identity map would hand back
    # the objects (and contact collections) loaded before the write. Dropping
    # them makes the read start from the database, like a new request does.
    db_session.expunge_all()
    stored = await CandidatureRepository(db_session).get_by_user_and_id(user.id, candidature_id)
    assert stored is not None
    return CandidatureDetail.model_validate(stored)


async def make_cv(db_session, owner: User) -> CV:
    cv = CV(
        user_id=owner.id,
        name="cv.pdf",
        file_size_kb=10,
        extension="pdf",
        key=f"test-{uuid.uuid4()}",
        mime_type="application/pdf",
        is_default=False,
    )
    db_session.add(cv)
    await db_session.flush()
    return cv


@pytest.fixture
async def other_user(db_session) -> User:
    user = User(email=f"other-{uuid.uuid4()}@example.test", auth_provider="local", is_active=True)
    db_session.add(user)
    await db_session.flush()
    return user


class TestContacts:
    async def test_contacts_given_at_creation_are_stored(self, db_session, test_user):
        """Regression: they were accepted, then silently dropped."""
        service = CandidatureService(db_session)
        created = await service.create_candidature(
            new_candidature(contacts=[contact("Alice"), contact("Bob", "+33600000000", "phone")]),
            test_user.id,
        )

        detail = await read_detail(db_session, test_user, created.id)

        assert [(c.name, c.contact_type, c.value) for c in detail.contacts] == [
            ("Alice", "email", "x@example.test"),
            ("Bob", "phone", "+33600000000"),
        ]

    async def test_a_candidature_without_contacts_reads_an_empty_list(self, db_session, test_user):
        created = await CandidatureService(db_session).create_candidature(
            new_candidature(), test_user.id
        )
        assert (await read_detail(db_session, test_user, created.id)).contacts == []

    async def test_patch_replaces_the_whole_list(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(
            new_candidature(contacts=[contact("Alice"), contact("Bob")]), test_user.id
        )

        await service.update_user_candidature(
            created.id, CandidatureUpdate(contacts=[contact("Carol")]), test_user.id
        )

        detail = await read_detail(db_session, test_user, created.id)
        assert [c.name for c in detail.contacts] == ["Carol"]

    async def test_patch_without_contacts_leaves_them_alone(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(
            new_candidature(contacts=[contact("Alice")]), test_user.id
        )

        await service.update_user_candidature(
            created.id, CandidatureUpdate(job_title="Lead IA"), test_user.id
        )
        await service.update_user_candidature(
            created.id, CandidatureUpdate(contacts=None), test_user.id
        )

        detail = await read_detail(db_session, test_user, created.id)
        assert [c.name for c in detail.contacts] == ["Alice"]

    async def test_an_empty_list_removes_every_contact(self, db_session, test_user):
        service = CandidatureService(db_session)
        created = await service.create_candidature(
            new_candidature(contacts=[contact("Alice"), contact("Bob")]), test_user.id
        )

        await service.update_user_candidature(
            created.id, CandidatureUpdate(contacts=[]), test_user.id
        )

        assert (await read_detail(db_session, test_user, created.id)).contacts == []


class TestLinkedCv:
    async def test_own_cv_can_be_linked_changed_and_unlinked(self, db_session, test_user):
        service = CandidatureService(db_session)
        first = await make_cv(db_session, test_user)
        second = await make_cv(db_session, test_user)

        created = await service.create_candidature(new_candidature(cv_id=first.id), test_user.id)
        assert created.cv_id == first.id

        changed = await service.update_user_candidature(
            created.id, CandidatureUpdate(cv_id=second.id), test_user.id
        )
        assert changed.cv_id == second.id

        unlinked = await service.update_user_candidature(
            created.id, CandidatureUpdate(cv_id=None), test_user.id
        )
        assert unlinked.cv_id is None

    async def test_someone_elses_cv_is_refused_on_creation(self, db_session, test_user, other_user):
        foreign = await make_cv(db_session, other_user)

        with pytest.raises(NotFoundError):
            await CandidatureService(db_session).create_candidature(
                new_candidature(cv_id=foreign.id), test_user.id
            )

    async def test_someone_elses_cv_is_refused_on_update_and_nothing_changes(
        self, db_session, test_user, other_user
    ):
        service = CandidatureService(db_session)
        created = await service.create_candidature(new_candidature(), test_user.id)
        foreign = await make_cv(db_session, other_user)

        with pytest.raises(NotFoundError):
            await service.update_user_candidature(
                created.id,
                CandidatureUpdate(cv_id=foreign.id, job_title="Changé"),
                test_user.id,
            )

        detail = await read_detail(db_session, test_user, created.id)
        assert detail.cv_id is None
        assert detail.job_title == "Dev IA"
