"""Simple Flask + Redis API, sized for a Docker Swarm deployment."""

import os
import socket

import redis
from flask import Blueprint, Flask, current_app, g, jsonify, request

MAX_VALUE_BYTES = 4096

api = Blueprint("api", __name__)


def get_redis():
    """Return the request-scoped Redis client.

    Stored on `g` so every handler in a request shares one client, and read from
    app config so tests can swap in a fake via `REDIS_CLIENT`.
    """
    if "redis" not in g:
        client = current_app.config.get("REDIS_CLIENT")
        if client is None:
            client = redis.Redis.from_url(
                current_app.config["REDIS_URL"],
                decode_responses=True,
                socket_connect_timeout=current_app.config["REDIS_TIMEOUT"],
                socket_timeout=current_app.config["REDIS_TIMEOUT"],
                health_check_interval=30,
            )
            current_app.config["REDIS_CLIENT"] = client
        g.redis = client
    return g.redis


@api.get("/healthz")
def healthz():
    """Liveness: does NOT touch Redis. A Redis outage must not kill the task."""
    return jsonify(status="ok", host=socket.gethostname())


@api.get("/readyz")
def readyz():
    """Readiness: pings Redis. Returns 503 when the dependency is unusable."""
    get_redis().ping()
    return jsonify(status="ready", host=socket.gethostname())


@api.post("/items/<key>")
def set_item(key):
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "value" not in body:
        return jsonify(error="bad_request", detail="JSON body must contain 'value'"), 400

    value = body["value"]
    if not isinstance(value, str):
        return jsonify(error="bad_request", detail="'value' must be a string"), 400
    if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        return jsonify(error="value_too_large", limit_bytes=MAX_VALUE_BYTES), 413

    ttl = body.get("ttl")
    # bool is an int subclass; reject it explicitly so {"ttl": true} is a 400.
    if ttl is not None and (not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0):
        return jsonify(error="bad_request", detail="'ttl' must be a positive int"), 400

    get_redis().set(key, value, ex=ttl)
    return jsonify(key=key, value=value, ttl=ttl), 201


@api.get("/items/<key>")
def get_item(key):
    value = get_redis().get(key)
    if value is None:
        return jsonify(error="not_found", key=key), 404
    return jsonify(key=key, value=value)


@api.delete("/items/<key>")
def delete_item(key):
    if not get_redis().delete(key):
        return jsonify(error="not_found", key=key), 404
    return "", 204


@api.post("/counter/<name>/incr")
def incr_counter(name):
    return jsonify(name=name, value=get_redis().incr(name)), 200


@api.get("/counter/<name>")
def get_counter(name):
    raw = get_redis().get(name)
    return jsonify(name=name, value=int(raw) if raw else 0)


def handle_redis_error(err):
    """Any Redis failure becomes a 503 so Swarm/LB can route away from us."""
    current_app.logger.warning("redis error: %s", err)
    return jsonify(error="redis_unavailable", detail=str(err)), 503


def create_app(config=None):
    flask_app = Flask(__name__)
    flask_app.config.update(
        REDIS_URL=os.environ.get("REDIS_URL", "redis://redis:6379/0"),
        REDIS_TIMEOUT=float(os.environ.get("REDIS_TIMEOUT", "2")),
        REDIS_CLIENT=None,
    )
    if config:
        flask_app.config.update(config)

    flask_app.register_blueprint(api)
    flask_app.register_error_handler(redis.exceptions.RedisError, handle_redis_error)
    return flask_app


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
