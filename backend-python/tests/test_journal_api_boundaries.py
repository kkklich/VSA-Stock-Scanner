"""Invalid private-journal requests must not mutate evidence or advance its version."""

import pytest

from tests.test_journal import client as client
from tests.test_journal import payload


def saved_entry(client):
    created = client.post("/api/journal", json=payload())
    assert created.status_code == 201
    path = f'/api/journal/{created.json()["id"]}'
    # Compare persisted reads: SQLite's test adapter returns naive timestamps,
    # while the initial insert response still contains timezone-aware values.
    return path, client.get(path).json()


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
def test_invalid_entry_identifier_is_rejected(client, method):
    kwargs = {"json": {"version": 1, "status": "closed"}} if method == "PATCH" else {}
    response = client.request(method, "/api/journal/not-a-uuid?version=1", **kwargs)
    assert response.status_code == 422
    assert client.get("/api/journal").json() == {"items": [], "total": 0}


@pytest.mark.parametrize("review", [
    {"status": "closed"},
    {"version": 0, "status": "closed"},
    {"version": -1, "status": "closed"},
    {"version": 1, "status": "unknown"},
    {"version": 1, "status": "closed", "userId": 2},
    {"version": 1, "status": "closed", "review": "x" * 5001},
])
def test_invalid_review_preserves_original_entry(client, review):
    path, original = saved_entry(client)
    assert client.patch(path, json=review).status_code == 422
    assert client.get(path).json() == original


@pytest.mark.parametrize("query", ["", "?version=0", "?version=-1", "?version=invalid"])
def test_delete_requires_a_positive_version_and_leaves_evidence_intact(client, query):
    path, original = saved_entry(client)
    assert client.delete(path + query).status_code == 422
    assert client.get(path).json() == original


@pytest.mark.parametrize("query", [
    "limit=0", "limit=-1", "limit=51", "offset=-1", "ticker=invalid/ticker",
])
def test_invalid_list_queries_do_not_return_private_entries(client, query):
    client.post("/api/journal", json=payload())
    assert client.get("/api/journal?" + query).status_code == 422


@pytest.mark.parametrize("status", ["observing", "confirmed", "invalidated", "closed"])
def test_reviews_only_update_outcome_and_keep_the_frozen_snapshot(client, status):
    path, original = saved_entry(client)
    changed = client.patch(path, json={
        "version": 1, "status": status, "review": "  Reviewed evidence  ",
    })
    assert changed.status_code == 200
    assert changed.headers["cache-control"] == "private, no-store"
    current = client.get(path).json()
    assert current["status"] == status
    assert current["version"] == 2
    assert current["review"] == "Reviewed evidence"
    for field in ("ticker", "note", "confirmation", "invalidation", "snapshot", "createdAt"):
        assert current[field] == original[field]


def test_offset_beyond_last_entry_keeps_the_filtered_total(client):
    client.post("/api/journal", json=payload())
    response = client.get("/api/journal?offset=100&limit=50&ticker=pkn")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {"items": [], "total": 1}
