"""Deterministic rolling-window and concurrent-attempt behavior, without sleeps."""

from types import SimpleNamespace

import pytest

from app.services import auth
from app.services.auth import LoginThrottle


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_rolling_window_expires_each_attempt_at_its_own_boundary(clock):
    throttle = LoginThrottle(max_failures=2, window_seconds=10)
    assert throttle.admit("client")
    clock[0] = 105
    assert throttle.admit("client")
    assert not throttle.admit("client")
    clock[0] = 110
    assert not throttle.is_blocked("client")
    assert throttle.admit("client")
    assert throttle.is_blocked("client")


def test_retry_delay_is_positive_until_the_exact_expiry(clock):
    throttle = LoginThrottle(max_failures=1, window_seconds=10)
    assert throttle.admit("client")
    assert throttle.retry_after_seconds("client") == 10
    clock[0] = 109.9
    assert throttle.retry_after_seconds("client") == 1
    clock[0] = 110
    assert throttle.retry_after_seconds("client") == 0
    assert throttle.admit("client")


def test_forgiving_one_simultaneous_attempt_preserves_the_other_failure(clock):
    throttle = LoginThrottle(max_failures=2)
    successful = throttle.record_failure("client")
    failed = throttle.record_failure("client")
    assert successful is not failed
    assert throttle.is_blocked("client")
    throttle.forgive("client", successful)
    assert not throttle.is_blocked("client")
    assert throttle.admit("client")
    assert throttle.is_blocked("client")


def test_recovery_attempts_are_spaced_and_do_not_unlock_normal_attempts(clock):
    throttle = LoginThrottle(max_failures=1, window_seconds=90, recovery_seconds=30)
    assert throttle.admit("client")
    clock[0] = 129.9
    assert not throttle.admit("client", allow_recovery=True)
    clock[0] = 130
    assert throttle.admit("client", allow_recovery=True)
    assert not throttle.admit("client", allow_recovery=True)
    assert not throttle.admit("client")
    assert throttle.recovery_retry_after("client") == 30
    clock[0] = 160
    assert throttle.admit("client", allow_recovery=True)


def test_clearing_one_client_does_not_forgive_another(clock):
    throttle = LoginThrottle(max_failures=1)
    assert throttle.admit("first")
    assert throttle.admit("second")
    throttle.clear("first")
    assert throttle.admit("first")
    assert not throttle.admit("second")


def test_expired_success_cannot_remove_a_newer_failure(clock):
    throttle = LoginThrottle(max_failures=1, window_seconds=10)
    old_attempt = throttle.record_failure("client")
    clock[0] = 111
    assert throttle.admit("client")
    throttle.forgive("client", old_attempt)
    assert throttle.is_blocked("client")


def test_distinct_clients_cannot_grow_throttle_storage_without_bound(clock):
    throttle = LoginThrottle(max_failures=2)
    for index in range(4097):
        clock[0] = 100 + index
        throttle.record_failure(str(index))
    assert len(throttle._failures) == 4096
    assert "0" not in throttle._failures
    assert "4096" in throttle._failures
    assert len(throttle._recovery_after) <= 4096
