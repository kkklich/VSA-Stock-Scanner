"""One atomic snapshot per followed manager, including reusable identifier mappings."""

from copy import deepcopy

from sqlalchemy import select

from app.db.models import InstitutionalManagerRow


class InstitutionalRepository:
    def __init__(self, session_factory=None):
        self._sessions = session_factory
        self._memory: dict[str, dict] = {}

    async def load(self, cik: str) -> dict:
        if self._sessions is None:
            return deepcopy(self._memory.get(cik, {}))
        async with self._sessions() as session:
            row = await session.scalar(
                select(InstitutionalManagerRow).where(InstitutionalManagerRow.cik == cik)
            )
            return deepcopy(row.payload) if row else {}

    async def save(self, cik: str, payload: dict) -> None:
        if self._sessions is None:
            self._memory[cik] = deepcopy(payload)
            return
        async with self._sessions() as session, session.begin():
            await session.merge(InstitutionalManagerRow(cik=cik, payload=deepcopy(payload)))
