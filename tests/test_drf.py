from types import SimpleNamespace

from django.utils.decorators import method_decorator
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from django_idempotency import idempotent
from django_idempotency.backends.memory import MemoryStore


def test_drf_render_and_replay():
    store = MemoryStore()
    calls = []

    class Payment(APIView):
        @method_decorator(idempotent(store=store))
        def post(self, request):
            calls.append(1)
            return Response({"id": 42}, status=201)

    factory = APIRequestFactory()
    user = SimpleNamespace(is_authenticated=True, pk=1,
                           _meta=SimpleNamespace(label_lower="auth.user"))

    def invoke():
        request = factory.post("/pay", {"amount": 1}, format="json",
                               HTTP_IDEMPOTENCY_KEY="abc")
        force_authenticate(request, user=user)
        response = Payment.as_view()(request)
        if hasattr(response, "render"):
            response.render()
        return response

    first, replay = invoke(), invoke()
    assert first.status_code == replay.status_code == 201
    assert first.content == replay.content == b'{"id":42}'
    assert replay["Idempotency-Replayed"] == "true"
    assert calls == [1]
