"""
The analyses and chat answers being produced, so that their user can stop one.

A client names its run with an id of its own, the one the result takes: it
sends it with the request, and gives it back to stop. The work runs in a task
apart from the response, which can then be cancelled wherever it is.

Kept in memory: the API runs as a single process. With several, a stop would
reach a process that does not have the run.
"""

import asyncio
import contextvars
import json
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from typing import Any

import anyio

from app.core.logging import get_logger
from app.core.tracing import CANCELED, INTERRUPTED

logger = get_logger(__name__)

CANCELLED_MESSAGE = "Traitement annulé par l'utilisateur"

# The last thing a producer puts on its queue.
END = object()

# How long a run is remembered once over, or a stop that came before its run.
_KEPT_SECONDS = 60

RunKey = tuple[str, uuid.UUID]


class Run:
    """One analysis or chat answer, from its request to its last event."""

    def __init__(self) -> None:
        self.is_stopped = False
        """The user asked for it. A connection merely lost leaves this False."""
        self._is_sealed = False
        self._is_cancelled = False
        self._task: asyncio.Task[None] | None = None

    def start(self, task: asyncio.Task[None]) -> None:
        self._task = task
        if self.is_stopped:
            self._cancel()

    def stop(self) -> bool:
        """Stops the run for its user. False when it is too late to."""
        if self._is_sealed:
            return False
        self.is_stopped = True
        self._cancel()
        return True

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def interrupt(self) -> None:
        """Ends the work nobody waits for any more."""
        if not self._is_sealed:
            self._cancel()

    def seal(self) -> None:
        """The result is being saved, or the run is over: no more stopping."""
        self._is_sealed = True

    def _cancel(self) -> None:
        # Only once: a second one would cut short what the first left to tidy up.
        if self._task is not None and not self._is_cancelled:
            self._is_cancelled = True
            self._task.cancel()


_runs: dict[RunKey, Run] = {}
_current: contextvars.ContextVar[Run | None] = contextvars.ContextVar("run", default=None)


def _forget_later(key: RunKey, run: Run) -> None:
    def forget() -> None:
        if _runs.get(key) is run:
            del _runs[key]

    asyncio.get_running_loop().call_later(_KEPT_SECONDS, forget)


def stop(user_id: str, run_id: uuid.UUID) -> bool:
    """
    Stops a run of this user. False when its result is already being kept.

    A stop can overtake its own request, still on its way: it is remembered,
    and the run stops as it starts.
    """
    key = (user_id, run_id)
    run = _runs.get(key)
    if run is None:
        run = _runs[key] = Run()
        _forget_later(key, run)
    return run.stop()


def is_running(user_id: str, run_id: uuid.UUID) -> bool:
    run = _runs.get((user_id, run_id))
    return run is not None and run.is_running


def seal_current() -> None:
    """Called by the work itself, once it starts saving its result."""
    if run := _current.get():
        run.seal()


def interruption() -> str:
    """How to trace work cut short: its user stopped it, or nobody was listening any more."""
    run = _current.get()
    return CANCELED if run and run.is_stopped else INTERRUPTED


def _frame(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


async def follow(
    user_id: str,
    run_id: uuid.UUID | None,
    produce: Callable[[asyncio.Queue[Any]], Coroutine[Any, Any, None]],
    *,
    on_stopped: Callable[[], Awaitable[None]] | None = None,
    cancelled_event: dict[str, Any] | None = None,
) -> AsyncGenerator[str, None]:
    """
    Runs `produce` in its own task and yields the frames it queues, until END.

    A run its user stops ends with a "cancelled" event, which carries
    `cancelled_event`. It is sent once everything is tidied up and `on_stopped`
    has run: the client can ask for something else straight away.
    """
    key = (user_id, run_id) if run_id is not None else None
    run = (_runs.get(key) if key else None) or Run()
    if key:
        _runs[key] = run

    queue: asyncio.Queue[Any] = asyncio.Queue()
    # The task copies the context: that is how the work finds its own run.
    token = _current.set(run)
    task = asyncio.create_task(produce(queue))
    _current.reset(token)
    # A task cancelled before it began never reaches its own last line.
    task.add_done_callback(lambda _: queue.put_nowait(END))
    run.start(task)

    try:
        while (frame := await queue.get()) is not END:
            yield frame
    finally:
        run.interrupt()
        # Shielded, and `wait` rather than `await task`: a lost connection
        # cancels this code again and again, which must reach neither the
        # work being tidied up nor the database session it still uses.
        with anyio.CancelScope(shield=True):
            await asyncio.wait({task})
            if not task.cancelled() and (error := task.exception()):
                logger.error("Run failed", exc_info=error, extra={"user_id": user_id})
            if run.is_stopped and on_stopped is not None:
                try:
                    await on_stopped()
                except Exception as exc:
                    logger.error("Stop not recorded", exc_info=exc, extra={"user_id": user_id})
        run.seal()
        if key:
            _forget_later(key, run)

    if run.is_stopped:
        yield _frame({**(cancelled_event or {}), "type": "cancelled", "message": CANCELLED_MESSAGE})
