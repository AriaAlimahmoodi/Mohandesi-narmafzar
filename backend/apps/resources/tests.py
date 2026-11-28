import hashlib
import io
import zipfile
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from rest_framework import serializers
from rest_framework.test import APIClient
from rest_framework.test import APIRequestFactory
from apps.resources.serializers import ResourceSerializer

from apps.access_control.models import AccessGrant
from apps.resources.models import Resource, ResourceFile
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
            data={"file": uploaded},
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
