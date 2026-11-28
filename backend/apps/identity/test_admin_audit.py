from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory, TestCase

from apps.access_control.models import AuditLog
from apps.identity.admin import LibraryUserAdmin
from apps.identity.models import User


class UserRoleAuditTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username="role_admin",
            password="test12345",
            role=User.Role.ADMIN,
        )
        self.target_user = User.objects.create_user(
            username="role_target",
            password="test12345",
            role=User.Role.USER,
        )
        self.request = RequestFactory().post("/admin/")
        self.request.user = self.admin_user
        self.model_admin = LibraryUserAdmin(User, AdminSite())

    def test_role_change_creates_audit_log(self):
        self.target_user.role = User.Role.LIBRARIAN

        self.model_admin.save_model(
            self.request, self.target_user, None, True
        )

        event = AuditLog.objects.get(action="USER_ROLE_CHANGED")
        self.assertEqual(event.actor, self.admin_user)
        self.assertEqual(event.target_id, str(self.target_user.pk))
        self.assertEqual(event.details["previous_role"], User.Role.USER)
        self.assertEqual(event.details["new_role"], User.Role.LIBRARIAN)
        self.assertEqual(event.source, AuditLog.Source.ADMIN)

    def test_unchanged_role_does_not_create_audit_log(self):
        self.model_admin.save_model(
            self.request, self.target_user, None, True
        )

        self.assertFalse(
            AuditLog.objects.filter(action="USER_ROLE_CHANGED").exists()
        )


class UserStatusAuditTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(
            username="status_admin",
            password="test12345",
            role=User.Role.ADMIN,
        )
        self.target_user = User.objects.create_user(
            username="status_target",
            password="test12345",
            role=User.Role.USER,
        )
        self.request = RequestFactory().post("/admin/")
        self.request.user = self.admin_user
        self.model_admin = LibraryUserAdmin(User, AdminSite())

    def test_status_change_creates_audit_log(self):
        self.target_user.is_active = False

        self.model_admin.save_model(
            self.request, self.target_user, None, True
        )

        event = AuditLog.objects.get(action="USER_STATUS_CHANGED")
        self.assertEqual(event.actor, self.admin_user)
        self.assertEqual(event.target_id, str(self.target_user.pk))
        self.assertTrue(event.details["previous_is_active"])
        self.assertFalse(event.details["new_is_active"])
        self.assertEqual(event.source, AuditLog.Source.ADMIN)

    def test_unchanged_status_does_not_create_audit_log(self):
        self.model_admin.save_model(
            self.request, self.target_user, None, True
        )

        self.assertFalse(
            AuditLog.objects.filter(action="USER_STATUS_CHANGED").exists()
        )

    def test_role_and_status_changes_create_separate_audit_logs(self):
        self.target_user.role = User.Role.LIBRARIAN
        self.target_user.is_active = False

        self.model_admin.save_model(
            self.request, self.target_user, None, True
        )

        self.assertTrue(
            AuditLog.objects.filter(
                action="USER_ROLE_CHANGED",
                target_id=str(self.target_user.pk),
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                action="USER_STATUS_CHANGED",
                target_id=str(self.target_user.pk),
            ).exists()
        )
