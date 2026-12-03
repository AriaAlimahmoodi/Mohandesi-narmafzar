import hashlib
import os
import io
import json
import re
import tempfile
import uuid
import zipfile
from datetime import timedelta
from django.utils import timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers
from rest_framework.test import APIClient
from rest_framework.test import APIRequestFactory
from apps.resources.serializers import ResourceSerializer
from apps.ai_search.models import ResourceChunk
from apps.document_processing.models import OCRJob

from apps.access_control.models import (
    AuditLog,
    AccessGrant,
    AccessGroup,
    AccessGroupMembership,
    SubscriptionPlanCollection,
)
from apps.resources.models import (
    Category,
    Collection,
    Resource,
    ResourceActivity,
    ResourceFile,
    Tag,
)
from apps.subscriptions.models import SubscriptionPlan, UserSubscription

from apps.resources.validators import (
    sha256,
    validate_resource_file,
)


User = get_user_model()


@override_settings(SECURE_SSL_REDIRECT=False)
class ResourceAccessTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.admin = User.objects.create_user(
            username="admin",
            password="password123",
            role=User.Role.ADMIN,
            is_active=True,
        )

        self.user = User.objects.create_user(
            username="user",
            password="password123",
            role=User.Role.USER,
            is_active=True,
        )

        self.resource = Resource.objects.create(
            title="Test Resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.REGISTERED_ONLY,
            created_by=self.admin,
        )

        self.resource_file = ResourceFile.objects.create(
            resource=self.resource,
            file=ContentFile(b"test file content", name="test.pdf"),
            file_type=ResourceFile.FileType.PDF,
            size_bytes=17,
            sha256="a" * 64,
            version=1,
            is_active=True,
        )

    def test_user_without_download_permission_gets_404(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/download/"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            ResourceActivity.objects.filter(
                event_type=ResourceActivity.EventType.DOWNLOAD
            ).count(),
            0,
        )

    def test_user_with_download_grant_can_download(self):
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.DOWNLOAD,
            created_by=self.admin,
        )

        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/download/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        activity = ResourceActivity.objects.get(
            event_type=ResourceActivity.EventType.DOWNLOAD
        )
        self.assertEqual(activity.resource, self.resource)
        self.assertEqual(activity.user, self.user)

    def test_super_admin_can_download(self):
        super_admin = User.objects.create_superuser(
            username="superadmin",
            password="password123",
            email="super@example.com",
        )

        self.client.force_authenticate(user=super_admin)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/download/"
        )

        self.assertEqual(response.status_code, 200)
        activity = ResourceActivity.objects.get(
            event_type=ResourceActivity.EventType.DOWNLOAD
        )
        self.assertEqual(activity.resource, self.resource)
        self.assertEqual(activity.user, super_admin)

    def test_successful_resource_detail_view_is_tracked(self):
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.VIEW_METADATA,
            created_by=self.admin,
        )
        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/"
        )

        self.assertEqual(response.status_code, 200)
        activity = ResourceActivity.objects.get(
            event_type=ResourceActivity.EventType.VIEW
        )
        self.assertEqual(activity.resource, self.resource)
        self.assertEqual(activity.user, self.user)


    def test_user_without_read_permission_gets_404(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            ResourceActivity.objects.filter(
                event_type=ResourceActivity.EventType.READ
            ).count(),
            0,
        )

    def test_user_with_read_grant_can_read_inline(self):
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.READ,
            created_by=self.admin,
        )

        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("inline", response["Content-Disposition"])
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

        activity = ResourceActivity.objects.get(
            event_type=ResourceActivity.EventType.READ
        )
        self.assertEqual(activity.resource, self.resource)
        self.assertEqual(activity.user, self.user)

    def test_read_supports_single_byte_range(self):
        AccessGrant.objects.create(user=self.user, resource=self.resource, operation=AccessGrant.Operation.READ, created_by=self.admin)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/", HTTP_RANGE="bytes=0-3")
        body = b"".join(response.streaming_content)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(body, b"test")
        self.assertEqual(response["Content-Range"], "bytes 0-3/17")
        self.assertEqual(response["Content-Length"], "4")
        self.assertEqual(response["Accept-Ranges"], "bytes")

    def test_read_supports_suffix_range(self):
        AccessGrant.objects.create(user=self.user, resource=self.resource, operation=AccessGrant.Operation.READ, created_by=self.admin)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/", HTTP_RANGE="bytes=-4")
        body = b"".join(response.streaming_content)
        self.assertEqual(response.status_code, 206)
        self.assertEqual(body, b"tent")
        self.assertEqual(response["Content-Range"], "bytes 13-16/17")

    def test_read_unsatisfiable_range_returns_416(self):
        AccessGrant.objects.create(user=self.user, resource=self.resource, operation=AccessGrant.Operation.READ, created_by=self.admin)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/", HTTP_RANGE="bytes=99-100")
        self.assertEqual(response.status_code, 416)
        self.assertEqual(response["Content-Range"], "bytes */17")

    def test_read_ignores_multiple_ranges(self):
        AccessGrant.objects.create(user=self.user, resource=self.resource, operation=AccessGrant.Operation.READ, created_by=self.admin)
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/", HTTP_RANGE="bytes=0-2,4-5")
        body = b"".join(response.streaming_content)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body, b"test file content")
    def test_read_permission_does_not_allow_download(self):
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.READ,
            created_by=self.admin,
        )
        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/download/"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            ResourceActivity.objects.filter(
                event_type=ResourceActivity.EventType.DOWNLOAD
            ).count(),
            0,
        )

    def test_download_permission_does_not_allow_read(self):
        AccessGrant.objects.create(
            user=self.user,
            resource=self.resource,
            operation=AccessGrant.Operation.DOWNLOAD,
            created_by=self.admin,
        )
        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/resources/{self.resource.id}/files/{self.resource_file.id}/read/"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            ResourceActivity.objects.filter(
                event_type=ResourceActivity.EventType.READ
            ).count(),
            0,
        )

    def test_resource_update_with_current_version_succeeds(self):
        self.client.force_authenticate(user=self.admin)
        expected_version = self.resource.updated_at.isoformat()

        response = self.client.patch(
            f"/api/v1/resources/{self.resource.id}/",
            {
                "title": "Updated Resource Title",
                "expected_updated_at": expected_version,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.resource.refresh_from_db()
        self.assertEqual(self.resource.title, "Updated Resource Title")
        self.assertNotEqual(
            self.resource.updated_at.isoformat(),
            expected_version,
        )

    def test_resource_update_with_stale_version_returns_conflict(self):
        self.client.force_authenticate(user=self.admin)
        stale_version = self.resource.updated_at.isoformat()

        first_response = self.client.patch(
            f"/api/v1/resources/{self.resource.id}/",
            {
                "title": "First Update",
                "expected_updated_at": stale_version,
            },
            format="json",
        )
        self.assertEqual(first_response.status_code, 200)

        second_response = self.client.patch(
            f"/api/v1/resources/{self.resource.id}/",
            {
                "title": "Stale Update",
                "expected_updated_at": stale_version,
            },
            format="json",
        )

        self.assertEqual(second_response.status_code, 409)
        self.resource.refresh_from_db()
        self.assertEqual(self.resource.title, "First Update")
        self.assertIn("current_updated_at", second_response.data)

    def test_resource_update_without_version_returns_validation_error(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.patch(
            f"/api/v1/resources/{self.resource.id}/",
            {"title": "Update Without Version"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("expected_updated_at", response.data)
        self.resource.refresh_from_db()
        self.assertEqual(self.resource.title, "Test Resource")


class ResourceLifecycleTests(TestCase):
    def setUp(self):
        self.temp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_media.cleanup)
        self.media_settings = override_settings(MEDIA_ROOT=self.temp_media.name)
        self.media_settings.enable()
        self.addCleanup(self.media_settings.disable)
        self.client = APIClient()
        self.librarian = User.objects.create_user(
            username="lifecycle_librarian",
            password="password123",
            role=User.Role.LIBRARIAN,
        )
        self.user = User.objects.create_user(
            username="lifecycle_user",
            password="password123",
            role=User.Role.USER,
        )

    def create_resource(self, *, status=Resource.Status.DRAFT, user=None):
        return Resource.objects.create(
            title="Lifecycle resource",
            status=status,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=user or self.librarian,
        )

    def add_valid_pdf(self, resource):
        content = b"%PDF-1.7\nvalidated publication file"
        return ResourceFile.objects.create(
            resource=resource,
            file=ContentFile(content, name="publishable.pdf"),
            file_type=ResourceFile.FileType.PDF,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            version=1,
            is_active=True,
            uploaded_by=self.librarian,
        )

    def test_librarian_can_create_fileless_draft(self):
        self.client.force_authenticate(user=self.librarian)
        response = self.client.post(
            "/api/v1/resources/",
            {
                "title": "Incomplete draft",
                "language": "fa",
                "access_policy": Resource.AccessPolicy.PUBLIC,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        resource = Resource.objects.get(pk=response.data["id"])
        self.assertEqual(resource.status, Resource.Status.DRAFT)
        self.assertFalse(resource.files.exists())

    def test_fileless_draft_cannot_be_published(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/resources/{resource.pk}/publish/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        resource.refresh_from_db()
        self.assertEqual(resource.status, Resource.Status.DRAFT)

    def test_librarian_can_list_and_retrieve_owned_draft(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.librarian)

        list_response = self.client.get("/api/v1/resources/")
        detail_response = self.client.get(
            f"/api/v1/resources/{resource.pk}/"
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertIn(resource.pk, [item["id"] for item in list_response.data])
        self.assertEqual(detail_response.status_code, 200)

    def test_regular_user_does_not_see_or_retrieve_draft(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.user)

        list_response = self.client.get("/api/v1/resources/")
        detail_response = self.client.get(
            f"/api/v1/resources/{resource.pk}/"
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertNotIn(resource.pk, [item["id"] for item in list_response.data])
        self.assertEqual(detail_response.status_code, 404)

    def test_generic_update_cannot_change_resource_status(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.librarian)

        response = self.client.patch(
            f"/api/v1/resources/{resource.pk}/",
            {
                "status": Resource.Status.PUBLISHED,
                "expected_updated_at": resource.updated_at.isoformat(),
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("status", response.data)
        resource.refresh_from_db()
        self.assertEqual(resource.status, Resource.Status.DRAFT)

        create_response = self.client.post(
            "/api/v1/resources/",
            {
                "title": "Unsafe published create",
                "status": Resource.Status.PUBLISHED,
                "access_policy": Resource.AccessPolicy.PUBLIC,
                "file": SimpleUploadedFile(
                    "unsafe.pdf", b"%PDF-1.7\nunsafe create"
                ),
            },
            format="multipart",
        )
        self.assertEqual(create_response.status_code, 400)
        self.assertIn("status", create_response.data)

    def test_publish_requires_valid_policy_and_active_file(self):
        resource = self.create_resource()
        resource.access_policy = None
        resource.save(update_fields=["access_policy"])
        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/resources/{resource.pk}/publish/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data)
        self.assertIn("access_policy", response.data)
        resource.refresh_from_db()
        self.assertEqual(resource.status, Resource.Status.DRAFT)

    def test_publish_archive_are_audited_and_archive_is_idempotent(self):
        resource = self.create_resource()
        self.add_valid_pdf(resource)
        self.client.force_authenticate(user=self.librarian)

        publish_response = self.client.post(
            f"/api/v1/resources/{resource.pk}/publish/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )

        self.assertEqual(publish_response.status_code, 200)
        resource.refresh_from_db()
        self.assertEqual(resource.status, Resource.Status.PUBLISHED)
        self.assertTrue(AuditLog.objects.filter(
            action="RESOURCE_PUBLISHED", target_id=str(resource.pk)
        ).exists())

        archive_response = self.client.post(
            f"/api/v1/resources/{resource.pk}/archive/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )
        self.assertEqual(archive_response.status_code, 200)
        resource.refresh_from_db()
        self.assertEqual(resource.status, Resource.Status.ARCHIVED)
        archive_audits = AuditLog.objects.filter(
            action="RESOURCE_ARCHIVED", target_id=str(resource.pk)
        ).count()

        repeated_response = self.client.post(
            f"/api/v1/resources/{resource.pk}/archive/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )
        self.assertEqual(repeated_response.status_code, 200)
        self.assertEqual(
            AuditLog.objects.filter(
                action="RESOURCE_ARCHIVED", target_id=str(resource.pk)
            ).count(),
            archive_audits,
        )

    def test_only_librarian_can_archive_or_publish(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/resources/{resource.pk}/publish/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )

        self.assertEqual(response.status_code, 403)

    @patch("apps.ai_search.services.vector_store.QdrantService.delete_resource_points")
    def test_super_admin_delete_cleans_related_data_and_audits(self, delete_points):
        admin = User.objects.create_user(
            username="delete_admin",
            password="password123",
            role=User.Role.ADMIN,
        )
        resource = self.create_resource()
        resource_file = ResourceFile.objects.create(
            resource=resource,
            file=ContentFile(b"stored file", name="to-delete.pdf"),
            file_type=ResourceFile.FileType.PDF,
            size_bytes=10,
            sha256=hashlib.sha256(b"stored file").hexdigest(),
            version=1,
            is_active=True,
        )
        job = OCRJob.objects.create(
            resource_file=resource_file,
            status=OCRJob.Status.COMPLETED,
            extracted_text="Indexed text",
            created_by=self.librarian,
        )
        chunk = ResourceChunk.objects.create(
            resource_file=resource_file,
            ocr_job=job,
            page_number=1,
            chunk_index=0,
            content="Indexed text",
            qdrant_point_id=uuid.uuid4(),
        )
        stored_name = resource_file.file.name
        storage = resource_file.file.storage
        self.assertTrue(storage.exists(stored_name))
        self.client.force_authenticate(user=admin)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(
                f"/api/v1/resources/{resource.pk}/"
            )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Resource.objects.filter(pk=resource.pk).exists())
        self.assertFalse(ResourceFile.objects.filter(pk=resource_file.pk).exists())
        self.assertFalse(OCRJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(ResourceChunk.objects.filter(pk=chunk.pk).exists())
        self.assertFalse(storage.exists(stored_name))
        delete_points.assert_called_once_with(resource_file.pk)
        audit = AuditLog.objects.get(
            action="RESOURCE_DELETED", target_id=str(resource.pk)
        )
        self.assertEqual(audit.details["file_ids"], [resource_file.pk])

    @skipUnless(
        os.getenv("RUN_QDRANT_INTEGRATION_TESTS") == "1",
        "Set RUN_QDRANT_INTEGRATION_TESTS=1 to run the real Qdrant integration test.",
    )
    def test_resource_delete_removes_real_qdrant_points(self):
        import apps.ai_search.services.vector_store as vector_store_module

        admin = User.objects.create_user(
            username="qdrant_delete_admin",
            password="password123",
            role=User.Role.ADMIN,
        )

        resource = self.create_resource()
        resource_file = self.add_valid_pdf(resource)

        test_collection = f"resource_chunks_test_{uuid.uuid4().hex}"
        vector_store = vector_store_module.QdrantService()
        collection_created = False

        point_id = uuid.uuid4()
        point_filter = vector_store_module.models.Filter(
            must=[
                vector_store_module.models.FieldCondition(
                    key="resource_file_id",
                    match=vector_store_module.models.MatchValue(
                        value=resource_file.pk
                    ),
                )
            ]
        )

        try:
            with patch(
                "apps.ai_search.services.vector_store.COLLECTION_NAME",
                test_collection,
            ):
                vector_store.ensure_collection()
                collection_created = True

                vector_store.upsert_point(
                    point_id,
                    [0.01] * 1024,
                    {
                        "resource_file_id": resource_file.pk,
                        "resource_id": resource.pk,
                        "test_marker": "sprint2_qdrant_cleanup",
                    },
                )

                before = vector_store.client.scroll(
                    collection_name=test_collection,
                    scroll_filter=point_filter,
                    limit=10,
                    with_payload=True,
                )[0]

                self.assertTrue(
                    any(str(point.id) == str(point_id) for point in before)
                )

                self.client.force_authenticate(user=admin)

                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.delete(
                        f"/api/v1/resources/{resource.pk}/"
                    )

                self.assertEqual(response.status_code, 204)

                after = vector_store.client.scroll(
                    collection_name=test_collection,
                    scroll_filter=point_filter,
                    limit=10,
                    with_payload=True,
                )[0]

                self.assertFalse(
                    any(str(point.id) == str(point_id) for point in after)
                )

                self.assertFalse(
                    ResourceFile.objects.filter(pk=resource_file.pk).exists()
                )

        finally:
            if collection_created:
                vector_store.client.delete_collection(
                    collection_name=test_collection
                )


    def test_librarian_cannot_access_another_librarians_draft(self):
        other_librarian = User.objects.create_user(
            username="another_lifecycle_librarian",
            password="password123",
            role=User.Role.LIBRARIAN,
        )
        resource = self.create_resource()
        self.client.force_authenticate(user=other_librarian)

        list_response = self.client.get("/api/v1/resources/")
        detail_response = self.client.get(
            f"/api/v1/resources/{resource.pk}/"
        )
        update_response = self.client.patch(
            f"/api/v1/resources/{resource.pk}/",
            {
                "title": "Unauthorized update",
                "expected_updated_at": resource.updated_at.isoformat(),
            },
            format="json",
        )
        publish_response = self.client.post(
            f"/api/v1/resources/{resource.pk}/publish/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )
        archive_response = self.client.post(
            f"/api/v1/resources/{resource.pk}/archive/",
            {"expected_updated_at": resource.updated_at.isoformat()},
            format="json",
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertNotIn(
            resource.pk, [item["id"] for item in list_response.data]
        )
        self.assertEqual(detail_response.status_code, 404)
        self.assertEqual(update_response.status_code, 404)
        self.assertEqual(publish_response.status_code, 404)
        self.assertEqual(archive_response.status_code, 404)

        resource.refresh_from_db()
        self.assertEqual(resource.title, "Lifecycle resource")
        self.assertEqual(resource.status, Resource.Status.DRAFT)

    def test_librarian_can_manage_another_librarians_resource_with_valid_grant(self):
        other_librarian = User.objects.create_user(
            username="granted_lifecycle_librarian",
            password="password123",
            role=User.Role.LIBRARIAN,
        )
        resource = self.create_resource(
            user=self.librarian,
        )
        AccessGrant.objects.create(
            user=other_librarian,
            resource=resource,
            operation=AccessGrant.Operation.MANAGE_RESOURCE,
            created_by=self.librarian,
        )
        self.client.force_authenticate(user=other_librarian)

        list_response = self.client.get("/api/v1/resources/")
        detail_response = self.client.get(
            f"/api/v1/resources/{resource.pk}/"
        )
        update_response = self.client.patch(
            f"/api/v1/resources/{resource.pk}/",
            {
                "title": "Updated by granted librarian",
                "expected_updated_at": resource.updated_at.isoformat(),
            },
            format="json",
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertIn(
            resource.pk, [item["id"] for item in list_response.data]
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(update_response.status_code, 200)

        resource.refresh_from_db()
        self.assertEqual(resource.title, "Updated by granted librarian")

    def test_expired_manage_grant_does_not_expose_another_librarians_draft(self):
        other_librarian = User.objects.create_user(
            username="expired_grant_librarian",
            password="password123",
            role=User.Role.LIBRARIAN,
        )
        resource = self.create_resource(
            user=self.librarian,
        )
        AccessGrant.objects.create(
            user=other_librarian,
            resource=resource,
            operation=AccessGrant.Operation.MANAGE_RESOURCE,
            valid_until=timezone.now() - timedelta(seconds=1),
            created_by=self.librarian,
        )
        self.client.force_authenticate(user=other_librarian)

        list_response = self.client.get("/api/v1/resources/")
        detail_response = self.client.get(
            f"/api/v1/resources/{resource.pk}/"
        )

        self.assertEqual(list_response.status_code, 200)
        self.assertNotIn(
            resource.pk, [item["id"] for item in list_response.data]
        )
        self.assertEqual(detail_response.status_code, 404)

    def test_public_metadata_does_not_grant_management_to_another_librarian(self):
        other_librarian = User.objects.create_user(
            username="public_resource_librarian",
            password="password123",
            role=User.Role.LIBRARIAN,
        )
        resource = self.create_resource(
            status=Resource.Status.PUBLISHED,
            user=self.librarian,
        )
        self.client.force_authenticate(user=other_librarian)

        detail_response = self.client.get(
            f"/api/v1/resources/{resource.pk}/"
        )
        update_response = self.client.patch(
            f"/api/v1/resources/{resource.pk}/",
            {
                "title": "Unauthorized public resource update",
                "expected_updated_at": resource.updated_at.isoformat(),
            },
            format="json",
        )

        self.assertEqual(detail_response.status_code, 200)
        self.assertEqual(update_response.status_code, 403)

        resource.refresh_from_db()
        self.assertEqual(resource.title, "Lifecycle resource")

    def test_librarian_cannot_permanently_delete_resource(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.librarian)

        response = self.client.delete(
            f"/api/v1/resources/{resource.pk}/"
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Resource.objects.filter(pk=resource.pk).exists())

    def test_regular_user_cannot_delete_resource(self):
        resource = self.create_resource()
        self.client.force_authenticate(user=self.user)

        response = self.client.delete(
            f"/api/v1/resources/{resource.pk}/"
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Resource.objects.filter(pk=resource.pk).exists())

    def test_delete_unknown_resource_returns_404(self):
        self.client.force_authenticate(user=self.librarian)

        response = self.client.delete("/api/v1/resources/999999/")

        self.assertEqual(response.status_code, 404)

    def test_bulk_registration_returns_per_item_results(self):
        self.client.force_authenticate(user=self.librarian)
        first_file = SimpleUploadedFile(
            "bulk-one.pdf", b"%PDF-1.7\nfirst bulk file"
        )
        duplicate_file = SimpleUploadedFile(
            "bulk-two.pdf", b"%PDF-1.7\nfirst bulk file"
        )
        payload = {
            "items": json.dumps([
                {
                    "title": "Bulk valid resource",
                    "access_policy": Resource.AccessPolicy.PUBLIC,
                    "file_key": "file_one",
                },
                {
                    "title": "Bulk duplicate resource",
                    "access_policy": Resource.AccessPolicy.PUBLIC,
                    "file_key": "file_two",
                },
            ]),
            "file_one": first_file,
            "file_two": duplicate_file,
        }

        response = self.client.post(
            "/api/v1/resources/bulk/",
            payload,
            format="multipart",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 2)
        self.assertTrue(response.data["results"][0]["success"])
        self.assertIsNotNone(response.data["results"][0]["resource_id"])
        self.assertFalse(response.data["results"][1]["success"])
        self.assertIn("file", response.data["results"][1]["error"])
        self.assertEqual(Resource.objects.filter(
            title__startswith="Bulk "
        ).count(), 1)


class ResourceListAccessTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.admin = User.objects.create_user(
            username="admin",
            password="password123",
            role=User.Role.ADMIN,
            is_active=True,
        )

        self.user = User.objects.create_user(
            username="user",
            password="password123",
            role=User.Role.USER,
            is_active=True,
        )

        self.public_resource = Resource.objects.create(
            title="Public Resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=self.admin,
        )

        self.private_resource = Resource.objects.create(
            title="Private Resource",
            status=Resource.Status.DRAFT,
            access_policy=Resource.AccessPolicy.CONFIDENTIAL,
            created_by=self.admin,
        )

    def test_active_super_admin_can_list_all_resources(self):
        self.client.force_authenticate(user=self.admin)

        response = self.client.get("/api/v1/resources/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)

    def test_inactive_super_admin_gets_empty_list(self):
        self.admin.is_active = False
        self.admin.save(update_fields=["is_active"])

        self.client.force_authenticate(user=self.admin)

        response = self.client.get("/api/v1/resources/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 0)

    def test_anonymous_user_sees_public_resources(self):
        response = self.client.get("/api/v1/resources/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["title"], "Public Resource")

    def test_authenticated_user_sees_public_resources(self):
        self.client.force_authenticate(user=self.user)

        response = self.client.get("/api/v1/resources/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["title"], "Public Resource")


    def test_manage_grant_does_not_allow_metadata_visibility(self):
        managed_resource = Resource.objects.create(
            title="Managed Confidential Resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.CONFIDENTIAL,
            created_by=self.admin,
        )

        AccessGrant.objects.create(
            user=self.user,
            resource=managed_resource,
            operation=AccessGrant.Operation.MANAGE_RESOURCE,
            created_by=self.admin,
        )

        self.client.force_authenticate(user=self.user)

        response = self.client.get("/api/v1/resources/")

        self.assertEqual(response.status_code, 200)

        resource_titles = [item["title"] for item in response.data]

        self.assertNotIn(
            "Managed Confidential Resource",
            resource_titles,
        )


class ResourceFileValidatorTests(SimpleTestCase):

    def create_epub(self, mimetype, compression=zipfile.ZIP_STORED):
        file_data = io.BytesIO()

        with zipfile.ZipFile(file_data, "w") as archive:
            archive.writestr(
                "mimetype",
                mimetype,
                compress_type=compression,
            )
            archive.writestr(
                "META-INF/container.xml",
                "<container></container>",
            )

        return SimpleUploadedFile(
            "book.epub",
            file_data.getvalue(),
        )

    def test_valid_pdf(self):
        uploaded_file = SimpleUploadedFile(
            "book.pdf",
            b"%PDF-1.7\nSample PDF content",
        )

        self.assertEqual(validate_resource_file(uploaded_file), "PDF")

    def test_invalid_pdf_content(self):
        uploaded_file = SimpleUploadedFile(
            "book.pdf",
            b"This is not a PDF file",
        )

        with self.assertRaises(serializers.ValidationError):
            validate_resource_file(uploaded_file)

    def test_valid_epub(self):
        uploaded_file = self.create_epub(b"application/epub+zip")

        self.assertEqual(validate_resource_file(uploaded_file), "EPUB")

    def test_invalid_epub_mimetype(self):
        uploaded_file = self.create_epub(b"text/plain")

        with self.assertRaises(serializers.ValidationError):
            validate_resource_file(uploaded_file)

    def test_compressed_epub_mimetype_is_rejected(self):
        uploaded_file = self.create_epub(
            b"application/epub+zip",
            compression=zipfile.ZIP_DEFLATED,
        )

        with self.assertRaises(serializers.ValidationError):
            validate_resource_file(uploaded_file)

    def test_unsupported_file_extension(self):
        uploaded_file = SimpleUploadedFile(
            "book.txt",
            b"Sample text",
        )

        with self.assertRaises(serializers.ValidationError):
            validate_resource_file(uploaded_file)

    def test_file_size_limit(self):
        uploaded_file = SimpleUploadedFile(
            "book.pdf",
            b"%PDF-1.7",
        )

        with patch(
            "apps.resources.validators.MAX_RESOURCE_FILE_SIZE",
            4,
        ):
            with self.assertRaises(serializers.ValidationError):
                validate_resource_file(uploaded_file)

    def test_sha256_calculation(self):
        content = b"Sample content for SHA256"

        uploaded_file = SimpleUploadedFile(
            "book.pdf",
            content,
        )

        expected_hash = hashlib.sha256(content).hexdigest()

        self.assertEqual(sha256(uploaded_file), expected_hash)

    def test_file_position_is_preserved(self):
        uploaded_file = SimpleUploadedFile(
            "book.pdf",
            b"%PDF-1.7\nSample PDF content",
        )

        uploaded_file.seek(5)
        original_position = uploaded_file.tell()

        validate_resource_file(uploaded_file)

        self.assertEqual(uploaded_file.tell(), original_position)

        sha256(uploaded_file)

        self.assertEqual(uploaded_file.tell(), original_position)

class ResourceFileReplacementTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="replacement_admin",
            password="password123",
            role=User.Role.ADMIN,
            is_active=True,
        )

        self.resource = Resource.objects.create(
            title="Versioned Resource",
            status=Resource.Status.PUBLISHED,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=self.user,
        )

        self.old_file = ResourceFile.objects.create(
            resource=self.resource,
            file=ContentFile(
                b"%PDF-1.7\nOriginal PDF content",
                name="original.pdf",
            ),
            file_type=ResourceFile.FileType.PDF,
            version=1,
            is_active=True,
            uploaded_by=self.user,
        )

    def test_replacement_creates_new_version_and_preserves_old_file(self):
        from apps.resources.services import replace_resource_file

        uploaded = SimpleUploadedFile(
            "replacement.pdf",
            b"%PDF-1.7\nReplacement PDF content",
            content_type="application/pdf",
        )

        new_file = replace_resource_file(
            resource_id=self.resource.pk,
            user=self.user,
            uploaded_file=uploaded,
        )

        self.old_file.refresh_from_db()

        self.assertEqual(new_file.version, 2)
        self.assertTrue(new_file.is_active)
        self.assertFalse(self.old_file.is_active)
        self.assertTrue(self.old_file.file.name)
        self.assertEqual(new_file.uploaded_by, self.user)

        self.assertEqual(
            ResourceFile.objects.filter(
                resource=self.resource,
                is_active=True,
            ).count(),
            1,
        )

    def test_invalid_replacement_keeps_old_file_active(self):
        from apps.resources.services import replace_resource_file

        uploaded = SimpleUploadedFile(
            "invalid.pdf",
            b"This is not a PDF",
        )

        with self.assertRaises(serializers.ValidationError):
            replace_resource_file(
                resource_id=self.resource.pk,
                user=self.user,
                uploaded_file=uploaded,
            )

        self.old_file.refresh_from_db()

        self.assertTrue(self.old_file.is_active)
        self.assertEqual(
            ResourceFile.objects.filter(
                resource=self.resource,
            ).count(),
            1,
        )

    def test_duplicate_file_replacement_is_rejected(self):
        from apps.resources.services import replace_resource_file

        uploaded = SimpleUploadedFile(
            "duplicate.pdf",
            b"%PDF-1.7\nOriginal PDF content",
        )

        with self.assertRaises(serializers.ValidationError):
            replace_resource_file(
                resource_id=self.resource.pk,
                user=self.user,
                uploaded_file=uploaded,
            )

        self.old_file.refresh_from_db()
        self.assertTrue(self.old_file.is_active)
        self.assertEqual(
            ResourceFile.objects.filter(
                resource=self.resource,
            ).count(),
            1,
        )

    def test_serializer_update_replaces_resource_file(self):
        factory = APIRequestFactory()
        request = factory.patch("/api/v1/resources/")
        request.user = self.user

        uploaded = SimpleUploadedFile(
            "serializer-replacement.pdf",
            b"%PDF-1.7\nSerializer replacement content",
            content_type="application/pdf",
        )

        serializer = ResourceSerializer(
            instance=self.resource,
            data={
            "file": uploaded,
            "expected_updated_at": self.resource.updated_at.isoformat(),
        },
            partial=True,
            context={"request": request},
        )

        self.assertTrue(serializer.is_valid(), serializer.errors)
        updated_resource = serializer.save()

        self.old_file.refresh_from_db()

        files = ResourceFile.objects.filter(
            resource=updated_resource
        ).order_by("version")

        self.assertEqual(files.count(), 2)
        self.assertFalse(self.old_file.is_active)
        self.assertTrue(files.last().is_active)
        self.assertEqual(files.last().version, 2)

    def test_failed_database_save_cleans_up_new_stored_file(self):
        from apps.resources.services import replace_resource_file

        original_save = ResourceFile.save
        captured = {}

        def failing_save(instance, *args, **kwargs):
            if (
                instance.pk is None
                and instance.file
                and getattr(instance.file, "_committed", False)
            ):
                captured["storage"] = instance.file.storage
                captured["name"] = instance.file.name
                raise RuntimeError("Simulated database save failure")

            return original_save(instance, *args, **kwargs)

        uploaded = SimpleUploadedFile(
            "replacement-failure.pdf",
            b"%PDF-1.4 replacement failure content",
            content_type="application/pdf",
        )

        with patch.object(ResourceFile, "save", new=failing_save):
            with self.assertRaises(RuntimeError):
                replace_resource_file(
                    resource_id=self.resource.pk,
                    user=self.user,
                    uploaded_file=uploaded,
                )

        self.assertIn("name", captured)
        self.assertFalse(captured["storage"].exists(captured["name"]))

        self.old_file.refresh_from_db()
        self.assertTrue(self.old_file.is_active)
        self.assertEqual(
            ResourceFile.objects.filter(resource=self.resource).count(),
            1,
        )


class CollectionResourceVisibilityTests(TestCase):
    def setUp(self):
        self.client = APIClient()

        self.admin = User.objects.create_user(
            username="collection_admin",
            password="password123",
            role=User.Role.ADMIN,
            is_active=True,
        )
        self.user = User.objects.create_user(
            username="collection_user",
            password="password123",
            role=User.Role.USER,
            is_active=True,
        )
        self.resource = Resource.objects.create(
            title="Collection Controlled Resource",
            status=Resource.Status.PUBLISHED,
            access_policy=None,
            created_by=self.admin,
        )

    def list_titles(self):
        self.client.force_authenticate(user=self.user)
        response = self.client.get("/api/v1/resources/")
        self.assertEqual(response.status_code, 200)
        return [item["title"] for item in response.data]

    def create_collection(self, name, policy):
        collection = Collection.objects.create(
            name=name,
            access_policy=policy,
            created_by=self.admin,
            is_active=True,
        )
        collection.resources.add(self.resource)
        return collection

    def test_inherits_public_policy_from_active_collection(self):
        self.create_collection(
            "Public Collection",
            Resource.AccessPolicy.PUBLIC,
        )

        self.assertIn("Collection Controlled Resource", self.list_titles())

    def test_conflicting_collection_policies_deny_visibility(self):
        self.create_collection(
            "Public Collection Conflict",
            Resource.AccessPolicy.PUBLIC,
        )
        self.create_collection(
            "Confidential Collection Conflict",
            Resource.AccessPolicy.CONFIDENTIAL,
        )

        self.assertNotIn("Collection Controlled Resource", self.list_titles())

    def test_group_grant_on_collection_allows_visibility(self):
        collection = self.create_collection(
            "Group Restricted Collection",
            Resource.AccessPolicy.CONFIDENTIAL,
        )
        group = AccessGroup.objects.create(
            name="Collection Readers",
            is_active=True,
        )
        AccessGroupMembership.objects.create(
            group=group,
            user=self.user,
        )
        AccessGrant.objects.create(
            group=group,
            collection=collection,
            operation=AccessGrant.Operation.VIEW_METADATA,
            created_by=self.admin,
        )

        self.assertIn("Collection Controlled Resource", self.list_titles())

    def test_subscription_collection_permission_allows_visibility(self):
        collection = self.create_collection(
            "Subscription Collection",
            Resource.AccessPolicy.SUBSCRIPTION_LIMITED,
        )
        plan = SubscriptionPlan.objects.create(
            name="Collection Access Plan",
            duration_days=30,
            price=100,
            is_active=True,
        )
        SubscriptionPlanCollection.objects.create(
            plan=plan,
            collection=collection,
            operation=AccessGrant.Operation.VIEW_METADATA,
        )
        now = timezone.now()
        UserSubscription.objects.create(
            user=self.user,
            plan=plan,
            start_date=now - timedelta(days=1),
            end_date=now + timedelta(days=29),
            status=UserSubscription.Status.ACTIVE,
        )

        self.assertIn("Collection Controlled Resource", self.list_titles())

class ResourceSearchTests(TestCase):
    def setUp(self):
        from apps.document_processing.models import OCRJob

        self.OCRJob = OCRJob
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username="search_admin",
            password="password123",
            role=User.Role.ADMIN,
            is_active=True,
        )
        self.user = User.objects.create_user(
            username="search_user",
            password="password123",
            role=User.Role.USER,
            is_active=True,
        )
        self.client.force_authenticate(user=self.user)
        self.url = "/api/v1/resources/search/"

    def create_resource(self, title, status=Resource.Status.PUBLISHED):
        return Resource.objects.create(
            title=title,
            status=status,
            access_policy=Resource.AccessPolicy.PUBLIC,
            created_by=self.admin,
        )

    def create_file(self, resource):
        content = f"search test file {resource.pk}".encode()
        uploaded = ContentFile(content, name=f"search-{resource.pk}.pdf")
        return ResourceFile.objects.create(
            resource=resource,
            file=uploaded,
            file_type=ResourceFile.FileType.PDF,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            version=1,
            is_active=True,
        )

    def create_ocr(self, resource_file, text, status=None):
        return self.OCRJob.objects.create(
            resource_file=resource_file,
            status=status or self.OCRJob.Status.COMPLETED,
            extracted_text=text,
            created_by=self.admin,
        )

    def grant_read(self, resource):
        AccessGrant.objects.create(
            user=self.user,
            resource=resource,
            operation=AccessGrant.Operation.READ,
            created_by=self.admin,
        )

    def test_query_can_match_title_and_ocr_together(self):
        resource = self.create_resource("Quantum Handbook")
        resource_file = self.create_file(resource)
        self.create_ocr(
            resource_file,
            "Atlas methods for scientific research.",
        )
        self.grant_read(resource)

        response = self.client.get(
            self.url,
            {"q": "quantum atlas"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        result = response.data["results"][0]
        self.assertEqual(result["id"], resource.id)
        self.assertIn("Atlas", result["snippet"])

    def test_ocr_match_returns_file_id_for_the_matching_job(self):
        resource = self.create_resource("Two File Resource")
        first_file = self.create_file(resource)
        self.create_ocr(first_file, "Unrelated content in the first file.")
        first_file.is_active = False
        first_file.save(update_fields=["is_active"])

        second_content = b"second indexed PDF version"
        second_file = ResourceFile.objects.create(
            resource=resource,
            file=ContentFile(
                second_content,
                name=f"search-second-{resource.pk}.pdf",
            ),
            file_type=ResourceFile.FileType.PDF,
            size_bytes=len(second_content),
            sha256=hashlib.sha256(second_content).hexdigest(),
            version=2,
            is_active=True,
        )
        self.create_ocr(
            second_file,
            "distinctive needle appears in the second file.",
        )
        self.grant_read(resource)

        response = self.client.get(self.url, {"q": "distinctive needle"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        result = response.data["results"][0]
        self.assertIn("distinctive", result["snippet"])
        self.assertEqual(result["resource_file_id"], second_file.pk)
        self.assertNotEqual(result["resource_file_id"], first_file.pk)

    def test_metadata_match_without_ocr_source_has_no_file_id(self):
        resource = self.create_resource("Metadata-only Needle")
        self.create_file(resource)

        response = self.client.get(self.url, {"q": "metadata-only"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        result = response.data["results"][0]
        self.assertEqual(result["snippet"], "")
        self.assertIsNone(result["resource_file_id"])

    def test_epub_text_search_respects_read_active_file_and_archive_status(self):
        resource = self.create_resource("EPUB Search Source")
        epub_bytes = b"epub content placeholder"
        resource_file = ResourceFile.objects.create(
            resource=resource,
            file=ContentFile(epub_bytes, name="searchable.epub"),
            file_type=ResourceFile.FileType.EPUB,
            size_bytes=len(epub_bytes),
            sha256=hashlib.sha256(epub_bytes).hexdigest(),
            is_active=True,
        )
        self.create_ocr(
            resource_file,
            "unique epub needle with Persian Ù…ØªÙ† content",
        )

        self.create_ocr(
            resource_file,
            "\u0645\u062a\u0646 \u0641\u0627\u0631\u0633\u06cc عبارت جست‌وجو",
        )
        denied = self.client.get(self.url, {"q": "unique epub needle"})
        self.assertEqual(denied.status_code, 200)
        self.assertEqual(denied.data["count"], 0)

        self.grant_read(resource)
        allowed = self.client.get(self.url, {"q": "unique epub needle"})
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.data["count"], 1)
        self.assertEqual(
            allowed.data["results"][0]["resource_file_id"],
            resource_file.pk,
        )
        self.assertIn("unique epub needle", allowed.data["results"][0]["snippet"])
        persian = self.client.get(self.url, {"q": "\u0645\u062a\u0646"})
        self.assertEqual(persian.data["count"], 1)
        self.assertIn(
            "\u0645\u062a\u0646",
            persian.data["results"][0]["snippet"],
        )

        resource_file.is_active = False
        resource_file.save(update_fields=["is_active"])
        inactive = self.client.get(self.url, {"q": "unique epub needle"})
        self.assertEqual(inactive.data["count"], 0)

        resource_file.is_active = True
        resource_file.save(update_fields=["is_active"])
        resource.status = Resource.Status.ARCHIVED
        resource.save(update_fields=["status"])
        archived = self.client.get(self.url, {"q": "unique epub needle"})
        self.assertEqual(archived.data["count"], 0)

    def test_grant_revocation_immediately_blocks_search_and_download(self):
        resource = self.create_resource("Revocation Integration Resource")
        resource_file = self.create_file(resource)
        self.create_ocr(
            resource_file,
            "revocation unique searchable phrase",
        )

        read_grant = AccessGrant.objects.create(
            user=self.user,
            resource=resource,
            operation=AccessGrant.Operation.READ,
            created_by=self.admin,
        )
        download_grant = AccessGrant.objects.create(
            user=self.user,
            resource=resource,
            operation=AccessGrant.Operation.DOWNLOAD,
            created_by=self.admin,
        )

        search_before = self.client.get(
            self.url,
            {"q": "revocation unique searchable phrase"},
        )
        self.assertEqual(search_before.status_code, 200)
        self.assertEqual(search_before.data["count"], 1)

        download_url = (
            f"/api/v1/resources/{resource.pk}/files/"
            f"{resource_file.pk}/download/"
        )
        download_before = self.client.get(download_url)
        self.assertEqual(download_before.status_code, 200)

        self.client.force_authenticate(user=self.admin)
        for grant in (read_grant, download_grant):
            revoke_response = self.client.delete(
                reverse("access-grant-detail", kwargs={"pk": grant.pk})
            )
            self.assertEqual(revoke_response.status_code, 204)

        self.client.force_authenticate(user=self.user)
        search_after = self.client.get(
            self.url,
            {"q": "revocation unique searchable phrase"},
        )
        self.assertEqual(search_after.status_code, 200)
        self.assertEqual(search_after.data["count"], 0)

        download_after = self.client.get(download_url)
        self.assertEqual(download_after.status_code, 404)

    def test_admin_can_filter_drafts_by_processing_status(self):
        draft = self.create_resource(
            "OCR Status Draft",
            status=Resource.Status.DRAFT,
        )
        resource_file = self.create_file(draft)
        self.create_ocr(
            resource_file,
            "unrelated content",
            status=self.OCRJob.Status.PENDING,
        )

        self.client.force_authenticate(user=self.admin)
        response = self.client.get(
            self.url,
            {"status": "DRAFT", "ocr_status": "PENDING"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], draft.pk)

        self.client.force_authenticate(user=self.user)
        denied = self.client.get(self.url, {"status": "DRAFT"})
        self.assertEqual(denied.status_code, 400)

    def test_ocr_text_is_not_exposed_without_read_permission(self):
        resource = self.create_resource("Classified Token")
        resource_file = self.create_file(resource)
        self.create_ocr(
            resource_file,
            "Classified Token appears in private OCR content.",
        )

        response = self.client.get(
            self.url,
            {"q": "classified token"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        result = response.data["results"][0]
        self.assertFalse(result["permissions"]["read"])
        self.assertEqual(result["snippet"], "")

    def test_ocr_text_is_only_selected_for_readable_resources(self):
        unreadable_resource = self.create_resource("Unreadable source")
        unreadable_file = self.create_file(unreadable_resource)
        unreadable_job = self.create_ocr(
            unreadable_file,
            "needle text from a resource without READ permission",
        )

        readable_resource = self.create_resource("Readable source")
        readable_file = self.create_file(readable_resource)
        readable_job = self.create_ocr(
            readable_file,
            "needle text from a resource with READ permission",
        )
        self.grant_read(readable_resource)

        with CaptureQueriesContext(connection) as captured_queries:
            response = self.client.get(self.url, {"q": "needle"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [result["id"] for result in response.data["results"]],
            [readable_resource.pk],
        )

        text_selection_queries = []
        for query in captured_queries:
            sql = query["sql"]
            select_clause = sql.split(" FROM ", 1)[0].upper()
            if (
                '"DOCUMENT_PROCESSING_OCRJOB"' in sql.upper()
                and '"EXTRACTED_TEXT"' in select_clause
            ):
                text_selection_queries.append(sql)

        self.assertTrue(text_selection_queries)
        self.assertTrue(
            any(
                re.search(
                    rf'"DOCUMENT_PROCESSING_OCRJOB"\."ID" IN '
                    rf'\({readable_job.pk}\)',
                    sql,
                    re.IGNORECASE,
                )
                for sql in text_selection_queries
            )
        )
        self.assertTrue(
            all(
                not re.search(
                    rf'"DOCUMENT_PROCESSING_OCRJOB"\."ID" IN '
                    rf'\({unreadable_job.pk}\)',
                    sql,
                    re.IGNORECASE,
                )
                for sql in text_selection_queries
            )
        )

    def test_failed_ocr_job_is_not_searchable(self):
        resource = self.create_resource("Unrelated Resource")
        resource_file = self.create_file(resource)
        self.create_ocr(
            resource_file,
            "ghostword searchable text",
            status=self.OCRJob.Status.FAILED,
        )

        response = self.client.get(
            self.url,
            {"q": "ghostword"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)

    def test_archived_resource_is_not_searchable(self):
        resource = self.create_resource(
            "Archiveword Resource",
            status=Resource.Status.ARCHIVED,
        )
        resource_file = self.create_file(resource)
        self.create_ocr(resource_file, "Archiveword in OCR text.")
        self.grant_read(resource)

        response = self.client.get(
            self.url,
            {"q": "archiveword"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 0)

    def test_stable_title_sort_paginates_without_duplicate_or_missing_results(self):
        resources = [
            self.create_resource("Same Title")
            for _ in range(5)
        ]

        first = self.client.get(
            self.url,
            {"q": "Same Title", "sort": "title", "page": 1, "page_size": 2},
        )
        second = self.client.get(
            self.url,
            {"q": "Same Title", "sort": "title", "page": 2, "page_size": 2},
        )
        third = self.client.get(
            self.url,
            {"q": "Same Title", "sort": "title", "page": 3, "page_size": 2},
        )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(third.status_code, 200)
        first_ids = [item["id"] for item in first.data["results"]]
        second_ids = [item["id"] for item in second.data["results"]]
        third_ids = [item["id"] for item in third.data["results"]]
        self.assertEqual(len(first_ids), 2)
        self.assertEqual(len(second_ids), 2)
        self.assertFalse(set(first_ids) & set(second_ids))
        self.assertFalse(set(first_ids) & set(third_ids))
        self.assertFalse(set(second_ids) & set(third_ids))
        self.assertEqual(
            set(first_ids + second_ids + third_ids),
            {resource.pk for resource in resources},
        )

    def test_invalid_search_page_is_rejected(self):
        self.create_resource("Page Test")

        response = self.client.get(
            self.url,
            {"page": "not-an-integer"},
        )

        self.assertEqual(response.status_code, 400)

    def test_language_filter_uses_or_for_multiple_values(self):
        persian = self.create_resource("Persian Language")
        persian.language = "fa"
        persian.save(update_fields=["language"])
        english = self.create_resource("English Language")
        english.language = "en"
        english.save(update_fields=["language"])

        response = self.client.get(
            self.url,
            {"language": ["fa", "en"]},
        )

        self.assertEqual(response.status_code, 200)
        returned_ids = {item["id"] for item in response.data["results"]}
        self.assertIn(persian.pk, returned_ids)
        self.assertIn(english.pk, returned_ids)

    def test_spelling_suggestion_is_returned_from_visible_metadata(self):
        self.create_resource("\u0628\u0631\u0646\u0627\u0645\u0647 \u06a9\u062a\u0627\u0628\u062e\u0627\u0646\u0647")

        response = self.client.get(
            self.url,
            {"q": "\u06a9\u062a\u0628\u0627\u0628\u062e\u0627\u0646\u0647"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["spelling_suggestions"])

    def test_diacritics_are_ignored_in_search(self):
        resource = self.create_resource(
            "\u06a9\u0650\u062a\u0627\u0628\u0652\u062e\u0627\u0646\u0647"
        )
        response = self.client.get(
            self.url,
            {"q": "\u06a9\u062a\u0627\u0628\u062e\u0627\u0646\u0647"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], resource.id)

    def test_half_space_is_normalized_to_space(self):
        resource = self.create_resource(
            "\u0646\u0631\u0645\u200c\u0627\u0641\u0632\u0627\u0631"
        )
        response = self.client.get(
            self.url,
            {"q": "\u0646\u0631\u0645 \u0627\u0641\u0632\u0627\u0631"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["id"], resource.id)

    def test_ocr_snippet_preserves_original_text_positions(self):
        from apps.resources.search import find_original_match

        original = (
            "\u0645\u0642\u062f\u0645\u0647 "
            "\u0646\u064e\u0631\u0652\u0645\u200c\u0627\u0641\u0632\u0627\u0631 "
            "\u0627\u062f\u0627\u0645\u0647 \u0645\u062a\u0646"
        )
        snippet = find_original_match(
            original,
            ["\u0646\u0631\u0645", "\u0627\u0641\u0632\u0627\u0631"],
        )

        self.assertIn(
            "\u0646\u064e\u0631\u0652\u0645\u200c\u0627\u0641\u0632\u0627\u0631",
            snippet,
        )

    def test_persian_and_arabic_characters_are_normalized(self):
        resource = self.create_resource(
            "\u0643\u062a\u0627\u0628\u062e\u0627\u0646\u0647 "
            "\u067e\u0698\u0648\u0647\u0634\u064a"
        )

        response = self.client.get(
            self.url,
            {
                "q": (
                    "\u06a9\u062a\u0627\u0628\u062e\u0627\u0646\u0647 "
                    "\u067e\u0698\u0648\u0647\u0634\u06cc"
                )
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(
            response.data["results"][0]["id"],
            resource.id,
        )


class TaxonomyAuditAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username="taxonomy_admin",
            password="password123",
            role=User.Role.ADMIN,
            is_active=True,
        )
        self.client.force_authenticate(user=self.admin)

    def audit_event(self, action, target_type, target_id):
        return AuditLog.objects.get(
            action=action,
            target_type=target_type,
            target_id=str(target_id),
        )

    def test_category_creation_is_audited(self):
        response = self.client.post(
            "/api/v1/categories/",
            {"name": "Science", "parent": None},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        category = Category.objects.get(name="Science")
        event = self.audit_event("CATEGORY_CREATED", "Category", category.pk)
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.target_label, "Science")

    def test_category_update_is_audited(self):
        category = Category.objects.create(name="Old Science")

        response = self.client.patch(
            f"/api/v1/categories/{category.pk}/",
            {"name": "New Science"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        event = self.audit_event("CATEGORY_UPDATED", "Category", category.pk)
        self.assertEqual(event.details["previous"]["name"], "Old Science")
        self.assertEqual(event.details["new"]["name"], "New Science")

    def test_category_deletion_is_audited(self):
        category = Category.objects.create(name="Delete Science")

        response = self.client.delete(f"/api/v1/categories/{category.pk}/")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Category.objects.filter(pk=category.pk).exists())
        event = self.audit_event("CATEGORY_DELETED", "Category", category.pk)
        self.assertEqual(event.target_label, "Delete Science")

    def test_tag_creation_is_audited(self):
        response = self.client.post(
            "/api/v1/tags/",
            {"name": "Research"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        tag = Tag.objects.get(name="Research")
        event = self.audit_event("TAG_CREATED", "Tag", tag.pk)
        self.assertEqual(event.actor, self.admin)

    def test_tag_update_is_audited(self):
        tag = Tag.objects.create(name="Old Tag")

        response = self.client.patch(
            f"/api/v1/tags/{tag.pk}/",
            {"name": "New Tag"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        event = self.audit_event("TAG_UPDATED", "Tag", tag.pk)
        self.assertEqual(event.details["previous"]["name"], "Old Tag")
        self.assertEqual(event.details["new"]["name"], "New Tag")

    def test_tag_deletion_is_audited(self):
        tag = Tag.objects.create(name="Delete Tag")

        response = self.client.delete(f"/api/v1/tags/{tag.pk}/")

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Tag.objects.filter(pk=tag.pk).exists())
        self.audit_event("TAG_DELETED", "Tag", tag.pk)

    def test_collection_creation_is_audited(self):
        response = self.client.post(
            "/api/v1/collections/",
            {
                "name": "Featured Collection",
                "access_policy": Resource.AccessPolicy.PUBLIC,
                "description": "Featured resources",
                "is_active": True,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        collection = Collection.objects.get(name="Featured Collection")
        event = self.audit_event(
            "COLLECTION_CREATED",
            "Collection",
            collection.pk,
        )
        self.assertEqual(event.actor, self.admin)
        self.assertEqual(event.target_label, collection.name)

    def test_collection_update_is_audited(self):
        collection = Collection.objects.create(
            name="Old Collection",
            created_by=self.admin,
        )

        response = self.client.patch(
            f"/api/v1/collections/{collection.pk}/",
            {"name": "New Collection"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        event = self.audit_event(
            "COLLECTION_UPDATED",
            "Collection",
            collection.pk,
        )
        self.assertEqual(event.details["previous"]["name"], "Old Collection")
        self.assertEqual(event.details["new"]["name"], "New Collection")

    def test_collection_deletion_is_audited(self):
        collection = Collection.objects.create(
            name="Delete Collection",
            created_by=self.admin,
        )

        response = self.client.delete(
            f"/api/v1/collections/{collection.pk}/"
        )

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Collection.objects.filter(pk=collection.pk).exists())
        event = self.audit_event(
            "COLLECTION_DELETED",
            "Collection",
            collection.pk,
        )
        self.assertEqual(event.target_label, "Delete Collection")
