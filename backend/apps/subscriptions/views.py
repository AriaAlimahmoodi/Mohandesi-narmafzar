from datetime import timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema

from apps.access_control.api_permissions import IsSuperAdmin
from apps.access_control.audit import record_audit_event
from apps.access_control.models import SubscriptionPlanCollection, SubscriptionPlanResource

from .admin_serializers import (
    AdminPlanCollectionSerializer,
    AdminPlanResourceSerializer,
    AdminSubscriptionPlanSerializer,
    AdminUserSubscriptionCreateSerializer,
)
from .models import SubscriptionPlan, UserSubscription
from .services import expire_due_subscriptions
from .serializers import (
    SubscriptionPlanSerializer,
    UserSubscriptionSerializer,
)


class SubscriptionPlanListView(generics.ListAPIView):
    serializer_class = SubscriptionPlanSerializer
    permission_classes = [permissions.AllowAny]

    def get_queryset(self):
        return SubscriptionPlan.objects.filter(is_active=True)


class MySubscriptionListView(generics.ListAPIView):
    serializer_class = UserSubscriptionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        expire_due_subscriptions(user=self.request.user)
        return (
            UserSubscription.objects
            .filter(user=self.request.user)
            .select_related("plan")
        )


class CancelSubscriptionView(generics.GenericAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = UserSubscriptionSerializer

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        expire_due_subscriptions(user=request.user)
        subscription = get_object_or_404(
            UserSubscription.objects.select_for_update(),
            pk=kwargs["subscription_id"],
            user=request.user,
        )

        if subscription.status != UserSubscription.Status.ACTIVE:
            raise ValidationError(
                "Only active subscriptions can be cancelled."
            )

        subscription.status = UserSubscription.Status.CANCELLED
        subscription.save(update_fields=["status"])

        record_audit_event(
            actor=request.user,
            action="SUBSCRIPTION_CANCELLED",
            target_type="UserSubscription",
            target_id=subscription.pk,
            target_label=str(subscription),
            source="API",
        )

        return Response(self.get_serializer(subscription).data)


class AdminSubscriptionPlanListCreateView(generics.ListCreateAPIView):
    serializer_class = AdminSubscriptionPlanSerializer
    permission_classes = [IsSuperAdmin]
    queryset = SubscriptionPlan.objects.all()

    @transaction.atomic
    def perform_create(self, serializer):
        plan = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_PLAN_CREATED",
            target_type="SubscriptionPlan",
            target_id=plan.pk,
            target_label=plan.name,
            source="API",
        )


class AdminSubscriptionPlanDetailView(generics.RetrieveUpdateAPIView):
    serializer_class = AdminSubscriptionPlanSerializer
    permission_classes = [IsSuperAdmin]
    queryset = SubscriptionPlan.objects.all()

    @transaction.atomic
    def perform_update(self, serializer):
        plan = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_PLAN_UPDATED",
            target_type="SubscriptionPlan",
            target_id=plan.pk,
            target_label=plan.name,
            source="API",
        )


class AdminPlanResourceListCreateView(generics.ListCreateAPIView):
    serializer_class = AdminPlanResourceSerializer
    permission_classes = [IsSuperAdmin]

    def get_queryset(self):
        queryset = SubscriptionPlanResource.objects.select_related(
            "plan", "resource"
        )
        plan_id = self.request.query_params.get("plan")
        if plan_id:
            queryset = queryset.filter(plan_id=plan_id)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        mapping = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_RESOURCE_ASSIGNED",
            target_type="SubscriptionPlanResource",
            target_id=mapping.pk,
            target_label=f"{mapping.plan} - {mapping.resource}",
            source="API",
        )


class AdminPlanResourceDeleteView(generics.DestroyAPIView):
    serializer_class = AdminPlanResourceSerializer
    permission_classes = [IsSuperAdmin]
    queryset = SubscriptionPlanResource.objects.select_related(
        "plan", "resource"
    )

    @transaction.atomic
    def perform_destroy(self, instance):
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_RESOURCE_REMOVED",
            target_type="SubscriptionPlanResource",
            target_id=instance.pk,
            target_label=f"{instance.plan} - {instance.resource}",
            source="API",
        )
        instance.delete()



class AdminPlanCollectionListCreateView(generics.ListCreateAPIView):
    serializer_class = AdminPlanCollectionSerializer
    permission_classes = [IsSuperAdmin]

    def get_queryset(self):
        queryset = SubscriptionPlanCollection.objects.select_related(
            "plan", "collection"
        )
        plan_id = self.request.query_params.get("plan")
        collection_id = self.request.query_params.get("collection")
        if plan_id:
            queryset = queryset.filter(plan_id=plan_id)
        if collection_id:
            queryset = queryset.filter(collection_id=collection_id)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        mapping = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_COLLECTION_ASSIGNED",
            target_type="SubscriptionPlanCollection",
            target_id=mapping.pk,
            target_label=f"{mapping.plan} - {mapping.collection}",
            source="API",
        )


class AdminPlanCollectionDeleteView(generics.DestroyAPIView):
    serializer_class = AdminPlanCollectionSerializer
    permission_classes = [IsSuperAdmin]
    queryset = SubscriptionPlanCollection.objects.select_related(
        "plan", "collection"
    )

    @transaction.atomic
    def perform_destroy(self, instance):
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_COLLECTION_REMOVED",
            target_type="SubscriptionPlanCollection",
            target_id=instance.pk,
            target_label=f"{instance.plan} - {instance.collection}",
            source="API",
        )
        instance.delete()

class AdminSubscriptionListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsSuperAdmin]

    def get_queryset(self):
        expire_due_subscriptions()
        queryset = UserSubscription.objects.select_related(
            "user", "plan"
        )
        status_filter = self.request.query_params.get("status")
        plan_id = self.request.query_params.get("plan")
        user_id = self.request.query_params.get("user")

        if status_filter:
            queryset = queryset.filter(status=status_filter)
        if plan_id:
            queryset = queryset.filter(plan_id=plan_id)
        if user_id:
            queryset = queryset.filter(user_id=user_id)

        return queryset

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminUserSubscriptionCreateSerializer
        return UserSubscriptionSerializer

    @transaction.atomic
    def perform_create(self, serializer):
        subscription = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="SUBSCRIPTION_CREATED",
            target_type="UserSubscription",
            target_id=subscription.pk,
            target_label=str(subscription),
            source="API",
        )


class AdminSubscriptionActionView(APIView):
    permission_classes = [IsSuperAdmin]

    @extend_schema(
        operation_id="admin_subscription_action",
        request=None,
        responses={200: UserSubscriptionSerializer},
    )
    @transaction.atomic
    def post(self, request, subscription_id, action):
        subscription = get_object_or_404(
            UserSubscription.objects.select_for_update().select_related(
                "user", "plan"
            ),
            pk=subscription_id,
        )
        expire_due_subscriptions(user=subscription.user)
        subscription.refresh_from_db()

        if action in ("activate", "renew"):
            if not subscription.user.is_active:
                raise ValidationError(
                    "Cannot activate a subscription for an inactive user."
                )
            if not subscription.plan.is_active:
                raise ValidationError(
                    "Cannot activate an inactive subscription plan."
                )

        now = timezone.now()

        if action == "activate":
            subscription.start_date = now
            subscription.end_date = now + timedelta(
                days=subscription.plan.duration_days
            )
            subscription.status = UserSubscription.Status.ACTIVE
            audit_action = "SUBSCRIPTION_ACTIVATED"

        elif action == "renew":
            if subscription.status == UserSubscription.Status.ACTIVE:
                base_date = max(subscription.end_date, now)
            else:
                base_date = now
            subscription.end_date = base_date + timedelta(
                days=subscription.plan.duration_days
            )
            subscription.status = UserSubscription.Status.ACTIVE
            audit_action = "SUBSCRIPTION_RENEWED"

        elif action == "cancel":
            if subscription.status != UserSubscription.Status.ACTIVE:
                raise ValidationError(
                    "Only active subscriptions can be cancelled."
                )
            subscription.status = UserSubscription.Status.CANCELLED
            audit_action = "SUBSCRIPTION_CANCELLED_BY_ADMIN"

        else:
            raise ValidationError("Unsupported subscription action.")

        subscription.save(
            update_fields=[
                "start_date", "end_date", "status"
            ]
        )

        record_audit_event(
            actor=request.user,
            action=audit_action,
            target_type="UserSubscription",
            target_id=subscription.pk,
            target_label=str(subscription),
            source="API",
        )

        return Response(
            UserSubscriptionSerializer(subscription).data,
            status=status.HTTP_200_OK,
        )
