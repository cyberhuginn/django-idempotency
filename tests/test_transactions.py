import pytest
from django.db import transaction
from django.http import HttpResponse
from django.test import RequestFactory

from django_idempotency import idempotent
from django_idempotency.backends.memory import MemoryStore


@pytest.mark.django_db(transaction=True)
def test_publish_waits_for_commit():
    store = MemoryStore()
    view = idempotent(lambda request: HttpResponse("ok"), store=store, scope=lambda request: "user")
    factory = RequestFactory()

    def request():
        return factory.post("/pay", data=b"{}", content_type="application/json",
                            HTTP_IDEMPOTENCY_KEY="key")

    with transaction.atomic():
        assert view(request()).status_code == 200
        assert view(request()).status_code == 409
    assert view(request())["Idempotency-Replayed"] == "true"


@pytest.mark.django_db(transaction=True)
def test_rollback_leaves_pending():
    store = MemoryStore()
    view = idempotent(lambda request: HttpResponse("ok"), store=store, scope=lambda request: "user")
    factory = RequestFactory()

    def request():
        return factory.post("/pay", HTTP_IDEMPOTENCY_KEY="key")

    with pytest.raises(RuntimeError), transaction.atomic():
        assert view(request()).status_code == 200
        raise RuntimeError("rollback")
    assert view(request()).status_code == 409
