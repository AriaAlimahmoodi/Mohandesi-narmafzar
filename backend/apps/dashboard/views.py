from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from drf_spectacular.utils import extend_schema, inline_serializer, OpenApiParameter, OpenApiTypes
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access_control.api_permissions import IsSuperAdmin
from apps.identity.models import User
from apps.resources.models import Resource, ResourceActivity
from apps.subscriptions.models import UserSubscription


class DashboardOverviewView(APIView):
    permission_classes = [IsSuperAdmin]

    @extend_schema(
        responses={
            200: inline_serializer(
                name="DashboardOverviewResponse",
                fields={
                    "users": inline_serializer(
                        name="DashboardUsers",
                        fields={
                            "total": serializers.IntegerField(),
                            "active": serializers.IntegerField(),
                            "inactive": serializers.IntegerField(),
                            "by_role": serializers.DictField(
                                child=serializers.IntegerField()
                            ),
                        },
                    ),
                    "resources": inline_serializer(
                        name="DashboardResources",
                        fields={
                            "total": serializers.IntegerField(),
                            "by_status": serializers.DictField(
                                child=serializers.IntegerField()
                            ),
                        },
                    ),
                    "subscriptions": inline_serializer(
                        name="DashboardSubscriptions",
                        fields={
                            "total": serializers.IntegerField(),
                            "valid": serializers.IntegerField(),
                            "by_status": serializers.DictField(
                                child=serializers.IntegerField()
                            ),
                        },
                    ),
                },
            ),
        },
    )
    def get(self, request):
        now = timezone.now()

        users_by_role = {
            item["role"]: item["total"]
            for item in User.objects.values("role").annotate(total=Count("id"))
        }

        resources_by_status = {
            item["status"]: item["total"]
            for item in Resource.objects.values("status").annotate(total=Count("id"))
        }

        subscriptions_by_status = {
            item["status"]: item["total"]
            for item in UserSubscription.objects.values("status").annotate(
                total=Count("id")
            )
        }

        valid_subscriptions = UserSubscription.objects.filter(
            status=UserSubscription.Status.ACTIVE,
            start_date__lte=now,
            end_date__gt=now,
            user__is_active=True,
        ).count()

        return Response({
            "users": {
                "total": User.objects.count(),
                "active": User.objects.filter(is_active=True).count(),
                "inactive": User.objects.filter(is_active=False).count(),
                "by_role": users_by_role,
            },
            "resources": {
                "total": Resource.objects.count(),
                "by_status": resources_by_status,
            },
            "subscriptions": {
                "total": UserSubscription.objects.count(),
                "valid": valid_subscriptions,
                "by_status": subscriptions_by_status,
            },
        })


class ResourceActivityReportView(APIView):
    permission_classes = [IsSuperAdmin]

    @extend_schema(
        parameters=[
            OpenApiParameter(
                name="from",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Report start date in YYYY-MM-DD format.",
            ),
            OpenApiParameter(
                name="to",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Report end date in YYYY-MM-DD format.",
            ),
        ],
        responses={
            200: inline_serializer(
                name="ResourceActivityReportResponse",
                fields={
                    "period": inline_serializer(
                        name="ResourceActivityReportPeriod",
                        fields={
                            "from": serializers.DateField(allow_null=True),
                            "to": serializers.DateField(allow_null=True),
                        },
                    ),
                    "totals": inline_serializer(
                        name="ResourceActivityReportTotals",
                        fields={
                            "views": serializers.IntegerField(),
                            "downloads": serializers.IntegerField(),
                            "reads": serializers.IntegerField(),
                        },
                    ),
                    "popular_resources": inline_serializer(
                        name="PopularResourceActivity",
                        fields={
                            "resource_id": serializers.IntegerField(),
                            "resource_title": serializers.CharField(),
                            "views": serializers.IntegerField(),
                            "downloads": serializers.IntegerField(),
                            "reads": serializers.IntegerField(),
                        },
                        many=True,
                    ),
                },
            ),
            400: inline_serializer(
                name="ResourceActivityReportError",
                fields={"detail": serializers.CharField()},
            ),
        },
    )
    def get(self, request):
        from_value = request.query_params.get("from")
        to_value = request.query_params.get("to")

        if bool(from_value) != bool(to_value):
            return Response(
                {"detail": "Both 'from' and 'to' dates must be provided together."},
                status=400,
            )

        start_datetime = None
        end_datetime = None

        if from_value and to_value:
            from_date = parse_date(from_value)
            to_date = parse_date(to_value)

            if from_date is None or to_date is None:
                return Response(
                    {"detail": "Dates must use the YYYY-MM-DD format."},
                    status=400,
                )

            if from_date > to_date:
                return Response(
                    {"detail": "'from' date must not be later than 'to' date."},
                    status=400,
                )

            start_datetime = timezone.make_aware(
                datetime.combine(from_date, time.min)
            )
            end_datetime = timezone.make_aware(
                datetime.combine(to_date + timedelta(days=1), time.min)
            )

        activities = ResourceActivity.objects.all()

        if start_datetime is not None:
            activities = activities.filter(
                created_at__gte=start_datetime,
                created_at__lt=end_datetime,
            )

        views = activities.filter(
            event_type=ResourceActivity.EventType.VIEW
        ).count()

        downloads = activities.filter(
            event_type=ResourceActivity.EventType.DOWNLOAD
        ).count()

        reads = activities.filter(
            event_type=ResourceActivity.EventType.READ
        ).count()

        popular_resources = (
            activities
            .values("resource_id", "resource_title")
            .annotate(
                views=Count(
                    "id",
                    filter=Q(event_type=ResourceActivity.EventType.VIEW),
                ),
                downloads=Count(
                    "id",
                    filter=Q(event_type=ResourceActivity.EventType.DOWNLOAD),
                ),
                reads=Count(
                    "id",
                    filter=Q(event_type=ResourceActivity.EventType.READ),
                ),
            )
            .order_by("-downloads", "-views", "resource_title")[:10]
        )

        return Response({
            "period": {
                "from": from_value or None,
                "to": to_value or None,
            },
            "totals": {
                "views": views,
                "downloads": downloads,
                "reads": reads,
            },
            "popular_resources": list(popular_resources),
        })
