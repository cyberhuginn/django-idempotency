from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from django.http import HttpResponse, StreamingHttpResponse
from django.test import RequestFactory

from django_idempotency import idempotent
from django_idempotency.backends.base import StorageError
from django_idempotency.backends.memory import MemoryStore


@pytest.fixture
def store():
    return MemoryStore()


@pytest.fixture
def request_factory():
    return RequestFactory()


def make_request(factory, body=b'{"amount":1}', key="abc", user_id=1, path="/pay"):
    headers = {"HTTP_ACCEPT": "application/json"}
    if key is not None:
        headers["HTTP_IDEMPOTENCY_KEY"] = key
    request = factory.post(path, data=body, content_type="application/json", **headers)
    request.user = SimpleNamespace(is_authenticated=True, pk=user_id,
                                   _meta=SimpleNamespace(label_lower="auth.user"))
    return request


def test_replay_and_conflict(store, request_factory):
    calls = []

    @idempotent(store=store)
    def view(request):
        calls.append(1)
        return HttpResponse(b"created", status=201, headers={"Location": "/receipt/1", "X-Receipt": "1"})

    first = view(make_request(request_factory))
    replay = view(make_request(request_factory))
    assert first.status_code == replay.status_code == 201
    assert replay.content == b"created"
    assert replay["Location"] == "/receipt/1"
    assert replay["X-Receipt"] == "1"
    assert replay["Idempotency-Replayed"] == "true"
    assert view(make_request(request_factory, body=b"other")).status_code == 409
    assert view(make_request(request_factory, path="/other")).status_code == 409
    assert view(make_request(request_factory, user_id=2)).status_code == 201
    assert len(calls) == 2


@pytest.mark.parametrize("key", [None, "", "a b", "a" * 256, "é", "a\nb"])
def test_invalid_key(store, request_factory, key):
    view = idempotent(lambda request: pytest.fail("view called"), store=store)
    assert view(make_request(request_factory, key=key)).status_code == 400


def test_anonymous_and_safe_methods(store, request_factory):
    view = idempotent(lambda request: HttpResponse("ok"), store=store)
    request = make_request(request_factory)
    request.user = SimpleNamespace(is_authenticated=False)
    assert view(request).status_code == 401
    assert view(request_factory.get("/")).status_code == 200


def test_limits(store, request_factory):
    view = idempotent(lambda request: HttpResponse("ok"), store=store, max_request_bytes=2)
    assert view(make_request(request_factory)).status_code == 413
    with pytest.raises(ValueError):
        idempotent(ttl=0)
    with pytest.raises(ValueError):
        idempotent(methods={"post"})


def test_concurrent_request_does_not_execute_twice(store, request_factory):
    entered, finish = Event(), Event()

    @idempotent(store=store)
    def view(request):
        entered.set()
        assert finish.wait(5)
        return HttpResponse("done")

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(view, make_request(request_factory))
        try:
            assert entered.wait(5)
            assert view(make_request(request_factory)).status_code == 409
        finally:
            finish.set()
        assert future.result().status_code == 200
    assert view(make_request(request_factory))["Idempotency-Replayed"] == "true"


def test_exception_keeps_pending(store, request_factory):
    @idempotent(store=store)
    def view(request):
        raise RuntimeError("side effect may have happened")

    with pytest.raises(RuntimeError):
        view(make_request(request_factory))
    assert view(make_request(request_factory)).status_code == 409


@pytest.mark.parametrize("kind", ["stream", "large", "server_error", "cookie", "vary"])
def test_unreplayable_responses_keep_pending(store, request_factory, kind):
    @idempotent(store=store, max_response_bytes=2)
    def view(request):
        if kind == "stream":
            return StreamingHttpResponse(iter([b"ok"]))
        response = HttpResponse("big" if kind == "large" else "ok",
                                status=500 if kind == "server_error" else 200)
        if kind == "cookie":
            response.set_cookie("session", "secret")
        if kind == "vary":
            response["Vary"] = "Cookie"
        return response

    view(make_request(request_factory))
    assert view(make_request(request_factory)).status_code == 409


def test_store_errors_fail_closed(request_factory):
    class Broken:
        def claim(self, *args):
            raise StorageError()

    view = idempotent(lambda request: pytest.fail("view called"), store=Broken())
    assert view(make_request(request_factory)).status_code == 503


def test_completion_failure(store, request_factory):
    class BrokenCompletion:
        claim = store.claim

        def complete(self, *args):
            raise StorageError()

    view = idempotent(lambda request: HttpResponse("ok"), store=BrokenCompletion())
    assert view(make_request(request_factory)).status_code == 503
    assert view(make_request(request_factory)).status_code == 409


def test_lost_ownership(store, request_factory):
    class Lost:
        claim = store.claim

        def complete(self, *args):
            return False

    view = idempotent(lambda request: HttpResponse("ok"), store=Lost())
    assert view(make_request(request_factory)).status_code == 503


def test_async_rejected():
    async def view(request):
        pass

    with pytest.raises(TypeError):
        idempotent(view)


def test_custom_fingerprint_header(store, request_factory):
    view = idempotent(lambda request: HttpResponse("ok", headers={"Vary": "X-Mode"}),
                      store=store, fingerprint_headers=("X-Mode",))
    first = make_request(request_factory)
    first.META["HTTP_X_MODE"] = "a"
    assert view(first).status_code == 200
    second = make_request(request_factory)
    second.META["HTTP_X_MODE"] = "b"
    assert view(second).status_code == 409
    third = make_request(request_factory)
    third.META["HTTP_X_MODE"] = "a"
    assert view(third)["Idempotency-Replayed"] == "true"
