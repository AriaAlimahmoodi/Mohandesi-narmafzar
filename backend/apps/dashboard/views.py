from django.db.models import Count
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access_control.api_permissions import IsSuperAdmin
from apps.identity.models import User
from apps.resources.models import Resource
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
