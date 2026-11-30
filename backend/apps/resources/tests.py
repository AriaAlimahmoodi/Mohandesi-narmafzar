import hashlib
import io
import re
import zipfile
from datetime import timedelta
from django.utils import timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers
from rest_framework.test import APIClient
from rest_framework.test import APIRequestFactory
from apps.resources.serializers import ResourceSerializer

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
