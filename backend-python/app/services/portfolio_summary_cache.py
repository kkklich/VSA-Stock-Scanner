"""Bounded memoization of private portfolio calculations, keyed by their inputs."""

import json
from hashlib import sha256

from starlette.concurrency import run_in_threadpool

from app.services.cache import LockRegistry, TTLCache


def _key(owner, inputs):
    # Include the authenticated owner even when two portfolios have identical
    # contents. Dates and Decimal values keep their exact string representation.
    payload = json.dumps([owner, inputs], sort_keys=True, default=str, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


class PortfolioSummaryCache:
    """One instance per repository/database; never shared between deployments.

    All transactions, quotes, FX fixings, dates and requested ranges enter the
    key. No mutation hooks are needed and an old calculation cannot overwrite
    one for newer data. Errors are never cached.
    """

    def __init__(self):
        self._results = TTLCache(max_entries=16)
        self._locks = LockRegistry(max_locks=32)

    async def run(self, owner, inputs, compute):
        key = await run_in_threadpool(_key, owner, inputs)
        async with self._locks.get(key):
            cached = self._results.get(key)
            if cached is not None:
                return cached
            result = await compute()
            self._results.set(key, result, ttl_seconds=300)
            return result
