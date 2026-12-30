"""
Repository for chat conversations and their messages.

Messages are never manipulated outside of a conversation, so both live in this
single repository: the conversation is the aggregate root and the only place
where ownership is checked.
"""

import copy
import uuid
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.chat_conversation import ChatConversation
from app.models.chat_message import ChatMessage
from app.repositories.base import BaseRepository


class ChatConversationRepository(BaseRepository[ChatConversation]):
    """Persistence for ChatConversation + ChatMessage."""

    def __init__(self, db: AsyncSession) -> None:
        super().__init__(ChatConversation, db)

    # -------------------------------------------------------------------------
    # Conversations
    # -------------------------------------------------------------------------
    async def get_for_user(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID
    ) -> ChatConversation | None:
        """
        Fetches a conversation owned by the user.

        This is the ONLY authorization gate for the whole feature — never use
        the inherited get_by_id, which has no ownership filter.
        """
        result = await self.db.execute(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        return result.scalar_one_or_none()

    async def get_for_user_with_messages(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID
    ) -> ChatConversation | None:
        """Same as get_for_user, with the messages eagerly loaded (ordered by seq)."""
        result = await self.db.execute(
            select(ChatConversation)
            .where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == user_id,
            )
            .options(selectinload(ChatConversation.messages))
        )
        return result.scalar_one_or_none()

    async def duplicate(self, source: ChatConversation) -> ChatConversation:
        """
        An independent copy of a conversation, messages included. Does not commit.

        `source.messages` must be loaded (see get_for_user_with_messages). The
        copy keeps the analysis snapshot, the title and every message in order,
        so it can be resumed as it stands — and from then on it lives on its own:
        messages added to either side never show up on the other.
        """
        duplicate = ChatConversation(
            user_id=source.user_id,
            cv_text=source.cv_text,
            job_description=source.job_description,
            score_global=source.score_global,
            recommandations=copy.deepcopy(source.recommandations),
            # Messages keep their seq in the copy, so the cursor stays valid.
            summary=copy.deepcopy(source.summary),
            summarized_up_to_seq=source.summarized_up_to_seq,
            title=source.title,
            last_message_at=source.last_message_at,
            message_count=source.message_count,
            is_archived=source.is_archived,
            ai_provider=source.ai_provider,
            ai_model=source.ai_model,
            language=source.language,
        )
        self.db.add(duplicate)
        await self.db.flush()

        for message in source.messages:
            self.db.add(
                ChatMessage(
                    conversation_id=duplicate.id,
                    seq=message.seq,
                    role=message.role,
                    content=message.content,
                    is_partial=message.is_partial,
                    is_cancelled=message.is_cancelled,
                    reasoning=message.reasoning,
                    output_tokens=message.output_tokens,
                    reasoning_tokens=message.reasoning_tokens,
                )
            )
        await self.db.flush()
        await self.db.refresh(duplicate)
        return duplicate

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        *,
        include_archived: bool = False,
        offset: int = 0,
        limit: int = 20,
    ) -> tuple[list[ChatConversation], int]:
        """Most recently active conversations first."""
        filters: list[Any] = [ChatConversation.user_id == user_id]
        if not include_archived:
            filters.append(ChatConversation.is_archived.is_(False))

        return await self.list_all(
            filters=filters,
            order_by=ChatConversation.last_message_at.desc(),
            offset=offset,
            limit=limit,
        )

    async def touch(
        self,
        conversation: ChatConversation,
        *,
        message_delta: int = 1,
    ) -> ChatConversation:
        """Bumps last_message_at and message_count. Does not commit."""
        conversation.last_message_at = func.now()
        conversation.message_count = (conversation.message_count or 0) + message_delta
        await self.db.flush()
        await self.db.refresh(conversation)
        return conversation

    async def apply_update(
        self,
        conversation: ChatConversation,
        *,
        title: str | None = None,
        is_archived: bool | None = None,
    ) -> ChatConversation:
        """
        Applies a PATCH.

        Assigns attributes directly instead of using BaseRepository.update,
        which skips None values and would therefore be unable to distinguish
        "not provided" from a real value in a partial update.
        """
        if title is not None:
            conversation.title = title
        if is_archived is not None:
            conversation.is_archived = is_archived

        await self.db.flush()
        await self.db.refresh(conversation)
        return conversation

    # -------------------------------------------------------------------------
    # Messages
    # -------------------------------------------------------------------------
    async def next_seq(self, conversation_id: uuid.UUID) -> int:
        """Next free position in the conversation (0 when it is empty)."""
        result = await self.db.execute(
            select(func.coalesce(func.max(ChatMessage.seq), -1) + 1).where(
                ChatMessage.conversation_id == conversation_id
            )
        )
        return int(result.scalar_one())

    async def add_message(
        self,
        conversation_id: uuid.UUID,
        *,
        role: str,
        content: str,
        is_partial: bool = False,
        message_id: uuid.UUID | None = None,
        reasoning: str | None = None,
        output_tokens: int = 0,
        reasoning_tokens: int = 0,
    ) -> ChatMessage:
        """
        Appends a message at the next free seq. Does not commit.

        message_id lets the caller pick the primary key in advance — the
        streaming path needs it, since every SSE frame carries the id of the
        message being written while the row is only inserted at the end. Same
        uuid4 the model would have generated at flush time, so no extra
        collision risk; the primary key still rejects a double insert.
        """
        message = ChatMessage(
            conversation_id=conversation_id,
            seq=await self.next_seq(conversation_id),
            role=role,
            content=content,
            is_partial=is_partial,
            reasoning=reasoning,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        if message_id is not None:
            message.id = message_id
        self.db.add(message)
        await self.db.flush()
        await self.db.refresh(message)
        return message

    async def reopen_question(
        self, conversation: ChatConversation, question: str
    ) -> ChatMessage | None:
        """
        The question the thread ends on, when it is this one and its answer was lost.

        Asking it again must not store it twice: the transcript, and the prompt
        built from it, would repeat it. An answer cut short by a lost connection
        is dropped, the whole one takes its place. Does not commit.
        """
        last = await self.recent_messages(conversation.id, limit=2)
        partial = last.pop() if last and last[-1].role == "assistant" and last[-1].is_partial else None
        if not last or last[-1].role != "user" or last[-1].content != question:
            return None

        if partial is not None:
            await self.db.delete(partial)
            await self.touch(conversation, message_delta=-1)
        # Asked for again: it is no longer the one that was stopped.
        last[-1].is_cancelled = False
        return last[-1]

    async def mark_cancelled(self, conversation_id: uuid.UUID, question_seq: int) -> None:
        """
        Marks what the user stopped: the answer as far as it was kept, or the
        question when nothing of it was. Does not commit.
        """
        result = await self.db.execute(
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id, ChatMessage.seq >= question_seq)
            .order_by(ChatMessage.seq.desc())
            .limit(1)
        )
        if message := result.scalar_one_or_none():
            message.is_cancelled = True

    async def get_message(self, message_id: uuid.UUID) -> ChatMessage | None:
        return await self.db.get(ChatMessage, message_id)

    async def is_answered(self, user_id: uuid.UUID, message_id: uuid.UUID) -> bool:
        """Whether this answer of the user is already kept whole."""
        result = await self.db.execute(
            select(ChatMessage.id)
            .join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id)
            .where(
                ChatMessage.id == message_id,
                ChatMessage.is_partial.is_(False),
                ChatConversation.user_id == user_id,
            )
        )
        return result.scalar_one_or_none() is not None

    async def list_messages(
        self,
        conversation_id: uuid.UUID,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[ChatMessage], int]:
        """Chronological page of messages, ordered by seq."""
        query = (
            select(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.seq.asc())
            .offset(offset)
            .limit(limit)
        )
        count_query = (
            select(func.count())
            .select_from(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id)
        )

        items_result = await self.db.execute(query)
        count_result = await self.db.execute(count_query)

        return list(items_result.scalars().all()), count_result.scalar_one()

    async def recent_messages(
        self,
        conversation_id: uuid.UUID,
        *,
        limit: int,
        before_seq: int | None = None,
        after_seq: int | None = None,
    ) -> list[ChatMessage]:
        """
        The last `limit` messages, returned in ascending seq order.

        Used to build the prompt window: the whole transcript is injected into
        the system prompt alongside the CV and the job offer, so it has to be
        bounded. `before_seq` excludes the turn currently being answered;
        `after_seq` excludes what the conversation summary already covers.
        """
        query = select(ChatMessage).where(ChatMessage.conversation_id == conversation_id)
        if before_seq is not None:
            query = query.where(ChatMessage.seq < before_seq)
        if after_seq is not None:
            query = query.where(ChatMessage.seq > after_seq)

        result = await self.db.execute(
            query.order_by(ChatMessage.seq.desc()).limit(limit)
        )
        return list(reversed(result.scalars().all()))

    async def messages_after(
        self, conversation_id: uuid.UUID, *, after_seq: int | None
    ) -> list[ChatMessage]:
        """Every message past `after_seq` (all of them when None), by ascending seq."""
        query = select(ChatMessage).where(ChatMessage.conversation_id == conversation_id)
        if after_seq is not None:
            query = query.where(ChatMessage.seq > after_seq)

        result = await self.db.execute(query.order_by(ChatMessage.seq.asc()))
        return list(result.scalars().all())

    async def store_summary(
        self,
        conversation_id: uuid.UUID,
        *,
        summary: dict[str, Any],
        up_to_seq: int,
        expected_cursor: int | None,
    ) -> bool:
        """
        Saves a summary and moves the cursor — only if nobody moved it first.

        Compare-and-set on the cursor: two compactions of the same thread can
        overlap (two quick turns, two workers), and both read the same stored
        summary before writing. Without this the second write would silently
        overwrite the first one's items. Returns False when it lost the race;
        the caller just drops its result, the next turn compacts again.

        Does not commit.
        """
        cursor_unchanged = (
            ChatConversation.summarized_up_to_seq.is_(None)
            if expected_cursor is None
            else ChatConversation.summarized_up_to_seq == expected_cursor
        )
        result = await self.db.execute(
            update(ChatConversation)
            .where(ChatConversation.id == conversation_id, cursor_unchanged)
            .values(summary=summary, summarized_up_to_seq=up_to_seq)
            .returning(ChatConversation.id)
        )
        return result.scalar_one_or_none() is not None
