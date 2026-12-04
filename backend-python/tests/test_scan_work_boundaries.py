"""Admission isolation, cached falsy values, and task cancellation edge cases."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services.cache import TTLCache
from app.services.scan_work import ScanWorkBudget


@pytest.mark.parametrize("value", [0, False, [], {}])
async def test_cached_falsy_values_need_no_compute_or_client_credit(value):
    budget = ScanWorkBudget(misses_per_minute=1)
    cache = TTLCache()
    compute = AsyncMock(return_value="unused")
    cache.set("warm", value, 300)
    assert await budget.run(cache, "warm", compute, client_key="client") == value
    compute.assert_not_awaited()
    assert await budget.run(cache, "cold", compute, client_key="client") == "unused"


@pytest.mark.parametrize("capacity", [0, -1])
def test_invalid_capacity_cannot_disable_admission_control(capacity):
    with pytest.raises(ValueError, match="positive"):
        ScanWorkBudget(max_concurrent=capacity)


async def test_identical_keys_in_distinct_caches_do_not_share_private_results():
    budget = ScanWorkBudget(max_concurrent=2)
    started = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()

    async def compute(index):
        started[index].set()
        await release.wait()
        return index

    tasks = [asyncio.create_task(budget.run(TTLCache(), "same", lambda i=i: compute(i)))
             for i in range(2)]
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in started)), 2)
    finally:
        release.set()
        results = await asyncio.gather(*tasks)
    assert results == [0, 1]


async def test_joining_work_does_not_spend_the_joining_clients_miss_credit():
    budget = ScanWorkBudget(misses_per_minute=1)
    cache = TTLCache()
    started, release = asyncio.Event(), asyncio.Event()
    compute = AsyncMock(return_value="next")

    async def slow():
        started.set()
        await release.wait()
        return "shared"

    first = asyncio.create_task(budget.run(cache, "same", slow, client_key="first"))
    second = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        second = asyncio.create_task(budget.run(cache, "same", compute, client_key="second"))
        await asyncio.sleep(0)
        compute.assert_not_awaited()
    finally:
        release.set()
        await first
        if second is not None:
            assert await second == "shared"
    assert await budget.run(cache, "new", compute, client_key="second") == "next"
    with pytest.raises(HTTPException) as error:
        await budget.run(cache, "third", compute, client_key="second")
    assert error.value.status_code == 429


async def test_cancelling_one_waiter_does_not_cancel_another_waiter_or_the_worker():
    budget = ScanWorkBudget(max_concurrent=1)
    cache = TTLCache()
    started, release = asyncio.Event(), asyncio.Event()

    async def compute():
        started.set()
        await release.wait()
        return "complete"

    first = asyncio.create_task(budget.run(cache, "same", compute))
    second = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        second = asyncio.create_task(budget.run(cache, "same", compute))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not second.done()
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)
        if second is not None:
            assert await second == "complete"
    assert not budget._tasks


async def test_self_cancelled_computation_releases_its_slot_for_retry():
    budget = ScanWorkBudget(max_concurrent=1)
    cache = TTLCache()

    async def cancelled():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await budget.run(cache, "same", cancelled)
    compute = AsyncMock(return_value="retried")
    assert await budget.run(cache, "same", compute) == "retried"
    assert not budget._tasks
