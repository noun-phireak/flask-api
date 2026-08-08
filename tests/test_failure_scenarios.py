"""Tests that DO fail (or flake), on purpose.

These are deselected by default via `-m "not fragile"` in pytest.ini. Run them
with:

    pytest -m fragile -v

Each one is a real bug pattern you will hit once this API runs with multiple
replicas on Swarm. Read the docstring, watch it fail, then read the fix note.
"""

import threading
import time

from unittest import mock

import pytest
import redis

from app import create_app

pytestmark = pytest.mark.fragile


# --------------------------------------------------------------------------
# 1. HARD FAIL — wrong assumption about a real Redis dependency
# --------------------------------------------------------------------------


def test_readyz_against_a_real_redis_that_is_not_running():
    """FAILS unless a real Redis is listening on localhost:6379.

    This is the classic "works on my laptop, red in CI" test: it silently
    depends on a service nobody declared. On Swarm the same mistake shows up as
    a task that passes its healthcheck locally and flaps in the cluster.

    FIX: inject a fake (tests/conftest.py) or declare Redis as a CI service.
    """
    app = create_app({"REDIS_URL": "redis://localhost:6379/0", "REDIS_TIMEOUT": 0.5})
    resp = app.test_client().get("/readyz")
    assert resp.status_code == 200, resp.get_json()


# --------------------------------------------------------------------------
# 2. FLAKY — timing-dependent TTL assertion
# --------------------------------------------------------------------------


def test_key_expires_after_ttl_by_sleeping(client):
    """FLAKY: sleeps 1s and expects expiry of a 1s TTL.

    Redis expiry is not millisecond-exact, and a loaded CI box makes the race
    worse. Passes on your laptop, fails ~1 run in 10 in CI.

    FIX: assert the TTL was set (see test_ttl_is_applied_to_the_key), or drive
    a fake clock, instead of sleeping.
    """
    client.post("/items/short", json={"value": "v", "ttl": 1})
    time.sleep(1.0)
    assert client.get("/items/short").status_code == 404


# --------------------------------------------------------------------------
# 3. FAILS UNDER CONCURRENCY — lost-update race
# --------------------------------------------------------------------------


def test_read_modify_write_counter_loses_updates(client, fake_redis):
    """FAILS: 20 threads doing GET -> +1 -> SET land well under 20.

    This is what happens if you implement the counter in Python instead of
    letting Redis do it. With `replicas: 3` on Swarm the same race happens
    across containers, where no amount of in-process locking saves you.

    FIX: use an atomic server-side op (INCR), which is what /counter/<n>/incr
    actually does. That endpoint is exercised in test_counter_increments.
    """
    fake_redis.set("manual", 0)

    def bump():
        current = int(fake_redis.get("manual"))
        time.sleep(0.001)  # widens the window; the race exists without it
        fake_redis.set("manual", current + 1)

    threads = [threading.Thread(target=bump) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert int(fake_redis.get("manual")) == 20


# --------------------------------------------------------------------------
# 4. FAILS — state leaking between tests
# --------------------------------------------------------------------------


def test_counter_starts_at_zero_a(client):
    """Passes alone. Together with the next test, one of them fails.

    Both assume an empty database. Swap the fixture for a shared real Redis
    (or drop the per-test fixture) and test ordering decides the result.

    FIX: keep the per-test fake/FLUSHDB, and never assert on global state you
    did not set up in the same test.
    """
    client.post("/counter/shared/incr")
    assert client.get("/counter/shared").get_json()["value"] == 1


def test_counter_starts_at_zero_b(client, app, fake_redis):
    # Simulate the shared-Redis situation the docstring above describes.
    app.config["REDIS_CLIENT"] = fake_redis
    fake_redis.set("shared", 7)  # leftover from another test / another replica
    client.post("/counter/shared/incr")
    assert client.get("/counter/shared").get_json()["value"] == 1


# --------------------------------------------------------------------------
# 5. FAILS — asserting a 500 where the API deliberately returns 503
# --------------------------------------------------------------------------


def test_wrong_expectation_about_redis_outage(client, app):
    """FAILS: the handler maps RedisError -> 503, not 500.

    Worth keeping visible: a 500 tells Swarm's load balancer nothing, while a
    503 from /readyz takes the task out of rotation. If someone "fixes" this
    test by changing the app, rolling updates start serving errors.

    FIX: expect 503.
    """
    app.config["REDIS_CLIENT"] = mock.Mock(
        get=mock.Mock(side_effect=redis.exceptions.ConnectionError("boom"))
    )
    assert client.get("/items/k").status_code == 500


# --------------------------------------------------------------------------
# 6. FAILS — hostname assumption that only holds outside the cluster
# --------------------------------------------------------------------------


def test_healthz_reports_a_stable_hostname(client):
    """FAILS in a container: hostname is the task's container ID, not 'localhost'.

    Anything you assert about container identity breaks the moment Swarm
    reschedules the task onto another node.

    FIX: assert the field exists, not its value.
    """
    assert client.get("/healthz").get_json()["host"] == "localhost"
