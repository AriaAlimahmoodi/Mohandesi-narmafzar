from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.resources.models import Resource, ResourceActivity
from apps.subscriptions.models import SubscriptionPlan, UserSubscription

User = get_user_model()


class DashboardOverviewAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username="dashboard_admin", password="TestPassword123",
            role=User.Role.ADMIN,
        )
        self.user = User.objects.create_user(
            username="dashboard_user", password="TestPassword123",
            role=User.Role.USER,
        )
        self.inactive_user = User.objects.create_user(
            username="dashboard_inactive", password="TestPassword123",
            role=User.Role.USER, is_active=False,
        )
        self.plan = SubscriptionPlan.objects.create(
            name="Dashboard Test Plan", duration_days=30, price=100000,
        )

    def test_anonymous_user_is_denied(self):
        response = self.client.get("/api/v1/dashboard/overview/")
        self.assertEqual(response.status_code, 401)

    def test_regular_user_is_denied(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get("/api/v1/dashboard/overview/")
        self.assertEqual(response.status_code, 403)

    def test_admin_can_access_dashboard(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/v1/dashboard/overview/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(response.data.keys()), {"users", "resources", "subscriptions"}
        )
    def test_dashboard_statistics(self):
        Resource.objects.create(
            title="Published Resource", status=Resource.Status.PUBLISHED,
            created_by=self.admin,
        )
        Resource.objects.create(
            title="Draft Resource", status=Resource.Status.DRAFT,
            created_by=self.admin,
        )
        now = timezone.now()
        UserSubscription.objects.create(
            user=self.user, plan=self.plan,
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=29),
            status=UserSubscription.Status.ACTIVE,
        )
        UserSubscription.objects.create(
            user=self.user, plan=self.plan,
            start_date=now - timedelta(days=10),
            end_date=now - timedelta(days=1),
            status=UserSubscription.Status.EXPIRED,
        )

        self.client.force_authenticate(user=self.admin)
        response = self.client.get("/api/v1/dashboard/overview/")
        self.assertEqual(response.status_code, 200)

        users = response.data["users"]
        self.assertEqual(users["total"], 3)
        self.assertEqual(users["active"], 2)
        self.assertEqual(users["inactive"], 1)
        self.assertEqual(users["by_role"]["ADMIN"], 1)
        self.assertEqual(users["by_role"]["USER"], 2)

        resources = response.data["resources"]
        self.assertEqual(resources["total"], 2)
        self.assertEqual(resources["by_status"]["PUBLISHED"], 1)
        self.assertEqual(resources["by_status"]["DRAFT"], 1)

        subscriptions = response.data["subscriptions"]
        self.assertEqual(subscriptions["total"], 2)
        self.assertEqual(subscriptions["valid"], 1)
        self.assertEqual(subscriptions["by_status"]["ACTIVE"], 1)
        self.assertEqual(subscriptions["by_status"]["EXPIRED"], 1)



class ResourceActivityReportAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username="activity_admin",
            password="TestPassword123",
            role=User.Role.ADMIN,
        )
        self.user = User.objects.create_user(
            username="activity_user",
            password="TestPassword123",
            role=User.Role.USER,
        )
        self.resource = Resource.objects.create(
            title="Activity Resource",
            status=Resource.Status.PUBLISHED,
            created_by=self.admin,
        )
        self.second_resource = Resource.objects.create(
            title="Second Activity Resource",
            status=Resource.Status.PUBLISHED,
            created_by=self.admin,
        )
        self.url = "/api/v1/dashboard/resource-activity/"

    def test_anonymous_user_is_denied(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 401)

    def test_regular_user_is_denied(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_access_activity_report(self):
        ResourceActivity.objects.create(
            resource=self.resource,
            resource_title=self.resource.title,
            event_type=ResourceActivity.EventType.VIEW,
            user=self.user,
        )
        ResourceActivity.objects.create(
            resource=self.resource,
            resource_title=self.resource.title,
            event_type=ResourceActivity.EventType.DOWNLOAD,
            user=self.user,
        )
        ResourceActivity.objects.create(
            resource=self.resource,
            resource_title=self.resource.title,
            event_type=ResourceActivity.EventType.READ,
            user=self.user,
        )
        ResourceActivity.objects.create(
            resource=self.second_resource,
            resource_title=self.second_resource.title,
            event_type=ResourceActivity.EventType.VIEW,
            user=self.user,
        )

        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["totals"]["views"], 2)
        self.assertEqual(response.data["totals"]["downloads"], 1)
        self.assertEqual(response.data["totals"]["reads"], 1)
        self.assertEqual(len(response.data["popular_resources"]), 2)
        self.assertEqual(
            response.data["popular_resources"][0]["resource_title"],
            self.resource.title,
        )
        self.assertEqual(
            response.data["popular_resources"][0]["reads"],
            1,
        )
        self.assertNotIn("user", response.data)
        self.assertNotIn("user", response.data["popular_resources"][0])

    def test_date_filter_only_includes_activities_in_period(self):
        ResourceActivity.objects.create(
            resource=self.resource,
            resource_title=self.resource.title,
            event_type=ResourceActivity.EventType.VIEW,
            user=self.user,
        )
        old_activity = ResourceActivity.objects.create(
            resource=self.resource,
            resource_title=self.resource.title,
            event_type=ResourceActivity.EventType.DOWNLOAD,
            user=self.user,
        )
        ResourceActivity.objects.filter(pk=old_activity.pk).update(
            created_at=timezone.now() - timedelta(days=10)
        )

        today = timezone.localdate().isoformat()
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            self.url,
            {"from": today, "to": today},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["totals"]["views"], 1)
        self.assertEqual(response.data["totals"]["downloads"], 0)

    def test_incomplete_date_filter_is_rejected(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"from": "2026-11-01"})
        self.assertEqual(response.status_code, 400)

    def test_invalid_date_format_is_rejected(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            self.url,
            {"from": "01-11-2026", "to": "2026-11-29"},
        )
        self.assertEqual(response.status_code, 400)

    def test_reversed_date_range_is_rejected(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            self.url,
            {"from": "2026-11-29", "to": "2026-11-01"},
        )
        self.assertEqual(response.status_code, 400)
