"""Synchronous view decorator for idempotent HTTP operations."""

import base64
import hashlib
import inspect
import json
import logging
import re
import secrets
from collections.abc import Callable
from functools import lru_cache, wraps

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, RequestDataTooBig
from django.db import transaction
from django.http import HttpResponse, JsonResponse, RawPostDataException

from .backends.base import StorageError, Store
from .backends.redis import RedisStore

logger = logging.getLogger(__name__)

_KEY = re.compile(r"[!-~]{1,255}\Z")
_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Responses with connection-specific headers cannot be safely replayed.
_NON_REPLAYABLE_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "set-cookie",
    }
)


def _json(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def authenticated_scope(request) -> str | None:
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or user.pk is None:
        return None
    return f"{user._meta.label_lower}:{user.pk}"


@lru_cache(maxsize=16)
def _redis_store(url: str) -> RedisStore:
    return RedisStore.from_url(url)


def _default_store() -> Store:
    url = getattr(settings, "IDEMPOTENCY_REDIS_URL", None)
    if not url:
        raise ImproperlyConfigured("Set IDEMPOTENCY_REDIS_URL or pass a store.")
    return _redis_store(url)


def _error(status: int, code: str) -> JsonResponse:
    response = JsonResponse({"error": code}, status=status)
    response["Cache-Control"] = "no-store"
    return response


def idempotent(
    view=None,
    *,
    store: Store | None = None,
    scope: Callable | None = None,
    ttl: int = 86400,
    max_request_bytes: int = 1024 * 1024,
    max_response_bytes: int = 1024 * 1024,
    methods: frozenset[str] = _METHODS,
    fingerprint_headers: tuple[str, ...] = (
        "Content-Type",
        "Content-Encoding",
        "Accept",
        "Accept-Encoding",
    ),
    using: str = "default",
):
    """Protect a sync view or DRF handler using the Idempotency-Key header."""
    for name, value in (
        ("ttl", ttl),
        ("max_request_bytes", max_request_bytes),
        ("max_response_bytes", max_response_bytes),
    ):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    methods = frozenset(methods)
    if not methods or any(
        not isinstance(m, str) or not m.isalpha() or m != m.upper() for m in methods
    ):
        raise ValueError("methods must contain uppercase HTTP method names")
    header_names = tuple(name.lower() for name in fingerprint_headers)
    if not header_names or any(
        not re.fullmatch(r"[a-z0-9!#$%&'*+.^_`|~-]+", name) for name in header_names
    ):
        raise ValueError("fingerprint_headers must contain valid HTTP header names")
    if len(set(header_names)) != len(header_names):
        raise ValueError("fingerprint_headers must not contain duplicates")
    scope_func = scope or authenticated_scope

    def decorate(func):
        if inspect.iscoroutinefunction(func):
            raise TypeError("idempotent supports synchronous views only")

        @wraps(func)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                return func(request, *args, **kwargs)
            key = request.headers.get("Idempotency-Key", "")
            if not _KEY.fullmatch(key):
                return _error(400, "invalid_idempotency_key")
            identity = scope_func(request)
            if not identity:
                return _error(401, "authentication_required")
            length = request.META.get("CONTENT_LENGTH")
            if length:
                try:
                    size = int(length)
                except (ValueError, TypeError):
                    return _error(400, "invalid_content_length")
                if size < 0:
                    return _error(400, "invalid_content_length")
                if size > max_request_bytes:
                    return _error(413, "request_too_large")
            try:
                body = request.body
            except RequestDataTooBig:
                return _error(413, "request_too_large")
            except RawPostDataException:
                return _error(400, "request_body_unavailable")
            if len(body) > max_request_bytes:
                return _error(413, "request_too_large")
            fingerprint = _hash(
                _json(
                    [
                        request.method,
                        request.get_full_path(),
                        [(name, request.headers.get(name, "")) for name in header_names],
                        _hash(body),
                    ]
                )
            )
            storage_key = "django-idempotency:v1:" + _hash(_json([identity, key]))
            pending = _json(
                {"state": "pending", "fingerprint": fingerprint, "owner": secrets.token_hex(16)}
            )
            backend = store if store is not None else _default_store()
            try:
                existing = backend.claim(storage_key, pending, ttl)
            except StorageError:
                return _error(503, "idempotency_store_unavailable")
            if existing is not None:
                try:
                    record = json.loads(existing)
                    if record["fingerprint"] != fingerprint:
                        return _error(409, "idempotency_key_reused")
                    if record["state"] == "pending":
                        return _error(409, "idempotency_in_progress")
                    if record["state"] != "complete":
                        raise ValueError("invalid state")
                    response = HttpResponse(
                        base64.b64decode(record["body"], validate=True), status=record["status"]
                    )
                    for name, value in record["headers"]:
                        response[name] = value
                    response["Idempotency-Replayed"] = "true"
                    return response
                except (ValueError, KeyError, TypeError):
                    return _error(503, "invalid_idempotency_record")

            # An exception leaves the pending record in place. The operation may
            # already have committed side effects, so automatic retry is unsafe.
            response = func(request, *args, **kwargs)

            def save_response(response):
                if response.streaming or response.status_code >= 500 or response.cookies:
                    return response
                if len(response.content) > max_response_bytes:
                    return response
                vary = {
                    part.strip().lower()
                    for part in response.get("Vary", "").split(",")
                    if part.strip()
                }
                if not vary <= set(header_names):
                    return response
                headers = list(response.items())
                if any(name.lower() in _NON_REPLAYABLE_HEADERS for name, _ in headers):
                    return response
                result = _json(
                    {
                        "state": "complete",
                        "fingerprint": fingerprint,
                        "status": response.status_code,
                        "headers": headers,
                        "body": base64.b64encode(response.content).decode(),
                    }
                )
                # ATOMIC_REQUESTS or an outer atomic block may still roll back.
                # Publish only after the selected database transaction commits.
                if transaction.get_connection(using).in_atomic_block:

                    def publish_after_commit():
                        try:
                            if not backend.complete(storage_key, pending, result, ttl):
                                logger.error("Idempotency ownership lost after database commit")
                        except StorageError:
                            logger.exception("Idempotency store unavailable after database commit")

                    transaction.on_commit(publish_after_commit, using=using)
                    return response
                try:
                    if not backend.complete(storage_key, pending, result, ttl):
                        return _error(503, "idempotency_ownership_lost")
                except StorageError:
                    return _error(503, "idempotency_store_unavailable")
                return response

            # DRF sets its renderer after the handler returns. Save only after
            # Django renders the response, preserving that lifecycle.
            if hasattr(response, "add_post_render_callback") and not response.is_rendered:
                response.add_post_render_callback(save_response)
                return response
            return save_response(response)

        return wrapped

    return decorate(view) if view is not None else decorate
