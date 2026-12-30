"""Stopping a run: by its user, or because nobody is listening any more."""

import asyncio
import uuid

import pytest

from app.services import run_registry

USER = "user"


@pytest.fixture(autouse=True)
def _no_run_left_over():
    run_registry._runs.clear()


class Work:
    """Queues one frame, then waits for ever. Tidies up when cancelled."""

    def __init__(self, seals: bool = False):
        self.seals = seals
        self.cancellations = 0
        self.tidied = False
        self.may_end = asyncio.Event()

    async def __call__(self, queue):
        if self.seals:
            run_registry.seal_current()
        await queue.put("first")
        try:
            await self.may_end.wait()
        except asyncio.CancelledError:
            self.cancellations += 1
            await asyncio.sleep(0.01)
            self.tidied = True
            raise
        await queue.put("last")


async def test_the_stream_ends_with_cancelled_once_tidied():
    run_id, work = uuid.uuid4(), Work()
    frames = run_registry.follow(USER, run_id, work)
    assert await anext(frames) == "first"

    assert run_registry.stop(USER, run_id)
    last = await anext(frames)

    assert '"cancelled"' in last
    assert work.tidied
    assert work.cancellations == 1


async def test_only_its_owner_stops_it():
    run_id, work = uuid.uuid4(), Work()
    frames = run_registry.follow(USER, run_id, work)
    await anext(frames)

    run_registry.stop("someone else", run_id)
    work.may_end.set()

    assert [frame async for frame in frames] == ["last"]


async def test_too_late_once_the_result_is_being_saved():
    run_id, work = uuid.uuid4(), Work(seals=True)
    frames = run_registry.follow(USER, run_id, work)
    await anext(frames)

    assert not run_registry.stop(USER, run_id)
    work.may_end.set()

    assert [frame async for frame in frames] == ["last"]


async def test_a_lost_connection_cancels_the_work_and_waits_for_it():
    run_id, work = uuid.uuid4(), Work()
    frames = run_registry.follow(USER, run_id, work)
    reading = asyncio.create_task(anext(frames))
    await reading
    reading = asyncio.create_task(anext(frames))
    await asyncio.sleep(0)

    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading

    assert work.tidied
    assert work.cancellations == 1


@pytest.mark.parametrize(("by_its_user", "outcome"), [(True, "canceled"), (False, "interrupted")])
async def test_the_work_knows_why_it_was_cut(by_its_user, outcome):
    run_id, seen = uuid.uuid4(), []

    async def work(queue):
        await queue.put("first")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            seen.append(run_registry.interruption())
            raise

    frames = run_registry.follow(USER, run_id, work)
    await anext(frames)
    if by_its_user:
        run_registry.stop(USER, run_id)
        await anext(frames)
    else:
        await frames.aclose()

    assert seen == [outcome]
