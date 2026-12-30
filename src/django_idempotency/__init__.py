"""Idempotency for Django and Django REST Framework views."""

from .decorators import idempotent

__all__ = ["idempotent"]
