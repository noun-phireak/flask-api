"""Happy paths + the failure modes the API is supposed to survive.

Everything here passes. The tests that are *designed* to fail live in
tests/test_failure_scenarios.py.
"""

from unittest import mock

import pytest
import redis

from app import MAX_VALUE_BYTES


# --------------------------------------------------------------------------
# Happy path
# --------------------------------------------------------------------------


def test_healthz_does_not_need_redis(client, app):
    """Liveness must stay green even with Redis gone, or Swarm restart-loops."""
    app.config["REDIS_CLIENT"] = mock.Mock(
        ping=mock.Mock(side_effect=redis.exceptions.ConnectionError("down"))
    )
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


def test_set_then_get_item(client):
    assert client.post("/items/greeting", json={"value": "hello"}).status_code == 201
    resp = client.get("/items/greeting")
    assert resp.status_code == 200
    assert resp.get_json() == {"key": "greeting", "value": "hello"}


def test_set_overwrites_existing_value(client):
    client.post("/items/k", json={"value": "first"})
    client.post("/items/k", json={"value": "second"})
    assert client.get("/items/k").get_json()["value"] == "second"


def test_delete_item(client):
    client.post("/items/k", json={"value": "v"})
    assert client.delete("/items/k").status_code == 204
    assert client.get("/items/k").status_code == 404


def test_counter_increments(client):
    for expected in (1, 2, 3):
        resp = client.post("/counter/visits/incr")
        assert resp.get_json()["value"] == expected
    assert client.get("/counter/visits").get_json()["value"] == 3


def test_counter_defaults_to_zero(client):
    assert client.get("/counter/never-touched").get_json()["value"] == 0


def test_ttl_is_applied_to_the_key(client, fake_redis):
    """Assert the TTL was *set* — don't sleep and hope. See fragile version."""
    client.post("/items/session", json={"value": "abc", "ttl": 60})
    assert 0 < fake_redis.ttl("session") <= 60


# --------------------------------------------------------------------------
# Client-error scenarios (bad input)
# --------------------------------------------------------------------------


def test_get_missing_key_is_404(client):
    assert client.get("/items/nope").status_code == 404


def test_delete_missing_key_is_404(client):
    assert client.delete("/items/nope").status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {},                       # no 'value'
        {"value": 42},            # wrong type
        {"value": None},          # null
        {"val": "typo"},          # wrong field name
    ],
)
def test_invalid_body_is_400(client, body):
    resp = client.post("/items/k", json=body)
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "bad_request"


def test_non_json_body_is_400(client):
    resp = client.post("/items/k", data="not json", content_type="text/plain")
    assert resp.status_code == 400


@pytest.mark.parametrize("ttl", [0, -5, "60", 1.5, True])
def test_invalid_ttl_is_400(client, ttl):
    assert client.post("/items/k", json={"value": "v", "ttl": ttl}).status_code == 400


def test_oversized_value_is_413(client):
    big = "x" * (MAX_VALUE_BYTES + 1)
    resp = client.post("/items/k", json={"value": big})
    assert resp.status_code == 413
    assert resp.get_json()["limit_bytes"] == MAX_VALUE_BYTES


def test_value_at_exact_limit_is_accepted(client):
    """Boundary check: off-by-one here would reject legitimate payloads."""
    assert client.post(
        "/items/k", json={"value": "x" * MAX_VALUE_BYTES}
    ).status_code == 201


# --------------------------------------------------------------------------
# Redis failure scenarios — the API must degrade, not crash
# --------------------------------------------------------------------------


def broken_redis(exc):
    """A client where every command raises `exc`."""
    return mock.Mock(
        ping=mock.Mock(side_effect=exc),
        get=mock.Mock(side_effect=exc),
        set=mock.Mock(side_effect=exc),
        delete=mock.Mock(side_effect=exc),
        incr=mock.Mock(side_effect=exc),
    )


@pytest.mark.parametrize(
    "exc",
    [
        redis.exceptions.ConnectionError("Connection refused"),   # container gone
        redis.exceptions.TimeoutError("Timeout reading"),         # overlay net stall
        redis.exceptions.BusyLoadingError("Loading dataset"),     # cold restart
        redis.exceptions.ResponseError("READONLY replica"),       # failed over
    ],
)
def test_readyz_is_503_when_redis_is_unusable(client, app, exc):
    app.config["REDIS_CLIENT"] = broken_redis(exc)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.get_json()["error"] == "redis_unavailable"


def test_readyz_is_200_when_redis_is_up(client):
    assert client.get("/readyz").status_code == 200


@pytest.mark.parametrize(
    "method,path,kwargs",
    [
        ("get", "/items/k", {}),
        ("post", "/items/k", {"json": {"value": "v"}}),
        ("delete", "/items/k", {}),
        ("post", "/counter/c/incr", {}),
    ],
)
def test_every_data_route_returns_503_when_redis_dies(client, app, method, path, kwargs):
    app.config["REDIS_CLIENT"] = broken_redis(
        redis.exceptions.ConnectionError("Connection refused")
    )
    resp = getattr(client, method)(path, **kwargs)
    assert resp.status_code == 503
    assert "Connection refused" in resp.get_json()["detail"]


def test_redis_recovers_after_transient_failure(client, app, fake_redis):
    """Swarm restarts the redis task; the API must serve again without a redeploy."""
    app.config["REDIS_CLIENT"] = broken_redis(
        redis.exceptions.ConnectionError("Connection refused")
    )
    assert client.get("/readyz").status_code == 503

    app.config["REDIS_CLIENT"] = fake_redis
    assert client.get("/readyz").status_code == 200


def test_client_uses_a_connect_timeout(app):
    """Without a timeout a dead Redis hangs workers until the whole task wedges."""
    assert app.config["REDIS_TIMEOUT"] > 0
