import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.db import close_old_connections
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient
import json

from apps.identity.models import User
from apps.resources.models import Resource, ResourceFile
from apps.resources.services import (
    publish_resource,
    replace_resource_file,
)
from apps.subscriptions.models import SubscriptionPlan, UserSubscription


class PostgreSQLConcurrencyAcceptanceTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        if not hasattr(self, "databases") or "default" not in self.databases:
            self.databases = {"default"}

    def assert_postgres(self):
        from django.db import connection

        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL concurrency test requires PostgreSQL.")

    def test_concurrent_publication_only_one_transition_succeeds(self):
        self.assert_postgres()
        librarian = User.objects.create_user(
            username="concurrent_librarian",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )
        resource = Resource.objects.create(
            title="Concurrent Publication",
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=librarian,
            status=Resource.Status.DRAFT,
        )
        uploaded = type("Uploaded", (), {"name": "sample.pdf", "size": 4})()
        ResourceFile.objects.create(
            resource=resource,
            file="resources/concurrent.pdf",
            file_type=ResourceFile.FileType.PDF,
            size_bytes=4,
            sha256="a" * 64,
            version=1,
            is_active=True,
            uploaded_by=librarian,
        )
        barrier = Barrier(2)

        def publish():
            close_old_connections()
            barrier.wait()
            try:
                with patch(
                    "apps.resources.services.validate_resource_for_publication",
                    return_value=None,
                ):
                    result = publish_resource(
                        resource_id=resource.pk,
                        user=librarian,
                        expected_updated_at=resource.updated_at,
                    )
                return ("success", result.pk)
            except Exception as exc:
                return ("failure", exc.__class__.__name__)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: publish(), range(2)))

        resource.refresh_from_db()
        self.assertEqual(resource.status, Resource.Status.PUBLISHED)
        self.assertEqual(
            sum(outcome[0] == "success" for outcome in outcomes),
            1,
        )

    def test_concurrent_subscription_renewal_has_no_lost_update(self):
        self.assert_postgres()
        admin = User.objects.create_user(
            username="renew_admin",
            password="TestPassword123",
            role=User.Role.ADMIN,
        )
        user = User.objects.create_user(
            username="renew_user",
            password="TestPassword123",
        )
        plan = SubscriptionPlan.objects.create(
            name="Concurrent Plan",
            duration_days=30,
            is_active=True,
        )
        now = timezone.now()
        subscription = UserSubscription.objects.create(
            user=user,
            plan=plan,
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=30),
            status=UserSubscription.Status.ACTIVE,
        )
        old_end = subscription.end_date
        barrier = Barrier(2)

        def renew():
            close_old_connections()
            barrier.wait()
            client = APIClient()
            client.force_authenticate(admin)
            response = client.post(
                f"/api/v1/admin/subscriptions/{subscription.pk}/renew/",
                {},
                format="json",
                HTTP_HOST="localhost",
            )
            close_old_connections()
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: renew(), range(2)))

        subscription.refresh_from_db()
        self.assertEqual(set(statuses), {200})
        self.assertEqual(
            subscription.end_date,
            old_end + timedelta(days=2 * plan.duration_days),
        )

    def test_concurrent_file_replacement_leaves_one_active_file(self):
        self.assert_postgres()
        librarian = User.objects.create_user(
            username="replace_librarian",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )
        resource = Resource.objects.create(
            title="Concurrent Replacement",
            status=Resource.Status.DRAFT,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=librarian,
        )
        barrier = Barrier(2)

        def replace(content):
            close_old_connections()
            from django.core.files.uploadedfile import SimpleUploadedFile

            uploaded = SimpleUploadedFile(
                f"replacement-{content}.pdf",
                content.encode(),
                content_type="application/pdf",
            )
            barrier.wait()
            try:
                with patch(
                    "apps.resources.services.validate_resource_file",
                    return_value=ResourceFile.FileType.PDF,
                ), patch(
                    "apps.resources.services.sha256",
                    side_effect=lambda file: hashlib.sha256(file.read()).hexdigest(),
                ):
                    replace_resource_file(
                        resource_id=resource.pk,
                        user=librarian,
                        uploaded_file=uploaded,
                    )
                return "success"
            except Exception as exc:
                return exc.__class__.__name__
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda index: replace(str(index)), range(2)))

        active_count = ResourceFile.objects.filter(
            resource=resource,
            is_active=True,
        ).count()
        self.assertEqual(active_count, 1)
        self.assertIn("success", outcomes)

    def test_concurrent_duplicate_registration_creates_one_resource(self):
        self.assert_postgres()
        librarian = User.objects.create_user(
            username="duplicate_librarian",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )
        barrier = Barrier(2)

        def register(name):
            close_old_connections()
            from django.core.files.uploadedfile import SimpleUploadedFile

            uploaded = SimpleUploadedFile(
                name,
                b"identical duplicate content",
                content_type="application/pdf",
            )
            barrier.wait()
            try:
                with patch(
                    "apps.resources.services.validate_resource_file",
                    return_value=ResourceFile.FileType.PDF,
                ), patch(
                    "apps.resources.services.sha256",
                    return_value="d" * 64,
                ):
                    from apps.resources.services import register_resource

                    register_resource(
                        user=librarian,
                        resource_data={
                            "title": f"Duplicate {name}",
                            "access_policy": Resource.AccessPolicy.PUBLIC,
                        },
                        uploaded_file=uploaded,
                    )
                return "success"
            except Exception as exc:
                return exc.__class__.__name__
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(
                    lambda name: register(name),
                    ("first.pdf", "second.pdf"),
                )
            )

        self.assertEqual(
            sum(outcome == "success" for outcome in outcomes),
            1,
        )
        self.assertEqual(
            ResourceFile.objects.filter(sha256="d" * 64).count(),
            1,
        )

    def test_concurrent_bulk_duplicate_requests_create_one_resource(self):
        self.assert_postgres()
        librarian = User.objects.create_user(
            username="bulk_duplicate_librarian",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )
        barrier = Barrier(2)

        def submit():
            close_old_connections()
            from django.core.files.uploadedfile import SimpleUploadedFile

            uploaded = SimpleUploadedFile(
                "bulk-repeat.pdf",
                b"bulk identical content",
                content_type="application/pdf",
            )
            client = APIClient()
            client.force_authenticate(librarian)
            barrier.wait()
            with patch(
                "apps.resources.services.validate_resource_file",
                return_value=ResourceFile.FileType.PDF,
            ), patch(
                "apps.resources.services.sha256",
                return_value="b" * 64,
            ):
                response = client.post(
                    "/api/v1/resources/bulk/",
                    {
                        "items": json.dumps([
                            {
                                "title": "Bulk Duplicate",
                                "access_policy": Resource.AccessPolicy.PUBLIC,
                                "file_key": "bulk_file",
                            }
                        ]),
                        "bulk_file": uploaded,
                    },
                    format="multipart",
                    HTTP_HOST="localhost",
                )
            close_old_connections()
            return response.status_code, response.data["results"][0]["success"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: submit(), range(2)))

        self.assertEqual(set(status for status, _ in outcomes), {200})
        self.assertEqual(
            sum(success for _, success in outcomes),
            1,
        )
        self.assertEqual(
            ResourceFile.objects.filter(sha256="b" * 64).count(),
            1,
        )
