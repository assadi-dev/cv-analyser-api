"""ChatMessage ORM model — one turn inside a chat conversation."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import BaseModel

if TYPE_CHECKING:
    from app.models.chat_conversation import ChatConversation


class ChatMessage(BaseModel):
    """
    A single message in a conversation.

    `seq` — not `created_at` — is the ordering key: TimestampMixin uses
    server_default=func.now(), which in Postgres is the transaction start time,
    so the question and its answer would carry identical timestamps. The UUIDv4
    primary key is not sortable either, which would leave the transcript order
    undefined.

    There is deliberately no user_id here: ownership is resolved once, on the
    conversation, and every message query goes through that gate.
    """

    __tablename__ = "chat_messages"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        comment="0-based position of the message inside its conversation",
    )
    role: Mapped[str] = mapped_column(
        String(20), nullable=False, comment="user | assistant"
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    is_partial: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="True when the client disconnected before the answer was complete",
    )
    is_cancelled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="True when the user stopped the answer: on the cut answer, or on the question",
    )
    reasoning: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="What the model thought before answering, when it exposes it",
    )
    # What the provider reported for the call that wrote this message. 0 is also
    # what a provider that reports no usage leaves behind, and what a user
    # message has: nothing was generated for it.
    output_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="Tokens the model generated for this message (0 for a user message)",
    )
    reasoning_tokens: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="Of output_tokens, those spent thinking, when the provider splits them out",
    )

    conversation: Mapped["ChatConversation"] = relationship(
        "ChatConversation", back_populates="messages"
    )

    __table_args__ = (
        UniqueConstraint("conversation_id", "seq", name="uq_chat_messages_conv_seq"),
        Index("ix_chat_messages_conversation_seq", "conversation_id", "seq"),
    )

    def __repr__(self) -> str:
        return f"<ChatMessage id={self.id} seq={self.seq} role={self.role}>"
