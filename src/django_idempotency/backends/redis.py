"""Redis storage using atomic scripts for claim and ownership checks."""

from redis import Redis
from redis.exceptions import RedisError

from .base import StorageError

_CLAIM = """
local current = redis.call('GET', KEYS[1])
if current then return current end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
return false
"""
_COMPLETE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""


class RedisStore:
    """Use a binary Redis client (decode_responses=False)."""

    def __init__(self, client: Redis):
        self.client = client

    @classmethod
    def from_url(cls, url: str) -> "RedisStore":
        return cls(Redis.from_url(url, decode_responses=False, socket_timeout=5,
                                  socket_connect_timeout=5))

    def claim(self, key: str, pending: bytes, ttl: int) -> bytes | None:
        try:
            return self.client.eval(_CLAIM, 1, key, pending, ttl)
        except RedisError as exc:
            raise StorageError("Redis claim failed") from exc

    def complete(self, key: str, pending: bytes, result: bytes, ttl: int) -> bool:
        try:
            return bool(self.client.eval(_COMPLETE, 1, key, pending, result, ttl))
        except RedisError as exc:
            raise StorageError("Redis completion failed") from exc
