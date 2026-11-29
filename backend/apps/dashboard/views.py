from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access_control.api_permissions import IsSuperAdmin
from apps.identity.models import User
from apps.resources.models import Resource, ResourceActivity
from apps.subscriptions.models import UserSubscription


class DashboardOverviewView(APIView):
    permission_classes = [IsSuperAdmin]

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
            },
            "popular_resources": list(popular_resources),
        })
