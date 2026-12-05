from unittest.mock import patch
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from apps.access_control.models import AuditLog
from apps.identity.models import User


class PasswordAndLogoutSecurityTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="security_user",
            password="OldPassword123",
            role=User.Role.USER,
        )

    def authenticate(self):
        login = self.client.post(
            reverse("auth-login"),
            {"username": "security_user", "password": "OldPassword123"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.access = login.data["access"]
        self.refresh = login.data["refresh"]
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {self.access}")

    def test_password_change_requires_authentication(self):
        response = self.client.post(
            reverse("auth-password-change"),
            {"current_password": "OldPassword123", "new_password": "NewPassword456"},
            format="json",
        )
        self.assertEqual(response.status_code, 401)

    def test_password_change_rejects_incorrect_current_password(self):
        self.authenticate()
        response = self.client.post(
            reverse("auth-password-change"),
            {"current_password": "wrong", "new_password": "NewPassword456"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("current_password", response.data)

    def test_password_change_rejects_weak_password(self):
        self.authenticate()
        response = self.client.post(
            reverse("auth-password-change"),
            {"current_password": "OldPassword123", "new_password": "123"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("non_field_errors", response.data)

    def test_password_change_succeeds_without_exposing_password_and_is_audited(self):
        self.authenticate()
        response = self.client.post(
            reverse("auth-password-change"),
            {"current_password": "OldPassword123", "new_password": "NewPassword456"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("OldPassword123", str(response.data))
        self.assertNotIn("NewPassword456", str(response.data))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("NewPassword456"))
        event = AuditLog.objects.get(action="PASSWORD_CHANGED", target_id=str(self.user.pk))
        self.assertNotIn("password", str(event.details).lower())

    @patch("apps.identity.views.record_audit_event", side_effect=RuntimeError("Audit unavailable"))
    def test_password_change_rolls_back_if_audit_fails(self, mock_audit):
        self.authenticate()

        with self.assertRaises(RuntimeError):
            self.client.post(
                reverse("auth-password-change"),
                {"current_password": "OldPassword123", "new_password": "NewPassword456"},
                format="json",
            )

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("OldPassword123"))
        self.assertFalse(self.user.check_password("NewPassword456"))
        self.assertFalse(
            BlacklistedToken.objects.filter(token__user=self.user).exists()
        )
        self.assertFalse(
            AuditLog.objects.filter(
                action="PASSWORD_CHANGED",
                target_id=str(self.user.pk),
            ).exists()
        )
    def test_password_change_invalidates_existing_refresh_tokens(self):
        self.authenticate()
        old_refresh = self.refresh

        response = self.client.post(
            reverse("auth-password-change"),
            {"current_password": "OldPassword123", "new_password": "NewPassword456"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

        refresh_response = self.client.post(
            reverse("auth-refresh"),
            {"refresh": old_refresh},
            format="json",
        )
        self.assertEqual(refresh_response.status_code, 401)

    def test_logout_blacklists_refresh_and_refresh_attempt_is_rejected(self):
        self.authenticate()
        response = self.client.post(
            reverse("auth-logout"),
            {"refresh": self.refresh},
            format="json",
        )
        self.assertEqual(response.status_code, 200)

        refresh_response = self.client.post(
            reverse("auth-refresh"),
            {"refresh": self.refresh},
            format="json",
        )
        self.assertEqual(refresh_response.status_code, 401)

    def test_logout_cannot_blacklist_another_users_refresh_token(self):
        self.authenticate()

        other_user = User.objects.create_user(
            username="another_security_user",
            password="OtherPassword123",
            role=User.Role.USER,
        )
        other_refresh = RefreshToken.for_user(other_user)

        response = self.client.post(
            reverse("auth-logout"),
            {"refresh": str(other_refresh)},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            BlacklistedToken.objects.filter(token__jti=other_refresh["jti"]).exists()
        )
    def test_logout_rejects_invalid_refresh_token(self):
        self.authenticate()
        response = self.client.post(
            reverse("auth-logout"),
            {"refresh": "not-a-jwt"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "identity-throttle-tests"}})
class IdentityThrottlingTests(APITestCase):
    def setUp(self):
        cache.clear()

    def test_login_and_registration_throttles_are_enforced(self):
        login_url = reverse("auth-login")
        last_login = None
        for index in range(11):
            last_login = self.client.post(
                login_url,
                {"username": "missing", "password": "missing"},
                format="json",
            )
        self.assertEqual(last_login.status_code, 429)

        cache.clear()
        register_url = reverse("auth-register")
        last_registration = None
        for index in range(21):
            last_registration = self.client.post(
                register_url,
                {
                    "username": f"throttle_user_{index}",
                    "password": "StrongPassword123",
                },
                format="json",
            )
        self.assertEqual(last_registration.status_code, 429)



@override_settings(
    SECURE_SSL_REDIRECT=True,
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    ALLOWED_HOSTS=["localhost"],
)
class HTTPSRedirectSecurityTests(SimpleTestCase):
    def test_http_request_redirects_to_https(self):
        response = self.client.get("/", HTTP_HOST="localhost")

        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://localhost/")

    def test_forwarded_https_request_does_not_redirect(self):
        response = self.client.get(
            "/",
            HTTP_HOST="localhost",
            HTTP_X_FORWARDED_PROTO="https",
        )

        self.assertNotEqual(response.status_code, 301)
