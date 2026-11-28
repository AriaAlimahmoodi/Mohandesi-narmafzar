from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from apps.access_control.models import AccessGrant, SubscriptionPlanResource
from apps.resources.models import Resource

from .models import SubscriptionPlan, UserSubscription


class AdminSubscriptionPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = SubscriptionPlan
        fields = (
            "id", "name", "description", "duration_days",
            "price", "is_active", "created_at",
        )
        read_only_fields = ("id", "created_at")

    def validate_duration_days(self, value):
        if value < 1:
            raise serializers.ValidationError(
                "Duration must be at least one day."
            )
        return value


class AdminPlanResourceSerializer(serializers.ModelSerializer):
    resource_title = serializers.CharField(
        source="resource.title", read_only=True
    )

    class Meta:
        model = SubscriptionPlanResource
        fields = (
            "id", "plan", "resource", "resource_title", "operation",
        )
        read_only_fields = ("id", "resource_title")

    def validate(self, attrs):
        resource = attrs.get(
            "resource", getattr(self.instance, "resource", None)
        )
        operation = attrs.get(
            "operation", getattr(self.instance, "operation", None)
        )

        if operation == AccessGrant.Operation.MANAGE_RESOURCE:
            raise serializers.ValidationError({
                "operation": "Management cannot be granted by subscription."
            })

        if resource and (
            resource.status != Resource.Status.PUBLISHED
            or resource.access_policy
            != Resource.AccessPolicy.SUBSCRIPTION_LIMITED
        ):
            raise serializers.ValidationError({
                "resource": (
                    "Only published subscription-limited resources "
                    "can be assigned to a plan."
                )
            })

        return attrs


class AdminUserSubscriptionCreateSerializer(serializers.ModelSerializer):
    start_date = serializers.DateTimeField(
        required=False,
        default=timezone.now,
    )

    class Meta:
        model = UserSubscription
        fields = ("id", "user", "plan", "start_date", "end_date")
        read_only_fields = ("id", "end_date")

    def validate_plan(self, plan):
        if not plan.is_active:
            raise serializers.ValidationError(
                "Cannot assign an inactive subscription plan."
            )
        return plan

    def validate_user(self, user):
        if not user.is_active:
            raise serializers.ValidationError(
                "Cannot subscribe an inactive user."
            )
        return user

    def create(self, validated_data):
        start_date = validated_data["start_date"]
        validated_data["end_date"] = (
            start_date + timedelta(
                days=validated_data["plan"].duration_days
            )
        )
        return super().create(validated_data)
