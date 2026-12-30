import asyncio
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any

import anyio

from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.agent_chat import (
    AgentChatState,
    agent_chat_graph,
    build_messages,
    build_system_prompt,
)
from app.core.config import settings
from app.core.database import AsyncSessionFactory
from app.core.exceptions import AIServiceNotConfiguredError, NotFoundError
from app.core.logging import get_logger
from app.core.tracing import start_trace, usage_details
from app.models.chat_conversation import ChatConversation
from app.models.chat_message import ChatMessage
from app.repositories.analyse_repo import AnalyseRepository
from app.repositories.chat_conversation_repo import ChatConversationRepository
from app.repositories.preference_repo import PreferenceRepository
from app.schemas.chat import ChatStreamRequest
from app.services import run_registry
from app.services.chat_compaction_service import (
    ChatCompactionService,
    LLMTarget,
    estimate_tokens,
    fit_history,
    render_summary,
    run_in_background,
)
from app.services.provider_service import ProviderService, provider_error_code
from app.services.reasoning_service import ReasoningService, reasoning_text
from app.services.token_usage_service import TokenUsageTracker

logger = get_logger(__name__)

# _format_history injects the transcript into the system prompt, next to the
# full CV and job description. Without a cap, both the cost and the context
# window grow without bound as a thread gets longer.
#
# This is the last line of defence, not the strategy: past the compaction
# cursor, messages are cut by token budget first (fit_history), and older ones
# are replaced by a summary (chat_compaction_service). This count only matters
# when both are off, or when compaction has fallen behind.
HISTORY_WINDOW = 20

_ROLE_TO_MESSAGE = {"user": HumanMessage, "assistant": AIMessage}


def _chunk_text(chunk: Any) -> str:
    """
    Extrait le texte d'un chunk de message.

    Le contenu est une simple chaîne chez OpenAI/Groq/Mistral, mais une liste de
    blocs ({"type": "text", "text": ...}) chez Anthropic — d'où la normalisation.
    """
    content = getattr(chunk, "content", "")

    if isinstance(content, str):
        return content

    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )

    return ""


def _utc_timestamp() -> str:
    """Current UTC time, as the 'YYYY-MM-DD HH:MM:SS' string the client expects."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _chat_event(
    event_type: str,
    *,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID | None = None,
    chunk: str | None = None,
    content: str = "",
    message: str | None = None,
    error: str | None = None,
    reasoning: str = "",
) -> dict[str, Any]:
    """
    Builds one SSE frame.

    Single place where the wire format is defined, so start / reasoning / token
    / complete / error cannot drift apart.
    """
    event: dict[str, Any] = {
        "type": event_type,
        "conversation_id": str(conversation_id),
        "message": message,
        "complete": event_type == "complete",
    }

    if error is not None:
        event["error"] = error

    if message_id is not None:
        event["data"] = {
            "id": str(message_id),
            "chunk": chunk,
            "content": content,
            "role": "assistant",
            "timestamp": _utc_timestamp(),
        }
        # Only once there is something: a model that does not think never
        # sends the key, so its frames keep the shape they always had.
        if reasoning:
            event["data"]["reasoning"] = reasoning

    return event


def _to_lc_messages(rows: list[ChatMessage]) -> list[BaseMessage]:
    """
    Rehydrates stored rows into LangChain message objects.

    Objects, not dicts: _format_history in agent_chat.py branches on
    isinstance(msg, HumanMessage) to label each line of the transcript.
    """
    return [
        _ROLE_TO_MESSAGE[row.role](content=row.content)
        for row in rows
        if row.role in _ROLE_TO_MESSAGE and row.content
    ]


def _format_recommendations(recommandations: list[dict[str, Any]] | None) -> str:
    """
    Renders the recommendations for the prompt.

    AgentChatState.recommendations is typed str and interpolated straight into
    an f-string, so handing over a list would dump a Python repr into the prompt.
    """
    if not recommandations:
        return "(aucune recommandation disponible)"

    lines = []
    for item in recommandations:
        if not isinstance(item, dict):
            lines.append(f"- {item}")
            continue
        title = item.get("title", "")
        description = item.get("description", "")
        lines.append(f"- {title} : {description}" if title else f"- {description}")

    return "\n".join(lines)


class ChatAgentService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.logger = get_logger(__name__)
        self.compaction = ChatCompactionService()

    # -------------------------------------------------------------------------
    # Phase 1 — resolve the conversation (runs before the response starts)
    # -------------------------------------------------------------------------
    async def open_conversation(
        self, user_id: uuid.UUID, body: ChatStreamRequest
    ) -> tuple[ChatConversation, int]:
        """
        Resumes or creates a conversation, then stores the user's question.

        Called from the route BEFORE the StreamingResponse is built: that is
        what lets a missing conversation surface as a real HTTP 404 instead of
        an SSE error frame sent after a 200 has already gone out.

        Asking again the question whose answer never came resumes it.

        Returns the conversation and the seq of the question.
        """
        repo = ChatConversationRepository(self.db)

        cv_text = body.cv_text or ""
        job_description = body.job_description or ""
        score_global = body.score_global or None
        recommandations = body.recommandations or []
        analyse_id = body.analyse_id or None

        if body.conversation_id is not None:
            conversation = await repo.get_for_user(body.conversation_id, user_id)
            if conversation is None:
                # NotFoundError rather than ForbiddenError: a 403 would confirm
                # the existence of another user's conversation.
                raise NotFoundError(
                    resource="ChatConversation",
                    resource_id=str(body.conversation_id),
                )
            unanswered = await repo.reopen_question(conversation, body.question)
            if unanswered is not None:
                await self.db.commit()
                return conversation, unanswered.seq
        else:
            preference_repo = PreferenceRepository(self.db)
            preference = await preference_repo.get_by_user_id(user_id)
            if preference is None:
                raise NotFoundError(resource="Preference", resource_id=str(user_id))
            if missing := preference.missing_ai_setting:
                raise AIServiceNotConfiguredError(missing, preference.ai_provider)

            # An analyse_id coming from the client must be proven to belong to
            # the caller before we write the link onto that row.
            analyse = None
            if body.analyse_id is not None:
                analyse_repo = AnalyseRepository(self.db)
                analyse = await analyse_repo.get_by_user_and_id(user_id, body.analyse_id)
                if analyse is None:
                    raise NotFoundError(
                        resource="Analyse", resource_id=str(body.analyse_id)
                    )
                
                cv_text = analyse.cv_text
                job_description = analyse.job_description
                score_global = analyse.score_global
                recommandations = analyse.recommandations

            conversation = await repo.create(
                user_id=user_id,
                title=body.question[:255],
                cv_text=cv_text,
                job_description=job_description,
                score_global=score_global,
                recommandations=recommandations,
                ai_provider=preference.ai_provider,
                ai_model=preference.ai_model,
                language=preference.preferred_language,
            )

            # The association lives on the analysis side, and only there.
            if analyse is not None:
                analyse.conversation_id = conversation.id

        user_message = await repo.add_message(
            conversation.id, role="user", content=body.question
        )
        await repo.touch(conversation, message_delta=1)

        # T1 — the question is durable before any LLM call is made.
        await self.db.commit()

        return conversation, user_message.seq

    # -------------------------------------------------------------------------
    # Context resolution
    # -------------------------------------------------------------------------
    async def _resolve_context(
        self, conversation: ChatConversation
    ) -> dict[str, Any]:
        """
        Returns the analysis context the prompt is built from.

        The analysis attached to this conversation wins when there is one, so
        the thread always reasons on the live scores and recommendations. The
        snapshot stored on the conversation is only a fallback, for threads
        started without any analysis.

        Note the consequence of reading live: re-running the analysis changes
        the context of a conversation already under way.
        """
        analyse = await AnalyseRepository(self.db).get_for_conversation(
            conversation.id
        )

        if analyse is not None:
            return {
                "cv_text": analyse.cv_text,
                "job_description": analyse.job_description,
                "score_global": analyse.score_global,
                "recommandations": analyse.recommandations,
                "source": "analyse",
            }

        return {
            "cv_text": conversation.cv_text,
            "job_description": conversation.job_description,
            "score_global": conversation.score_global,
            "recommandations": conversation.recommandations,
            "source": "snapshot",
        }

    # -------------------------------------------------------------------------
    # Prompt building — shared by the stream and the context gauge
    # -------------------------------------------------------------------------
    @staticmethod
    def _prompt_state(
        conversation: ChatConversation,
        context: dict[str, Any],
        *,
        question: str,
        api_key: str = "",
        base_url: str = "",
        reasoning: bool = False,
    ) -> AgentChatState:
        """The graph state for one turn, with the history still to be filled in."""
        return AgentChatState(
            language=conversation.language,
            provider=conversation.ai_provider,
            model=conversation.ai_model,
            api_key=api_key,
            base_url=base_url,
            reasoning=reasoning,
            recommendations=_format_recommendations(context["recommandations"]),
            score=str(context["score_global"])
            if context["score_global"] is not None
            else "non calculé",
            job_description=context["job_description"] or "",
            cv=context["cv_text"] or "",
            messages=[],
            user_message=question,
            summary=render_summary(conversation.summary),
        )

    @staticmethod
    def _fit_history(
        state: AgentChatState, history: list[ChatMessage], question: str
    ) -> list[ChatMessage]:
        """
        Hard ceiling on the prompt, whatever compaction has or has not done:
        what is left of the budget once everything fixed is counted goes to
        the most recent messages, oldest dropped first.
        """
        fixed_tokens = estimate_tokens(build_system_prompt(state)) + estimate_tokens(question)
        return fit_history(
            history,
            settings.chat_context_budget_tokens
            - settings.chat_reply_reserve_tokens
            - fixed_tokens,
        )

    async def estimate_context_tokens(self, conversation: ChatConversation) -> int:
        """
        Estimated size, in tokens, of the prompt the next question would get.

        Built exactly as a turn builds it — CV, job offer, score, recommendations,
        recap and the messages that still fit — only without a question. That is
        what fills the model's context window now, and it follows compaction:
        once older messages are folded into the recap, the figure drops.

        An estimate (see estimate_tokens), not the provider's count.
        """
        history = await ChatConversationRepository(self.db).recent_messages(
            conversation.id,
            limit=HISTORY_WINDOW,
            after_seq=conversation.summarized_up_to_seq,
        )
        state = self._prompt_state(
            conversation, await self._resolve_context(conversation), question=""
        )
        state["messages"] = _to_lc_messages(self._fit_history(state, history, ""))
        return estimate_tokens(build_system_prompt(state))

    # -------------------------------------------------------------------------
    # Phase 2 — stream the answer
    # -------------------------------------------------------------------------
    async def stream_chat(
        self,
        conversation: ChatConversation,
        question: str,
        user_seq: int,
        message_id: uuid.UUID | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """
        Exécute le graphe de chat et émet les événements SSE au fil de l'eau.

        Forme des frames (start → reasoning* → token* → complete, ou error).
        Les frames "reasoning" n'existent que pour un modèle qui réfléchit :
        leur "chunk" est un fragment de sa réflexion, et data.reasoning la
        réflexion accumulée. "complete" la porte aussi, en entier ; les frames
        "token" ne la répètent pas, le client l'a déjà reçue :

            {
              "type": "start" | "reasoning" | "token" | "complete" | "error",
              "conversation_id": str,
              "message": str | None,      # réponse finale sur "complete"
              "error": str,               # sur "error" uniquement
              "complete": bool,           # true sur "complete"
              "data": {
                "id": str,                # id du ChatMessage en base
                "chunk": str | None,      # fragment de cet événement
                "content": str,           # contenu accumulé jusqu'ici
                "reasoning": str,         # réflexion accumulée (si le modèle réfléchit)
                "role": "assistant",
                "timestamp": "YYYY-MM-DD HH:MM:SS"   # UTC
              }
            }
        """
        repo = ChatConversationRepository(self.db)
        preference_repo = PreferenceRepository(self.db)

        preference = await preference_repo.get_by_user_id(conversation.user_id)
        if preference is None:
            raise NotFoundError(
                resource="Preference", resource_id=str(conversation.user_id)
            )

        api_key = ""
        if preference.ai_api_key_encrypted:
            api_key = ProviderService.decrypt_api_key(preference.ai_api_key_encrypted)

        # before_seq excludes the turn being answered: the graph adds it itself
        # via user_message, and including it would repeat the question twice in
        # the prompt. after_seq excludes what the conversation summary already
        # covers: those messages reach the model through the recap, not twice.
        history = await repo.recent_messages(
            conversation.id,
            limit=HISTORY_WINDOW,
            before_seq=user_seq,
            after_seq=conversation.summarized_up_to_seq,
        )

        context = await self._resolve_context(conversation)

        # Asked before the graph runs: only a model that can think is asked to,
        # and the answer is also what the frames below are shaped by.
        base_url = preference.ai_base_url or ""
        reasoning = await ReasoningService().supports_reasoning(
            conversation.ai_provider, conversation.ai_model, base_url
        )

        initial_state = self._prompt_state(
            conversation,
            context,
            question=question,
            api_key=api_key,
            base_url=base_url,
            reasoning=reasoning,
        )
        history = self._fit_history(initial_state, history, question)
        initial_state["messages"] = _to_lc_messages(history)

        # Ne jamais logger initial_state tel quel : il contient la clé API en clair.
        self.logger.info(
            "Chat stream started",
            extra={
                "conversation_id": str(conversation.id),
                "user_id": str(conversation.user_id),
                "provider": conversation.ai_provider,
                "model": conversation.ai_model,
                "history_messages": len(history),
                "summarized_up_to_seq": conversation.summarized_up_to_seq,
                "has_summary": bool(initial_state["summary"]),
                "context_source": context["source"],
                "reasoning": reasoning,
            },
        )

        # Allocated up front so every frame — including "start" — can carry the
        # id of the row the answer will be stored under. Reused as the primary
        # key when the message is finally inserted.
        assistant_message_id = message_id or uuid.uuid4()
        accumulated = ""
        thought = ""
        # Counts what the model reads and writes. Passed through the graph's
        # config so it sees the LLM call inside the node.
        usage = TokenUsageTracker()

        yield _chat_event(
            "start",
            conversation_id=conversation.id,
            message_id=assistant_message_id,
            chunk=None,
            content="",
        )

        trace = start_trace(
            "answer-question",
            key=assistant_message_id,
            input=question,
            conversation_id=conversation.id,
            provider=conversation.ai_provider,
            model=conversation.ai_model,
        )
        call = trace.generation(
            "generate-answer",
            provider=conversation.ai_provider,
            model=conversation.ai_model,
            messages=build_messages(initial_state),
        )

        try:
            # stream_mode="messages" : chaque token produit par le LLM dans un nœud
            # remonte ici sous la forme (chunk, metadata), sans attendre la fin du graphe.
            async for chunk, _metadata in agent_chat_graph.astream(
                initial_state, stream_mode="messages", config=usage.config
            ):
                # Ce mode réémet aussi les messages écrits dans le state par le nœud
                # (dont la question de l'utilisateur) : on ne garde que les tokens du LLM.
                if not isinstance(chunk, AIMessageChunk):
                    continue

                # A chunk carries thinking or answer text, rarely both: each
                # gets its own frame, thinking first.
                thinking = reasoning_text(chunk)
                if thinking:
                    thought += thinking
                    yield _chat_event(
                        "reasoning",
                        conversation_id=conversation.id,
                        message_id=assistant_message_id,
                        chunk=thinking,
                        content=accumulated,
                        reasoning=thought,
                    )

                text = _chunk_text(chunk)
                if not text:
                    continue

                if not accumulated:
                    call.first_token()
                accumulated += text

                yield _chat_event(
                    "token",
                    conversation_id=conversation.id,
                    message_id=assistant_message_id,
                    chunk=text,
                    content=accumulated,
                )

        except asyncio.CancelledError:
            # T3 — the user stopped, or the client hung up. Best effort: keep what
            # was received, flagged as partial. Dropping it would also leave an
            # orphan question, breaking the user/assistant alternation that
            # _format_history assumes.
            #
            # `except CancelledError` and not `finally`: finally also runs on
            # GeneratorExit, where awaiting is illegal.
            #
            # The shield keeps the write whole under an anyio task group, whose
            # cancel scope re-delivers the cancellation on every subsequent await.
            with anyio.CancelScope(shield=True):
                await self._persist_reply(
                    conversation.id,
                    accumulated,
                    is_partial=True,
                    message_id=assistant_message_id,
                    reasoning=thought,
                    # Whatever the provider had reported by then: usually
                    # nothing, since an interrupted call never ends.
                    output_tokens=usage.output_tokens,
                    reasoning_tokens=usage.reasoning_tokens,
                )
            raise
        except Exception as exc:
            cause = provider_error_code(exc)
            call.end(cause)
            trace.end(cause)
            raise
        else:
            # The whole answer is there: too late to stop.
            run_registry.seal_current()
            tokens = None
            if usage.reported:
                tokens = usage_details(
                    input=usage.input_tokens,
                    output=usage.output_tokens,
                    total=usage.total_tokens,
                    cached=usage.cached_tokens,
                    reasoning=usage.reasoning_tokens,
                )
            call.end(usage=tokens, answer=accumulated, reasoning=thought)
            trace.end(answer=accumulated)
        finally:
            # Only if nothing closed them: stopped, or the client hung up.
            outcome = run_registry.interruption()
            call.end(outcome, answer=accumulated, reasoning=thought)
            trace.end(outcome, answer=accumulated)

        # No `except Exception: await self.db.rollback()` here, deliberately.
        # An LLM failure unwinds LangGraph's own anyio task group, and touching
        # the request session while that scope is unwinding raises
        # MissingGreenlet — which replaced the real error and escaped past the
        # route, so the client got a broken stream instead of an error frame.
        # Nothing is pending on this session anyway: the question was committed
        # in open_conversation (T1), everything here is a read, and the reply is
        # written through its own session in _persist_reply.

        # T2 — normal end of stream.
        await self._persist_reply(
            conversation.id,
            accumulated,
            is_partial=False,
            message_id=assistant_message_id,
            reasoning=thought,
            output_tokens=usage.output_tokens,
            reasoning_tokens=usage.reasoning_tokens,
        )

        self.logger.info(
            "Chat reply generated (%d chars)",
            len(accumulated),
            extra={"conversation_id": str(conversation.id)},
        )
        usage.log(
            self.logger,
            "chat",
            provider=conversation.ai_provider,
            model=conversation.ai_model,
            conversation_id=str(conversation.id),
        )

        self._schedule_compaction(
            conversation,
            LLMTarget(
                provider=conversation.ai_provider,
                model=conversation.ai_model,
                api_key=api_key,
                base_url=base_url,
            ),
            # What the model actually read, when it says so; else our estimate
            # of the prompt we built. Plus the answer, which the next turn's
            # prompt will carry.
            prompt_tokens=(
                usage.input_tokens
                if usage.reported
                else estimate_tokens(build_system_prompt(initial_state) + question)
            ),
            reply=accumulated,
        )

        yield _chat_event(
            "complete",
            conversation_id=conversation.id,
            message_id=assistant_message_id,
            chunk=None,
            content=accumulated,
            message=accumulated,
            reasoning=thought,
        )

    # -------------------------------------------------------------------------
    # Compaction
    # -------------------------------------------------------------------------
    def _schedule_compaction(
        self,
        conversation: ChatConversation,
        target: LLMTarget,
        *,
        prompt_tokens: int,
        reply: str,
    ) -> None:
        """
        Starts compacting the thread in the background when its next prompt is
        expected to get close to the budget.

        After the answer, never before: the user is not made to wait for a
        summary. Detached from the request (its own sessions, its own task) so
        that closing the stream does not cancel it half-way. If it has not
        finished by the next turn, that turn simply runs on the window.
        """
        if not self.compaction.should_compact(prompt_tokens + estimate_tokens(reply)):
            return

        run_in_background(self.compaction.compact(conversation.id, target))

    # -------------------------------------------------------------------------
    # Persistence helper
    # -------------------------------------------------------------------------
    async def _persist_reply(
        self,
        conversation_id: uuid.UUID,
        content: str,
        *,
        is_partial: bool,
        message_id: uuid.UUID | None = None,
        reasoning: str = "",
        output_tokens: int = 0,
        reasoning_tokens: int = 0,
    ) -> None:
        """
        Stores the assistant's answer in its OWN session, then commits.

        get_db commits once, after the stream is exhausted — and on client
        disconnect Starlette raises asyncio.CancelledError, which inherits from
        BaseException and therefore escapes get_db's `except Exception`. Nothing
        would be written. A dedicated session also keeps this usable while the
        request session is being torn down.
        """
        if not content:
            return

        try:
            async with AsyncSessionFactory() as session:
                repo = ChatConversationRepository(session)
                await repo.add_message(
                    conversation_id,
                    role="assistant",
                    content=content,
                    is_partial=is_partial,
                    message_id=message_id,
                    reasoning=reasoning or None,
                    output_tokens=output_tokens,
                    reasoning_tokens=reasoning_tokens,
                )
                conversation = await repo.get_by_id(conversation_id)
                if conversation is not None:
                    await repo.touch(conversation, message_delta=1)
                await session.commit()
        except Exception as exc:
            # Never mask a cancellation or an LLM error with a persistence error.
            self.logger.error(
                "Failed to persist assistant reply",
                exc_info=exc,
                extra={
                    "conversation_id": str(conversation_id),
                    "is_partial": is_partial,
                },
            )
