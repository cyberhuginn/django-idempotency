# Django Idempotency

Synchronous idempotency protection for Django views and Django REST Framework
handlers. Redis coordinates requests across workers. The library stores the
response and replays it for matching retries within the retention window.

## Installation

```bash
pip install django-idempotency
# For DRF
pip install 'django-idempotency[drf]'
```

Configure a dedicated, authenticated Redis connection in Django settings.

```python
import os

IDEMPOTENCY_REDIS_URL = os.environ["IDEMPOTENCY_REDIS_URL"]
```

No Django app registration or migrations are required.

## Django

```python
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django_idempotency import idempotent


@require_POST
@login_required
@idempotent(ttl=86400)
def create_payment(request):
    # Perform the operation here.
    return JsonResponse({"status": "accepted"}, status=201)
```

Clients send a unique `Idempotency-Key` for each logical operation and reuse
that key with the same request when retrying. Keys must contain 1–255 printable
ASCII characters without spaces. The default scope is the authenticated
Django user's model label and primary key. Anonymous requests receive 401.

Keep authentication, authorization and any checks required on every request
outside the decorator. Keep Django CSRF protection enabled for session-based
requests. The decorator does not replace business-level uniqueness constraints.

## Django REST Framework

Decorate the handler so DRF authentication and view permissions run before
replay. Do not wrap `APIView.dispatch` with the decorator.

```python
from django.utils.decorators import method_decorator
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from django_idempotency import idempotent


class PaymentView(APIView):
    permission_classes = [IsAuthenticated]

    @method_decorator(idempotent(ttl=86400))
    def post(self, request):
        # Perform the operation here.
        return Response({"status": "accepted"}, status=201)
```

Object-level checks performed inside the handler are skipped on replay.
Arrange for any required per-request authorization checks to run before the
decorated handler. DRF renders responses before they are stored.

## Behavior

| Condition | Result |
| --- | --- |
| Missing or invalid key | 400 |
| No authenticated identity | 401 |
| Request exceeds configured limit | 413 |
| Same key and matching request, completed | Stored response with `Idempotency-Replayed: true` |
| Same key with different request | 409 |
| Matching request still pending | 409 |
| Store unavailable or ownership lost | 503 |

The default protected methods are POST, PUT, PATCH and DELETE. Other methods
pass through. A fingerprint includes the method, full path and query, body,
and selected request headers. Keys are scoped across endpoints, so reusing a
key on another endpoint produces a conflict.

The default request and response limits are 1 MiB. Responses with status 500
or higher, streaming bodies, cookies, connection-specific headers, unsupported
`Vary` headers, or bodies over the limit are returned without being stored.
Their pending record remains until expiry. Exceptions also leave the pending
record in place because the operation may already have taken effect.

### Configuration

```python
@idempotent(
    ttl=3600,
    max_request_bytes=1024 * 1024,
    max_response_bytes=1024 * 1024,
    methods=frozenset({"POST"}),
    fingerprint_headers=("Content-Type", "Content-Encoding", "Accept", "Accept-Encoding", "X-Mode"),
)
def create_resource(request): ...
```

The default fingerprint headers are Content-Type, Content-Encoding, Accept
and Accept-Encoding. Include any additional headers that affect the operation
or representation. A response with `Vary` must only reference fingerprinted
headers for replay to be possible.

For tenant-specific identities, provide a `scope` callable returning a stable
nonempty string for an authorized principal, or `None` to reject the request.
Include the tenant identifier where appropriate. A custom scope is responsible
for authentication and isolation. Never derive it solely from untrusted input.

```python
def tenant_scope(request):
    if not request.user.is_authenticated:
        return None
    return f"{request.tenant.pk}:{request.user.pk}"
```

A custom store can be supplied with `store=`. It must implement the
`Store` protocol in `django_idempotency.backends.base`, with atomic claim and
compare-and-set completion. Storage failures must raise `StorageError`.
`MemoryStore` is intended for tests and single-process development only.

## Transactions and operations

When the selected Django database connection is inside an atomic block,
publication waits for its commit using `transaction.on_commit`. A rollback
leaves the record pending. Set `using="other"` for a non-default database.
If publication fails after commit, the failure is logged and the record
remains pending. The response may already have been returned to the caller.

Redis and the application database do not share a transaction. Redis data
loss, eviction, failover, expiration or an operation running beyond the TTL
can permit another execution. Use database uniqueness constraints and durable
business operation identifiers for critical side effects. Set the TTL longer
than the maximum execution time and the client retry window. Retention starts
at claim and is refreshed on completion.

Use a dedicated Redis instance or database with appropriate access controls,
TLS where needed, persistence and a no-eviction policy. Responses may contain
sensitive data. Restrict access and choose retention accordingly. Monitor
Redis availability, pending conflicts, 503 responses and application logs.
A pending record requires investigation before any manual deletion. Verify
the business operation's outcome before retrying with a new key.

This decorator supports synchronous views. Streaming responses and async
views are not replayed. For DRF form requests, middleware or authentication
that consumes the raw body can make fingerprinting unavailable, resulting in
400. Configure request-size limits at the reverse proxy and Django as well.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[drf,test,dev]'
ruff check .
ruff format --check .
coverage run -m pytest
coverage report
python -m build
```

Set `TEST_REDIS_URL` to run the Redis integration test against a disposable
Redis instance. The Docker Compose setup starts Redis and runs the test suite.

```bash
docker compose up --build --abort-on-container-exit --exit-code-from app
docker compose down
```

## License

MIT. See [LICENSE](LICENSE).
