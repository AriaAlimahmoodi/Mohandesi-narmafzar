from datetime import timedelta

from django.contrib import admin
from django.test import RequestFactory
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
            result=AuditLog.Result.SUCCESS,
            source=AuditLog.Source.API,
            details={"secret": "must-not-be-exposed"},
        )
        self.second_log = AuditLog.objects.create(
            actor=self.user,
            action="SUBSCRIPTION_ACTIVATED",
            target_type="Subscription",
            target_id="20",
            target_label="Test Subscription",
            result=AuditLog.Result.FAILURE,
            source=AuditLog.Source.ADMIN,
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
        self.assertEqual(len(response.data["results"]), 2)

    def test_filter_by_actor(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"actor": self.admin.id})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(response.data["results"][0]["action"], "ROLE_CHANGED")

    def test_filter_by_action_and_target_type(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            self.url,
            {
                "action": "SUBSCRIPTION_ACTIVATED",
                "target_type": "Subscription",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(response.data["results"][0]["target_id"], "20")

    def test_filter_by_datetime_range(self):
        older = timezone.now() - timedelta(days=2)
        newer = timezone.now() - timedelta(days=1)

        AuditLog.objects.filter(pk=self.first_log.pk).update(
            created_at=older
        )
        AuditLog.objects.filter(pk=self.second_log.pk).update(
            created_at=newer
        )

        self.client.force_authenticate(user=self.admin)

        response = self.client.get(
            self.url,
            {
                "from": (
                    older - timedelta(minutes=1)
                ).isoformat(),
                "to": (
                    older + timedelta(minutes=1)
                ).isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 1)
        self.assertEqual(response.data["results"][0]["id"], self.first_log.id)

    def test_from_datetime_cannot_be_later_than_to_datetime(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.get(
            self.url,
            {
                "from": "2026-11-29T12:00:00Z",
                "to": "2026-11-29T10:00:00Z",
            },
        )

        self.assertEqual(response.status_code, 400)

    def test_invalid_actor_filter_returns_400(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"actor": "invalid"})
        self.assertEqual(response.status_code, 400)

    def test_invalid_datetime_filter_returns_400(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url, {"from": "not-a-date"})
        self.assertEqual(response.status_code, 400)

    def test_result_and_source_are_returned(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)

        returned = {
            item["action"]: item
            for item in response.data["results"]
        }

        self.assertEqual(
            returned["ROLE_CHANGED"]["result"],
            AuditLog.Result.SUCCESS,
        )
        self.assertEqual(
            returned["ROLE_CHANGED"]["source"],
            AuditLog.Source.API,
        )
        self.assertEqual(
            returned["SUBSCRIPTION_ACTIVATED"]["result"],
            AuditLog.Result.FAILURE,
        )
        self.assertEqual(
            returned["SUBSCRIPTION_ACTIVATED"]["source"],
            AuditLog.Source.ADMIN,
        )

    def test_sensitive_details_are_not_exposed(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)

        for item in response.data["results"]:
            self.assertNotIn("details", item)

    def test_audit_logs_cannot_be_modified_or_deleted_through_api(self):
        self.client.force_authenticate(user=self.admin)

        for method in ("post", "put", "patch", "delete"):
            response = getattr(self.client, method)(self.url)
            self.assertEqual(response.status_code, 405)

    def test_audit_logs_are_paginated_with_50_items_per_page(self):
        self.client.force_authenticate(user=self.admin)

        AuditLog.objects.bulk_create([
            AuditLog(
                actor=self.admin,
                action="RESOURCE_CREATED",
                target_type="Resource",
                target_id=str(index),
                target_label=f"Test Resource {index}",
                created_at=timezone.now(),
            )
            for index in range(51)
        ])

        first_page = self.client.get(self.url)

        self.assertEqual(first_page.status_code, 200)
        self.assertEqual(first_page.data["count"], 53)
        self.assertEqual(len(first_page.data["results"]), 50)
        self.assertIsNotNone(first_page.data["next"])
        self.assertIsNone(first_page.data["previous"])

        second_page = self.client.get(self.url, {"page": 2})

        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(len(second_page.data["results"]), 3)
        self.assertIsNone(second_page.data["next"])
        self.assertIsNotNone(second_page.data["previous"])
    def test_audit_log_admin_is_read_only(self):
        model_admin = admin.site._registry[AuditLog]
        request = RequestFactory().get("/admin/access_control/auditlog/")

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))

        expected_readonly = {
            "actor",
            "action",
            "target_type",
            "target_id",
            "target_label",
            "result",
            "source",
            "details",
            "created_at",
        }

        self.assertEqual(
            set(model_admin.readonly_fields),
            expected_readonly,
        )
