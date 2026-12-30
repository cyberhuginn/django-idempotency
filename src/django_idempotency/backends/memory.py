"""Process-local store for tests and single-process development only."""

from threading import Lock
from time import monotonic


class MemoryStore:
    def __init__(self):
        self._records: dict[str, tuple[bytes, float]] = {}
        self._lock = Lock()

    def _get(self, key: str) -> bytes | None:
        record = self._records.get(key)
        if record is None:
            return None
        value, expires = record
        if expires <= monotonic():
            del self._records[key]
            return None
        return value

    def claim(self, key: str, pending: bytes, ttl: int) -> bytes | None:
        with self._lock:
            current = self._get(key)
            if current is None:
                self._records[key] = (pending, monotonic() + ttl)
            return current

    def complete(self, key: str, pending: bytes, result: bytes, ttl: int) -> bool:
        with self._lock:
            if self._get(key) != pending:
                return False
            self._records[key] = (result, monotonic() + ttl)
            return True
