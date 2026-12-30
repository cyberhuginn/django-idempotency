"""Example DRF handler. Configure IDEMPOTENCY_REDIS_URL in Django settings."""

from django.utils.decorators import method_decorator
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from django_idempotency import idempotent


class PaymentView(APIView):
    permission_classes = [IsAuthenticated]

    @method_decorator(idempotent(ttl=86400))
    def post(self, request):
        # Replace this example with a durable business operation.
        return Response({"status": "accepted"}, status=201)
