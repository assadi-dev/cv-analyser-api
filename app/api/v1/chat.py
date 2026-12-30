"""
Chat router — streaming conversation with the AI assistant, persisted.
"""

import asyncio
import json
import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import PaginationParams, get_current_user_id
from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.schemas.chat import (
    ChatContextUsage,
    ChatConversationDetail,
    ChatConversationUpdate,
    ChatMessageResponse,
    ChatStopResponse,
    ChatStreamRequest,
)
from app.schemas.common import DeleteResponse, PaginatedResponse
from app.services import run_registry
from app.services.chat_agent_services import ChatAgentService
from app.services.chat_context_service import ChatContextService
from app.services.provider_service import provider_error_code

logger = get_logger(__name__)

router = APIRouter(prefix="/chat", tags=["Chat"])


@router.post(
    "/stream-chat-anonymously",
    response_class=StreamingResponse,
    summary="Send a message to the AI assistant and stream the answer (SSE)",
    description=(
        "Runs the chat agent and streams the answer token by token using "
        "Server-Sent Events (SSE). Events: start → reasoning* → token* → complete "
        "(or error, or cancelled once the user stops it). "
        "`reasoning` frames only come from a model that thinks; they carry a fragment of "
        "its thinking in `data.chunk` and the thinking so far in `data.reasoning`. "
        "Every event carries the conversation_id; pass it back to resume the thread."
    ),
)
async def chat_stream(
    body: ChatStreamRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """
    SSE streaming endpoint for the chat.

    Each frame is a JSON-encoded line: data: {...}\\n\\n
    """
    service = ChatAgentService(db)
    message_id = body.message_id
    if message_id is not None and (
        run_registry.is_running(user_id, message_id)
        or await ChatConversationRepository(db).get_message(message_id) is not None
    ):
        raise ConflictError(detail="A message already has this id.")

    # Resolved BEFORE the StreamingResponse: an unknown or foreign
    # conversation_id must be a real HTTP 404, not an SSE error frame sent
    # after a 200 has already gone out. It is also what makes the id available
    # for the response header.
    conversation, user_seq = await service.open_conversation(uuid.UUID(user_id), body)

    conversation_id = conversation.id

    async def produce(queue: asyncio.Queue) -> None:
        try:
            events = service.stream_chat(conversation, body.question, user_seq, message_id)
            async for event in events:
                # ensure_ascii=False : sinon json.dumps échappe les accents
                # en séquences \\uXXXX dans les frames SSE.
                await queue.put(f"data: {json.dumps(event, ensure_ascii=False)}\n\n")
        except Exception as exc:
            logger.error(
                "SSE chat stream error",
                exc_info=exc,
                extra={"user_id": user_id, "conversation_id": str(conversation_id)},
            )
            error_event = {
                "type": "error",
                "conversation_id": str(conversation_id),
                "message": None,
                "error": "Chat failed. Please try again.",
                # Same codes as the provider test: a refused key is the user's to fix.
                "error_code": provider_error_code(exc),
                "complete": False,
            }
            await queue.put(f"data: {json.dumps(error_event, ensure_ascii=False)}\n\n")

    async def mark_cancelled() -> None:
        # The work was cut anywhere, a query maybe: the session starts over.
        await db.rollback()
        await ChatConversationRepository(db).mark_cancelled(conversation_id, user_seq)
        await db.commit()

    async def event_generator():
        try:
            async for frame in run_registry.follow(
                user_id,
                message_id,
                produce,
                on_stopped=mark_cancelled,
                # Stopped before "start": the client learns the thread here.
                cancelled_event={"conversation_id": str(conversation_id)},
            ):
                yield frame
        except asyncio.CancelledError:
            logger.info(
                "Client déconnecté",
                extra={"user_id": user_id, "conversation_id": str(conversation_id)},
            )
            raise

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # Disable Nginx buffering
            "X-Conversation-Id": str(conversation.id),
        },
    )


@router.post(
    "/messages/{message_id}/stop",
    response_model=ChatStopResponse,
    summary="Stop an answer in progress",
)
async def stop_answer(
    message_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> ChatStopResponse:
    """
    Stops the answer this user asked for with this `message_id`, wherever it is.
    The call to the AI service is dropped, what was received is kept, and the
    stream ends with a "cancelled" event.

    `cancelled` is False when it is too late: the whole answer is there.
    A stop that comes before its answer is remembered for a short while.
    """
    is_over = await ChatConversationRepository(db).is_answered(uuid.UUID(user_id), message_id)
    if is_over or not run_registry.stop(user_id, message_id):
        return ChatStopResponse(cancelled=False)
    return ChatStopResponse(cancelled=True, message=run_registry.CANCELLED_MESSAGE)


@router.get(
    "/context",
    response_model=ChatContextUsage,
    summary="Model and context-window usage of a conversation",
    description=(
        "The model the conversation runs on, its context window when the provider "
        "publishes one, and how much of it the next prompt takes (estimated). "
        "Without `conversation_id`, answers for the model a new conversation would "
        "start on, with nothing used yet."
    ),
)
async def get_chat_context(
    conversation_id: uuid.UUID | None = Query(default=None),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> ChatContextUsage:
    return await ChatContextService(db).usage(uuid.UUID(user_id), conversation_id)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=PaginatedResponse[ChatMessageResponse],
    summary="Replay a conversation",
)
async def list_conversation_messages(
    conversation_id: uuid.UUID,
    pagination: PaginationParams = Depends(),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[ChatMessageResponse]:
    repo = ChatConversationRepository(db)

    conversation = await repo.get_for_user(conversation_id, uuid.UUID(user_id))
    if conversation is None:
        raise NotFoundError(
            resource="ChatConversation", resource_id=str(conversation_id)
        )

    items, total = await repo.list_messages(
        conversation_id, offset=pagination.offset, limit=pagination.limit
    )
    return PaginatedResponse.build(
        items=[ChatMessageResponse.model_validate(item) for item in items],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
    )


@router.patch(
    "/conversations/{conversation_id}",
    response_model=ChatConversationDetail,
    summary="Rename or archive a conversation",
)
async def update_conversation(
    conversation_id: uuid.UUID,
    body: ChatConversationUpdate,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> ChatConversationDetail:
    repo = ChatConversationRepository(db)

    conversation = await repo.get_for_user(conversation_id, uuid.UUID(user_id))
    if conversation is None:
        raise NotFoundError(
            resource="ChatConversation", resource_id=str(conversation_id)
        )

    updated = await repo.apply_update(
        conversation, title=body.title, is_archived=body.is_archived
    )
    return ChatConversationDetail.model_validate(updated)


@router.delete(
    "/conversations/{conversation_id}",
    response_model=DeleteResponse,
    summary="Delete a conversation and all its messages",
)
async def delete_conversation(
    conversation_id: uuid.UUID,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> DeleteResponse:
    repo = ChatConversationRepository(db)

    conversation = await repo.get_for_user(conversation_id, uuid.UUID(user_id))
    if conversation is None:
        raise NotFoundError(
            resource="ChatConversation", resource_id=str(conversation_id)
        )

    # Messages go with it: FK ON DELETE CASCADE + ORM delete-orphan.
    await repo.delete(conversation)
    return DeleteResponse(id=conversation_id)
