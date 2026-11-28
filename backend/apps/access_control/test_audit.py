from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APITestCase

from apps.identity.models import User
from apps.access_control.models import AuditLog


class AuditLogAPITests(APITestCase):
    url = "/api/v1/access-control/audit-logs/"

    def setUp(self):
        self.admin = User.objects.create_user(
            username="audit_admin",
            password="test12345",
            role=User.Role.ADMIN,
        )
        self.user = User.objects.create_user(
            username="audit_user",
            password="test12345",
            role=User.Role.USER,
        )

        self.first_log = AuditLog.objects.create(
            actor=self.admin,
            action="ROLE_CHANGED",
            target_type="User",
            target_id="10",
            target_label="Test User",
        )
        self.second_log = AuditLog.objects.create(
            actor=self.user,
            action="SUBSCRIPTION_ACTIVATED",
            target_type="Subscription",
            target_id="20",
            target_label="Test Subscription",
        )

    def test_anonymous_user_cannot_list_audit_logs(self):
        response = self.client.get(self.url)
        self.assertIn(response.status_code, (401, 403))

    def test_regular_user_cannot_list_audit_logs(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 403)

    def test_super_admin_can_list_audit_logs(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

    def test_filter_by_actor(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"actor": self.admin.id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["action"], "ROLE_CHANGED")

    def test_filter_by_action_and_target_type(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            self.url,
            {"action": "SUBSCRIPTION_ACTIVATED", "target_type": "Subscription"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["target_id"], "20")

    def test_invalid_actor_filter_returns_400(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"actor": "invalid"})
        self.assertEqual(response.status_code, 400)

    def test_invalid_datetime_filter_returns_400(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"from": "not-a-date"})
        self.assertEqual(response.status_code, 400)

    def test_audit_logs_cannot_be_modified_or_deleted(self):
        self.client.force_authenticate(user=self.admin)

        for method in ("post", "put", "patch", "delete"):
            response = getattr(self.client, method)(self.url)
            self.assertEqual(response.status_code, 405)
