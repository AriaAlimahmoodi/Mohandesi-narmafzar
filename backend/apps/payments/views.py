from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog
from .models import Payment
from .serializers import (
    MockCompleteSerializer,
    PaymentCreateSerializer,
    PaymentCreateResponseSerializer,
    PaymentSerializer,
)
from .services import create_mock_token, complete_mock_payment


def ensure_mock_payments_enabled():
    if not settings.MOCK_PAYMENTS_ENABLED:
        raise PermissionDenied("Mock payments are disabled.")


class PaymentCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=PaymentCreateSerializer,
        responses={201: PaymentCreateResponseSerializer},
    )

    @transaction.atomic
    def post(self, request):
        ensure_mock_payments_enabled()
        serializer = PaymentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        plan = serializer.validated_data["plan"]

        payment = Payment.objects.create(
            user=request.user,
            plan=plan,
            amount=plan.price,
            duration_days=plan.duration_days,
        )
        record_audit_event(
            actor=request.user,
            action="PAYMENT_CREATED",
            target_type="Payment",
            target_id=payment.pk,
            target_label=str(payment.authority),
            source=AuditLog.Source.API,
            details={
                "amount": payment.amount,
                "plan_id": payment.plan_id,
                "duration_days": payment.duration_days,
            },
        )

        return Response(
            {
                "payment": PaymentSerializer(payment).data,
                "mock_token": create_mock_token(payment),
                "mock_complete_endpoint": (
                    f"/api/v1/payments/{payment.authority}/mock-complete/"
                ),
                "message": "Test payment created. No real money was charged.",
            },
            status=status.HTTP_201_CREATED,
        )


class MyPaymentListView(generics.ListAPIView):
    serializer_class = PaymentSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Payment.objects.filter(
            user=self.request.user
        ).select_related("plan")


class PaymentDetailView(generics.RetrieveAPIView):
    serializer_class = PaymentSerializer
    permission_classes = [permissions.IsAuthenticated]
    lookup_field = "authority"

    def get_queryset(self):
        return Payment.objects.filter(
            user=self.request.user
        ).select_related("plan")


class MockPaymentCompleteView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=MockCompleteSerializer,
        responses={200: PaymentSerializer},
    )


    def post(self, request, authority):
        ensure_mock_payments_enabled()
        payment = get_object_or_404(
            Payment,
            authority=authority,
            user=request.user,
        )

        serializer = MockCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        payment = complete_mock_payment(
            payment_id=payment.id,
            user_id=request.user.id,
            token=serializer.validated_data["token"],
            outcome=serializer.validated_data["outcome"],
        )

        return Response(PaymentSerializer(payment).data)
