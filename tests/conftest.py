import fakeredis
import pytest

from app import create_app


@pytest.fixture
def fake_redis():
    """In-memory Redis stand-in. Speaks the same protocol, no server needed."""
    return fakeredis.FakeStrictRedis(decode_responses=True)


@pytest.fixture
def app(fake_redis):
    application = create_app({"TESTING": True, "REDIS_CLIENT": fake_redis})
    return application


@pytest.fixture
def client(app):
    return app.test_client()
