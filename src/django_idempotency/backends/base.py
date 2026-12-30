"""Storage contract for atomic idempotency records."""

from typing import Protocol


class StorageError(Exception):
    """The store could not reliably complete an operation."""


class Store(Protocol):
    def claim(self, key: str, pending: bytes, ttl: int) -> bytes | None:
        """Insert pending if absent, returning None on success or the existing value."""
        ...

    def complete(self, key: str, pending: bytes, result: bytes, ttl: int) -> bool:
        """Replace only the exact pending value. Return whether it was replaced."""
        ...
