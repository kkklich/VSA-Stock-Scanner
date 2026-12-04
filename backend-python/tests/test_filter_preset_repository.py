"""Real SQL transactions at saved-filter quotas and conflict boundaries."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.filter_preset_repository import MAX_PRESETS, FilterPresetError, FilterPresetRepository
from app.db.models import FilterPresetRow, UserRow
from app.models.filter_presets import FilterPreset
from tests.test_watchlists import SQLSession


@pytest.fixture
def repository():
    engine = create_engine("sqlite://")
    UserRow.__table__.create(engine)
    FilterPresetRow.__table__.create(engine)
    with Session(engine) as session:
        for owner in (1, 2):
            session.add(UserRow(
                id=owner, email=f"preset-{owner}@example.com", password_hash="fake",
                display_name="Test", created_at=datetime(2026, 12, 1, tzinfo=UTC),
            ))
        session.commit()
    yield FilterPresetRepository(lambda: SQLSession(engine))
    engine.dispose()


def preset(identifier, **overrides):
    return FilterPreset.model_validate({
        "id": str(identifier), "name": "Saved filter", "filters": {},
        "createdAt": "2026-12-01T12:00:00Z", **overrides,
    }).model_dump()


async def test_batch_exceeding_limit_rolls_back_every_new_preset(repository):
    original = await repository.add(1, [preset(i) for i in range(MAX_PRESETS - 1)])
    with pytest.raises(FilterPresetError, match="preset_limit"):
        await repository.add(1, [preset("first-overflow"), preset("second-overflow")])
    assert await repository.list(1) == original


async def test_retry_at_capacity_is_idempotent_and_does_not_spend_quota(repository):
    entries = [preset(i) for i in range(MAX_PRESETS)]
    original = await repository.add(1, entries)
    assert await repository.add(1, entries) == original
    with pytest.raises(FilterPresetError, match="preset_limit"):
        await repository.add(1, [preset("overflow")])
    assert await repository.list(1) == original


async def test_quota_is_per_owner_and_deletion_releases_capacity(repository):
    await repository.add(1, [preset(i) for i in range(MAX_PRESETS)])
    assert len(await repository.add(2, [preset("other-owner")])) == 1
    await repository.delete(1, "0")
    saved = await repository.add(1, [preset("replacement")])
    assert len(saved) == MAX_PRESETS
    assert "replacement" in {row["id"] for row in saved}
    assert [row["id"] for row in await repository.list(2)] == ["other-owner"]


async def test_conflicting_ids_inside_one_batch_leave_no_partial_data(repository):
    with pytest.raises(FilterPresetError, match="id_conflict"):
        await repository.add(1, [preset("same"), preset("same", name="Different filter")])
    assert await repository.list(1) == []


async def test_same_id_twice_in_one_batch_is_inserted_once(repository):
    saved = await repository.add(1, [preset("same"), preset("same")])
    assert [row["id"] for row in saved] == ["same"]


async def test_non_utc_creation_time_round_trips_as_the_same_instant(repository):
    created = datetime(2026, 12, 1, 13, tzinfo=timezone(timedelta(hours=1)))
    saved = await repository.add(1, [preset("offset", createdAt=created)])
    assert saved[0]["createdAt"] == datetime(2026, 12, 1, 12, tzinfo=UTC)
    assert await repository.add(1, [preset("offset", createdAt=created)]) == saved


async def test_missing_delete_reports_404_and_preserves_existing_rows(repository):
    original = await repository.add(1, [preset("keep")])
    with pytest.raises(FilterPresetError) as error:
        await repository.delete(1, "unknown")
    assert error.value.code == "not_found"
    assert error.value.status == 404
    assert await repository.list(1) == original
