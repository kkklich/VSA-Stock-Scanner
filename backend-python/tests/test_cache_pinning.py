"""Pre-warmed market data must survive variant churn without exceeding memory limits."""

from app.services.cache import TTLCache


def test_pinned_baseline_survives_repeated_unpinned_variants():
    cache = TTLCache(max_entries=2)
    cache.set("baseline", ["current"], 300, pinned=True)
    for number in range(20):
        cache.set(f"variant-{number}", number, 300)
        assert cache.get("baseline") == ["current"]
        assert len(cache) == 2
    assert cache.get("variant-19") == 19
    assert cache.get("variant-0") is None


def test_all_pinned_entries_still_respect_capacity_and_access_order():
    cache = TTLCache(max_entries=2)
    cache.set("first", 1, 300, pinned=True)
    cache.set("second", 2, 300, pinned=True)
    assert cache.get("first") == 1
    cache.set("third", 3, 300, pinned=True)
    assert cache.get("second") is None
    assert cache.get("first") == 1
    assert cache.get("third") == 3
    assert len(cache) == 2


def test_expired_pinned_entry_is_evicted_before_a_live_variant():
    cache = TTLCache(max_entries=2)
    cache.set("expired-baseline", 1, 0, pinned=True)
    cache.set("live-variant", 2, 300)
    cache.set("fresh-baseline", 3, 300, pinned=True)
    assert cache.get("expired-baseline") is None
    assert cache.get("live-variant") == 2
    assert cache.get("fresh-baseline") == 3


def test_selective_invalidation_removes_pinning_when_a_key_is_reused():
    cache = TTLCache(max_entries=2)
    cache.set("ranking:gpw", "old", 300, pinned=True)
    cache.set("ranking:us", "keep", 300, pinned=True)
    assert cache.invalidate(lambda key: key == "ranking:gpw") == 1
    cache.set("ranking:gpw", "regular", 300)
    cache.set("other", "new", 300)
    assert cache.get("ranking:gpw") is None
    assert cache.get("ranking:us") == "keep"
    assert cache.get("other") == "new"


def test_rejected_stale_write_does_not_pin_a_future_entry():
    cache = TTLCache(max_entries=2)
    generation = cache.generation
    cache.clear()
    assert not cache.set_if_generation("old-work", 1, 300, generation, pinned=True)
    cache.set("old-work", 2, 300)
    cache.set("second", 3, 300)
    cache.set("third", 4, 300)
    assert cache.get("old-work") is None
    assert cache.get("second") == 3


def test_generation_guarded_pinned_writes_survive_variant_churn():
    cache = TTLCache(max_entries=2)
    assert cache.set_if_generation("baseline", 10, 300, cache.generation, pinned=True)
    for index in range(10):
        cache.set(str(index), index, 300)
    assert cache.get("baseline") == 10
    assert len(cache) == 2
