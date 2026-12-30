import os
from uuid import uuid4

import pytest
from redis import Redis
from redis.exceptions import ConnectionError

from django_idempotency.backends.base import StorageError
from django_idempotency.backends.memory import MemoryStore
from django_idempotency.backends.redis import RedisStore


def check_store_contract(store, key):
    assert store.claim(key, b"owner-1", 60) is None
    assert store.claim(key, b"owner-2", 60) == b"owner-1"
    assert not store.complete(key, b"owner-2", b"wrong", 60)
    assert store.complete(key, b"owner-1", b"result", 60)
    assert store.claim(key, b"owner-3", 60) == b"result"
    assert not store.complete(key, b"owner-1", b"again", 60)


def test_memory_contract():
    check_store_contract(MemoryStore(), "key")


def test_memory_expiration(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("django_idempotency.backends.memory.monotonic", lambda: now[0])
    store = MemoryStore()
    assert store.claim("key", b"old", 2) is None
    now[0] = 3
    assert not store.complete("key", b"old", b"result", 2)
    assert store.claim("key", b"new", 2) is None


def test_redis_errors_are_wrapped():
    class BrokenClient:
        def eval(self, *args):
            raise ConnectionError("offline")

    store = RedisStore(BrokenClient())
    with pytest.raises(StorageError):
        store.claim("key", b"pending", 1)
    with pytest.raises(StorageError):
        store.complete("key", b"pending", b"done", 1)


@pytest.mark.skipif(not os.environ.get("TEST_REDIS_URL"), reason="Set TEST_REDIS_URL for Redis")
def test_redis_contract():
    client = Redis.from_url(os.environ["TEST_REDIS_URL"], socket_timeout=5)
    key = f"django-idempotency:test:{uuid4().hex}"
    try:
        check_store_contract(RedisStore(client), key)
        assert 0 < client.ttl(key) <= 60
    finally:
        client.delete(key)
        client.close()
