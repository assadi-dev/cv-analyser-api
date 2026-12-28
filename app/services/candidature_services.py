
from app.schemas.candidature import CandidatureUpdate
from app.core.exceptions import NotFoundError
from sqlalchemy.ext.asyncio.session import AsyncSession
from app.models.analyse import Analyse
from app.models.candidature_status_event import CandidatureStatusEvent
from app.models.kanban import Kanban
from app.repositories.analyse_repo import AnalyseRepository
from app.repositories.candidature_repo import CandidatureRepository
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.repositories.contact_repo import ContactRepository
from app.repositories.cv_repo import CVRepository
from app.repositories.job_board_repo import JobBoardRepository
from app.repositories.kanban_repo import KanbanRepository
from app.repositories.stats_repo import StatsRepository
from app.schemas.candidature import (
    BoardCard,
    CandidatureCreate,
    CandidatureMove,
    CandidatureMoveResponse,
    CandidatureResponse,
    CandidatureStatus,
    KanbanBoardResponse,
)
from typing import get_args
from app.core.logging import get_logger
from app.services.stats_calculator import read_progress
from app.factory.candidature_factory import CandidatureFactory
import uuid
logger = get_logger(__name__)

# Optional columns a PATCH may clear by sending an explicit null. Every other
# field is required (or has a default), so a null there is ignored rather than
# written — the database would refuse it.
CLEARABLE_FIELDS = frozenset(
    {
        "company_city",
        "contract_type",
        "work_mode",
        "job_board_id",
        "source_name",
        "source_url",
        "cv_id",
        "job_description",
        "notes",
    }
)


class CandidatureService:
    """
    Candidature use cases.

    Note on `status`: it is stored twice — on `candidatures.status` and on
    `kanban.status`. Every method here that writes a status must write both,
    in the same transaction. See the debt note on app/models/kanban.py for
    why, and how to repay it. A change also goes through `_record_status`,
    which keeps its date.
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self.candidature_repo = CandidatureRepository(db)
        self.contact_repo = ContactRepository(db)
        self.cv_repo = CVRepository(db)
        self.job_board_repo = JobBoardRepository(db)
        self.analyse_repo = AnalyseRepository(db)
        self.conversation_repo = ChatConversationRepository(db)
        self.kanban_repo = KanbanRepository(db)

    def _record_status(self, user_id: uuid.UUID, candidature_id: uuid.UUID, status: str) -> None:
        """Adds a status to the history. Written with the change itself, or not at all."""
        self.db.add(
            CandidatureStatusEvent(user_id=user_id, candidature_id=candidature_id, status=status)
        )

    async def _assert_cv_owned(self, user_id: uuid.UUID, cv_id: uuid.UUID | None) -> None:
        """
        Refuses a CV that is not the user's.

        `cv_id` comes from the client, and a foreign key alone would happily
        link someone else's CV. Answered as not found, like any other
        resource the user does not own.
        """
        if cv_id is None:
            return
        if await self.cv_repo.get_by_user_and_id(user_id, cv_id) is None:
            raise NotFoundError(resource="CV", resource_id=str(cv_id))

    async def _assert_job_board_owned(self, user_id: uuid.UUID, job_board_id: uuid.UUID | None) -> None:
        """Same reasoning as `_assert_cv_owned`."""
        if job_board_id is None:
            return
        if await self.job_board_repo.get_by_user_and_id(user_id, job_board_id) is None:
            raise NotFoundError(resource="JobBoard", resource_id=str(job_board_id))

    async def _copy_analyse_for(
        self, user_id: uuid.UUID, analyse_id: uuid.UUID | None
    ) -> Analyse | None:
        """
        Gives a new candidature its own copy of an analysis.

        One analysis record per candidature, even for the same offer: nothing is
        shared, so re-analysing or chatting on one never changes another. The
        copy carries the scores, the recommendations and — when the analysis has
        one — a copy of the chat conversation as it stands.

        `analyse_id` comes from the client, so it must be the user's (same
        reasoning as `_assert_cv_owned`): the foreign key alone would copy
        someone else's analysis, chat included. Answered as not found.
        """
        if analyse_id is None:
            return None

        source = await self.analyse_repo.get_by_user_and_id(user_id, analyse_id)
        if source is None:
            raise NotFoundError(resource="Analyse", resource_id=str(analyse_id))

        conversation_id = None
        if source.conversation_id is not None:
            conversation = await self.conversation_repo.get_for_user_with_messages(
                source.conversation_id, user_id
            )
            if conversation is not None:
                conversation_id = (await self.conversation_repo.duplicate(conversation)).id

        return await self.analyse_repo.duplicate(source, conversation_id=conversation_id)

    async def create_candidature(self, inputs: CandidatureCreate, user_id: uuid.UUID) -> CandidatureResponse:
        await self._assert_cv_owned(user_id, inputs.cv_id)
        await self._assert_job_board_owned(user_id, inputs.job_board_id)
        analyse = await self._copy_analyse_for(user_id, inputs.analyse_id)
        candidature = CandidatureFactory.candidature_create_to_model(inputs, user_id)
        if analyse is not None:
            candidature.analyse_id = analyse.id
        candidature = await self.candidature_repo.create_candidature(candidature)
        # Same transaction as the candidature itself: a card without a board
        # entry would sort last in every list until someone noticed.
        await self.kanban_repo.create_entry(
            candidature_id=candidature.id,
            user_id=user_id,
            status=candidature.status,
        )
        self._record_status(user_id, candidature.id, candidature.status)
        candidature_response = CandidatureFactory.candidature_model_to_response(candidature)
        logger.info(
                "Candidature created",
                extra={
                    "user_id": user_id,
                    "candidature_id": str(candidature.id),
                    "company": candidature.company_name,
                    "job_title": candidature.job_title
                },
            )  
        if inputs.contacts:
            await self.contact_repo.create_many(candidature.id, inputs.contacts)

        return candidature_response


    async def get_board(self, user_id: uuid.UUID) -> KanbanBoardResponse:
        """
        Builds the board: every column, cards already grouped and ordered.

        The client renders this as-is — it groups nothing and sorts nothing,
        which also removes any chance of the board and the API disagreeing on
        what order a column is in.

        Columns come from the CandidatureStatus literal rather than from the
        data, so an empty column is still returned. Dropping empty columns
        would make one disappear as its last card leaves, leaving nowhere to
        drop a card back into.
        """
        columns: dict[str, list[BoardCard]] = {
            status: [] for status in get_args(CandidatureStatus)
        }

        history: dict[uuid.UUID, list] = {}
        for event in await StatsRepository(self.db).list_status_events(user_id):
            history.setdefault(event.candidature_id, []).append(event)

        for candidature, board_status, score in await self.candidature_repo.list_board_for_user(user_id):
            # The same reading as the dashboard: both must give the same date.
            progress = read_progress(
                candidature.status, history.get(candidature.id, []), candidature.created_at
            )
            card = BoardCard.model_validate(candidature).model_copy(
                update={"score": score, "sent_at": progress.sent_at}
            )
            # A status outside the known set would otherwise be silently
            # dropped; give it a column rather than losing the card.
            columns.setdefault(board_status, []).append(card)

        return KanbanBoardResponse(columns=columns)


    async def update_user_candidature(self, candidature_id: uuid.UUID, inputs: CandidatureUpdate, user_id: uuid.UUID) -> CandidatureResponse:
        candidature = await self.candidature_repo.get_by_user_and_id(user_id, candidature_id)
        if candidature is None:
            raise NotFoundError(resource="Candidature", resource_id=str(candidature_id))
        # `exclude_unset`, not `exclude_none`: a field that is absent is left
        # alone, while one sent as null is a request to clear it.
        changes = {
            field: value
            for field, value in inputs.model_dump(exclude_unset=True).items()
            if value is not None or field in CLEARABLE_FIELDS
        }
        # Contacts live in their own table: they are replaced as a whole, not
        # set as a column. Left out of `changes` so they never reach setattr.
        changes.pop("contacts", None)
        await self._assert_cv_owned(user_id, changes.get("cv_id"))
        await self._assert_job_board_owned(user_id, changes.get("job_board_id"))
        previous_status = candidature.status
        updated = await self.candidature_repo.apply_changes(candidature, changes)
        if inputs.contacts is not None:
            await self.contact_repo.replace_all(candidature_id, inputs.contacts)
        # The generic update accepts `status` too. This is the write path that
        # gets forgotten — it reads as unrelated to the board — and it is how
        # the two status columns drift apart.
        if inputs.status is not None:
            entry = await self._ensure_entry(user_id, candidature_id, updated.status)
            await self.kanban_repo.set_status(entry, inputs.status)
            if inputs.status != previous_status:
                self._record_status(user_id, candidature_id, inputs.status)
        return CandidatureResponse.model_validate(updated)


    async def set_status_candidature(self, candidature_id: uuid.UUID, user_id: uuid.UUID, status: str) -> CandidatureResponse:
        candidature = await self.candidature_repo.get_by_user_and_id(user_id, candidature_id)
        if candidature is None:
            raise NotFoundError(resource="Candidature", resource_id=str(candidature_id))
        if status != candidature.status:
            self._record_status(user_id, candidature_id, status)
        updated = await self.candidature_repo.update(candidature, status=status)
        # Coming from the status select, not the board: there is no drop index,
        # so the card lands at the end of its target column.
        entry = await self._ensure_entry(user_id, candidature_id, updated.status)
        await self.kanban_repo.set_status(entry, status)
        logger.info(
                "Candidature status updated",
                extra={
                    "user_id": user_id,
                    "candidature_id": str(candidature_id),
                    "new_status": status,
                },
            )
        return CandidatureResponse.model_validate(updated)


    async def move_candidature(self, candidature_id: uuid.UUID, user_id: uuid.UUID, inputs: CandidatureMove) -> CandidatureMoveResponse:
        """
        Places a card at an explicit rank on the board (drag & drop).

        Unlike `set_status_candidature`, this one carries a drop point: the
        neighbours framing it decide the rank. It also mirrors the status onto
        `candidatures.status`, so a drag stays visible on the list view.
        """
        candidature = await self.candidature_repo.get_by_user_and_id(user_id, candidature_id)
        if candidature is None:
            raise NotFoundError(resource="Candidature", resource_id=str(candidature_id))

        entry = await self._ensure_entry(user_id, candidature_id, candidature.status)
        moved = await self.kanban_repo.move(
            entry,
            status=inputs.status,
            before_id=inputs.before_id,
            after_id=inputs.after_id,
        )
        # Reordering inside a column is not a change of status.
        if inputs.status != candidature.status:
            self._record_status(user_id, candidature_id, inputs.status)
        await self.candidature_repo.update(candidature, status=inputs.status)

        logger.info(
                "Candidature moved on board",
                extra={
                    "user_id": user_id,
                    "candidature_id": str(candidature_id),
                    "new_status": moved.status,
                    "new_position": moved.position,
                },
            )
        return CandidatureMoveResponse(status=moved.status, position=moved.position)


    async def delete_user_candidature(self, candidature_id: uuid.UUID, user_id: uuid.UUID) -> None:
        candidature = await self.candidature_repo.get_by_user_and_id(user_id, candidature_id)
        if candidature is None:
            raise NotFoundError(resource="Candidature", resource_id=str(candidature_id))
        # The board entry goes with it via ON DELETE CASCADE. The hole it
        # leaves in the column's numbering is never filled back in — moves
        # compare positions, they do not index into them.
        await self.candidature_repo.delete(candidature)
        logger.info(
                "Candidature deleted",
                extra={
                    "user_id": user_id,
                    "candidature_id": str(candidature_id),
                },
            )  


    async def delete_all_user_candidature(self, user_id: uuid.UUID) -> None:
        await self.candidature_repo.delete_all_user_candidature(user_id)
        logger.info(
                "All candidatures deleted",
                extra={
                    "user_id": user_id,
                },
            )  


    async def _ensure_entry(self, user_id: uuid.UUID, candidature_id: uuid.UUID, status: str) -> Kanban:
        """
        Returns the board entry of a candidature, creating it if it is missing.

        Every candidature should have one — the migration backfilled the
        existing rows and creation makes one — but a missing entry would
        otherwise turn an ordinary status change into a 500.
        """
        entry = await self.kanban_repo.get_by_candidature(user_id, candidature_id)
        if entry is not None:
            return entry
        return await self.kanban_repo.create_entry(
            candidature_id=candidature_id,
            user_id=user_id,
            status=status,
        )
