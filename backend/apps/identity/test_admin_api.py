from django.urls import reverse
from rest_framework.test import APITestCase

from apps.access_control.models import AuditLog
from apps.identity.models import User


class AdminUserAPITests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="api_admin",
            password="test12345",
            role=User.Role.ADMIN,
        )
        self.user = User.objects.create_user(
            username="api_user",
            password="test12345",
            role=User.Role.USER,
        )
        self.list_url = reverse("admin-user-list-create")
        self.detail_url = reverse(
            "admin-user-detail", kwargs={"pk": self.user.pk}
        )
        self.status_url = reverse(
            "admin-user-status", kwargs={"pk": self.user.pk}
        )

    def test_regular_user_cannot_access_admin_user_list(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 403)

    def test_admin_can_list_users(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("results", response.data)

    def test_admin_can_create_user_and_creation_is_audited(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.post(
            self.list_url,
            {
                "username": "new_reader",
                "password": "securepass123",
                "role": User.Role.USER,
                "email": "reader@example.com",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 201)

        created_user = User.objects.get(username="new_reader")
        self.assertTrue(created_user.check_password("securepass123"))
        self.assertTrue(
            AuditLog.objects.filter(
                action="USER_CREATED",
                target_id=str(created_user.pk),
            ).exists()
        )

    def test_admin_role_change_is_audited(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.patch(
            self.detail_url,
            {"role": User.Role.LIBRARIAN},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, User.Role.LIBRARIAN)
        event = AuditLog.objects.get(
            action="USER_ROLE_CHANGED",
            target_id=str(self.user.pk),
        )
        self.assertEqual(event.details["previous_role"], User.Role.USER)
        self.assertEqual(
            event.details["new_role"], User.Role.LIBRARIAN
        )

    def test_admin_can_deactivate_user_and_status_is_audited(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.patch(
            self.status_url,
            {"is_active": False},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        event = AuditLog.objects.get(
            action="USER_STATUS_CHANGED",
            target_id=str(self.user.pk),
        )
        self.assertTrue(event.details["previous_is_active"])
        self.assertFalse(event.details["new_is_active"])

    def test_status_cannot_be_changed_through_detail_endpoint(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.patch(
            self.detail_url,
            {"is_active": False},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_admin_cannot_deactivate_own_account(self):
        self.client.force_authenticate(user=self.admin)
        url = reverse(
            "admin-user-status", kwargs={"pk": self.admin.pk}
        )
        response = self.client.patch(
            url,
            {"is_active": False},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

    def test_admin_accounts_cannot_be_modified_through_detail_api(self):
        protected_admin = User.objects.create_user(
            username="protected_admin",
            password="test12345",
            role=User.Role.ADMIN,
        )
        self.client.force_authenticate(user=self.admin)
        url = reverse(
            "admin-user-detail", kwargs={"pk": protected_admin.pk}
        )
        response = self.client.patch(
            url,
            {"role": User.Role.USER},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
