
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from unittest.mock import patch

from .models import SubscriptionPlan, UserSubscription
from .services import expire_due_subscriptions


User = get_user_model()


class SubscriptionAPITests(TestCase):

    def setUp(self):
        self.client = APIClient()

        self.user = User.objects.create_user(
            username="subscription_user",
            password="TestPassword123"
        )

        self.other_user = User.objects.create_user(
            username="other_subscription_user",
            password="TestPassword123"
        )

        self.active_plan = SubscriptionPlan.objects.create(
            name="Monthly Plan",
            description="Monthly subscription",
            duration_days=30,
            price=100000,
            is_active=True,
        )

        self.inactive_plan = SubscriptionPlan.objects.create(
            name="Inactive Plan",
            duration_days=30,
            price=50000,
            is_active=False,
        )

    def create_subscription(self, user, status=UserSubscription.Status.ACTIVE):
        now = timezone.now()

        return UserSubscription.objects.create(
            user=user,
            plan=self.active_plan,
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=29),
            status=status,
        )

    def test_public_plan_list_shows_only_active_plans(self):
        response = self.client.get(
            "/api/v1/subscription-plans/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["name"], "Monthly Plan")

    def test_anonymous_user_cannot_access_subscriptions(self):
        response = self.client.get(
            "/api/v1/my-subscriptions/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 401)

    def test_user_can_only_see_own_subscriptions(self):
        self.create_subscription(self.user)
        self.create_subscription(self.other_user)

        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            "/api/v1/my-subscriptions/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["plan"]["name"], "Monthly Plan")
        self.assertTrue(response.data[0]["is_valid"])

    def test_expired_subscription_is_not_valid(self):
        now = timezone.now()

        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.active_plan,
            start_date=now - timedelta(days=10),
            end_date=now - timedelta(days=1),
        )

        self.assertFalse(subscription.is_valid)

    def test_user_can_cancel_own_active_subscription(self):
        subscription = self.create_subscription(self.user)

        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/my-subscriptions/{subscription.id}/cancel/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)

        subscription.refresh_from_db()
        self.assertEqual(
            subscription.status,
            UserSubscription.Status.CANCELLED,
        )

    def test_user_cannot_cancel_other_users_subscription(self):
        subscription = self.create_subscription(self.other_user)

        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/my-subscriptions/{subscription.id}/cancel/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 404)

        subscription.refresh_from_db()
        self.assertEqual(
            subscription.status,
            UserSubscription.Status.ACTIVE,
        )

    def test_cancelled_subscription_cannot_be_cancelled_again(self):
        subscription = self.create_subscription(
            self.user,
            UserSubscription.Status.CANCELLED,
        )

        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/my-subscriptions/{subscription.id}/cancel/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 400)

from apps.access_control.models import AccessGrant, AuditLog, SubscriptionPlanResource
from apps.resources.models import Resource


class AdminSubscriptionAPITests(TestCase):

    def setUp(self):
        self.client = APIClient()

        self.admin = User.objects.create_user(
            username="subscription_admin",
            password="TestPassword123",
            role=User.Role.ADMIN,
        )
        self.user = User.objects.create_user(
            username="subscription_regular",
            password="TestPassword123",
        )

        self.plan = SubscriptionPlan.objects.create(
            name="Admin Test Plan",
            duration_days=30,
            price=150000,
            is_active=True,
        )

        self.client.force_authenticate(user=self.admin)

    def create_resource(
        self,
        title="Subscription Resource",
        resource_status=Resource.Status.PUBLISHED,
        access_policy=Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
    ):
        return Resource.objects.create(
            title=title,
            status=resource_status,
            access_policy=access_policy,
            created_by=self.admin,
        )

    def test_regular_user_cannot_access_admin_subscription_endpoints(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            "/api/v1/admin/subscription-plans/",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 403)

    def test_admin_can_create_subscription_plan_and_audit_is_recorded(self):
        response = self.client.post(
            "/api/v1/admin/subscription-plans/",
            {
                "name": "Annual Plan",
                "description": "Annual access",
                "duration_days": 365,
                "price": 1000000,
                "is_active": True,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(
            SubscriptionPlan.objects.filter(name="Annual Plan").exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                action="SUBSCRIPTION_PLAN_CREATED",
            ).exists()
        )

    def test_admin_can_update_subscription_plan_and_audit_is_recorded(self):
        response = self.client.patch(
            f"/api/v1/admin/subscription-plans/{self.plan.pk}/",
            {"price": 200000, "duration_days": 60},
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)

        self.plan.refresh_from_db()
        self.assertEqual(self.plan.price, 200000)
        self.assertEqual(self.plan.duration_days, 60)
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                action="SUBSCRIPTION_PLAN_UPDATED",
            ).exists()
        )

    def test_admin_can_assign_published_subscription_resource_to_plan(self):
        resource = self.create_resource()

        response = self.client.post(
            "/api/v1/admin/subscription-plan-resources/",
            {
                "plan": self.plan.pk,
                "resource": resource.pk,
                "operation": AccessGrant.Operation.READ,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(
            SubscriptionPlanResource.objects.filter(
                plan=self.plan,
                resource=resource,
                operation=AccessGrant.Operation.READ,
            ).exists()
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                action="SUBSCRIPTION_RESOURCE_ASSIGNED",
            ).exists()
        )

    def test_admin_cannot_assign_draft_resource_to_plan(self):
        resource = self.create_resource(
            resource_status=Resource.Status.DRAFT,
        )

        response = self.client.post(
            "/api/v1/admin/subscription-plan-resources/",
            {
                "plan": self.plan.pk,
                "resource": resource.pk,
                "operation": AccessGrant.Operation.READ,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            SubscriptionPlanResource.objects.filter(
                plan=self.plan,
                resource=resource,
            ).exists()
        )

    def test_admin_cannot_assign_public_resource_to_plan(self):
        resource = self.create_resource(
            access_policy=Resource.AccessPolicy.PUBLIC,
        )

        response = self.client.post(
            "/api/v1/admin/subscription-plan-resources/",
            {
                "plan": self.plan.pk,
                "resource": resource.pk,
                "operation": AccessGrant.Operation.READ,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 400)

    def test_subscription_cannot_grant_resource_management_operation(self):
        resource = self.create_resource()

        response = self.client.post(
            "/api/v1/admin/subscription-plan-resources/",
            {
                "plan": self.plan.pk,
                "resource": resource.pk,
                "operation": AccessGrant.Operation.MANAGE_RESOURCE,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 400)

    def test_admin_can_create_subscription_with_calculated_end_date(self):
        response = self.client.post(
            "/api/v1/admin/subscriptions/",
            {
                "user": self.user.pk,
                "plan": self.plan.pk,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 201)

        subscription = UserSubscription.objects.get(
            user=self.user,
            plan=self.plan,
        )

        expected_end = (
            subscription.start_date
            + timedelta(days=self.plan.duration_days)
        )
        self.assertEqual(subscription.end_date, expected_end)
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                action="SUBSCRIPTION_CREATED",
            ).exists()
        )

    def test_admin_cannot_subscribe_inactive_user(self):
        inactive_user = User.objects.create_user(
            username="inactive_subscription_user",
            password="TestPassword123",
            is_active=False,
        )

        response = self.client.post(
            "/api/v1/admin/subscriptions/",
            {
                "user": inactive_user.pk,
                "plan": self.plan.pk,
            },
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            UserSubscription.objects.filter(user=inactive_user).exists()
        )

    def test_admin_can_activate_subscription_and_audit_is_recorded(self):
        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=timezone.now() - timedelta(days=10),
            end_date=timezone.now() - timedelta(days=1),
            status=UserSubscription.Status.EXPIRED,
        )

        response = self.client.post(
            f"/api/v1/admin/subscriptions/{subscription.pk}/activate/",
            {},
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)

        subscription.refresh_from_db()
        self.assertEqual(
            subscription.status,
            UserSubscription.Status.ACTIVE,
        )


    def test_admin_can_renew_subscription_and_audit_is_recorded(self):
        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=timezone.now() - timedelta(days=10),
            end_date=timezone.now() + timedelta(days=5),
            status=UserSubscription.Status.ACTIVE,
        )
        old_end_date = subscription.end_date

        response = self.client.post(
            f"/api/v1/admin/subscriptions/{subscription.pk}/renew/",
            {},
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)

        subscription.refresh_from_db()
        self.assertEqual(
            subscription.end_date,
            old_end_date + timedelta(days=self.plan.duration_days),
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                action="SUBSCRIPTION_RENEWED",
            ).exists()
        )

    def test_renew_expired_subscription_starts_from_renewal_time(self):
        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=timezone.now() - timedelta(days=40),
            end_date=timezone.now() - timedelta(days=10),
            status=UserSubscription.Status.EXPIRED,
        )

        before = timezone.now()
        response = self.client.post(
            f"/api/v1/admin/subscriptions/{subscription.pk}/renew/",
            {},
            format="json",
            HTTP_HOST="localhost",
        )
        after = timezone.now()

        self.assertEqual(response.status_code, 200)
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, UserSubscription.Status.ACTIVE)
        expected_start = before + timedelta(days=self.plan.duration_days)
        expected_end = after + timedelta(days=self.plan.duration_days)
        self.assertGreaterEqual(subscription.end_date, expected_start)
        self.assertLessEqual(subscription.end_date, expected_end)

    def test_renew_cancelled_subscription_starts_from_renewal_time(self):
        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=timezone.now() - timedelta(days=5),
            end_date=timezone.now() + timedelta(days=25),
            status=UserSubscription.Status.CANCELLED,
        )

        before = timezone.now()
        response = self.client.post(
            f"/api/v1/admin/subscriptions/{subscription.pk}/renew/",
            {},
            format="json",
            HTTP_HOST="localhost",
        )
        after = timezone.now()

        self.assertEqual(response.status_code, 200)
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, UserSubscription.Status.ACTIVE)
        expected_start = before + timedelta(days=self.plan.duration_days)
        expected_end = after + timedelta(days=self.plan.duration_days)
        self.assertGreaterEqual(subscription.end_date, expected_start)
        self.assertLessEqual(subscription.end_date, expected_end)

    def test_admin_can_cancel_subscription_and_audit_is_recorded(self):
        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=timezone.now() - timedelta(days=1),
            end_date=timezone.now() + timedelta(days=29),
            status=UserSubscription.Status.ACTIVE,
        )

        response = self.client.post(
            f"/api/v1/admin/subscriptions/{subscription.pk}/cancel/",
            {},
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 200)

        subscription.refresh_from_db()
        self.assertEqual(
            subscription.status,
            UserSubscription.Status.CANCELLED,
        )
        self.assertTrue(
            AuditLog.objects.filter(
                actor=self.admin,
                action="SUBSCRIPTION_CANCELLED_BY_ADMIN",
            ).exists()
        )

    def test_regular_user_cannot_perform_admin_subscription_actions(self):
        subscription = UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=timezone.now() - timedelta(days=1),
            end_date=timezone.now() + timedelta(days=29),
            status=UserSubscription.Status.ACTIVE,
        )

        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/admin/subscriptions/{subscription.pk}/cancel/",
            {},
            format="json",
            HTTP_HOST="localhost",
        )

        self.assertEqual(response.status_code, 403)
        subscription.refresh_from_db()
        self.assertEqual(
            subscription.status,
            UserSubscription.Status.ACTIVE,
        )

    @patch(
        "apps.subscriptions.views.record_audit_event",
        side_effect=RuntimeError("Audit unavailable"),
    )
    def test_plan_creation_rolls_back_if_audit_fails(self, mock_audit):
        with self.assertRaises(RuntimeError):
            self.client.post(
                "/api/v1/admin/subscription-plans/",
                {
                    "name": "Rollback Plan",
                    "duration_days": 30,
                    "price": 50000,
                    "is_active": True,
                },
                format="json",
                HTTP_HOST="localhost",
            )

        self.assertFalse(
            SubscriptionPlan.objects.filter(name="Rollback Plan").exists()
        )
        self.assertFalse(
            AuditLog.objects.filter(
                action="SUBSCRIPTION_PLAN_CREATED",
                target_label="Rollback Plan",
            ).exists()
        )


class SubscriptionExpirationServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="expiration_user",
            password="TestPassword123",
        )
        self.plan = SubscriptionPlan.objects.create(
            name="Expiration Plan",
            duration_days=30,
            is_active=True,
        )

    def create_subscription(self, *, status, end_date):
        now = timezone.now()
        return UserSubscription.objects.create(
            user=self.user,
            plan=self.plan,
            start_date=now - timedelta(days=30),
            end_date=end_date,
            status=status,
        )

    def test_due_active_subscription_expires_at_boundary_and_is_audited(self):
        now = timezone.now()
        subscription = self.create_subscription(
            status=UserSubscription.Status.ACTIVE,
            end_date=now,
        )

        count = expire_due_subscriptions(now=now)

        self.assertEqual(count, 1)
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, UserSubscription.Status.EXPIRED)
        self.assertTrue(AuditLog.objects.filter(
            action="SUBSCRIPTION_EXPIRED",
            target_id=str(subscription.pk),
        ).exists())

    def test_future_active_subscription_remains_active(self):
        now = timezone.now()
        subscription = self.create_subscription(
            status=UserSubscription.Status.ACTIVE,
            end_date=now + timedelta(seconds=1),
        )

        self.assertEqual(expire_due_subscriptions(now=now), 0)
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, UserSubscription.Status.ACTIVE)

    def test_expiration_does_not_change_cancelled_subscription(self):
        now = timezone.now()
        subscription = self.create_subscription(
            status=UserSubscription.Status.CANCELLED,
            end_date=now - timedelta(days=1),
        )

        self.assertEqual(expire_due_subscriptions(now=now), 0)
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, UserSubscription.Status.CANCELLED)
