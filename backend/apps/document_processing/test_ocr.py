import hashlib
import io
import tempfile
import zipfile
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.document_processing.models import OCRJob
from apps.document_processing.services.ocr_service import (
    OCRProcessingError,
    extract_epub_text,
    process_ocr_job,
)
from apps.ai_search.models import ResourceChunk
from apps.access_control.models import AuditLog
from apps.identity.models import User
from apps.resources.models import Resource, ResourceFile


class OCRJobTests(TestCase):

    def setUp(self):
        self.temp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_media.cleanup)

        self.media_settings = override_settings(
            MEDIA_ROOT=self.temp_media.name
        )
        self.media_settings.enable()
        self.addCleanup(self.media_settings.disable)

        self.client = APIClient()

        self.user = User.objects.create_user(
            username="ocr_test_user",
            password="TestPassword123",
            role=User.Role.USER,
        )

        self.librarian = User.objects.create_user(
            username="ocr_librarian",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )

        self.admin = User.objects.create_user(
            username="ocr_admin",
            password="TestPassword123",
            role=User.Role.ADMIN,
        )

        self.resource = Resource.objects.create(
            title="OCR Test Resource",
            created_by=self.librarian,
        )

    def create_resource_file(
        self,
        file_type="PDF",
        filename="sample.pdf",
        is_active=True,
    ):
        uploaded_file = SimpleUploadedFile(
            filename,
            b"Test file content",
            content_type="application/pdf",
        )

        return ResourceFile.objects.create(
            resource=self.resource,
            file=uploaded_file,
            file_type=file_type,
            size_bytes=uploaded_file.size,
            sha256="a" * 64,
            version=1,
            is_active=is_active,
        )

    def create_epub_bytes(self, chapter_html):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr(
                "mimetype",
                "application/epub+zip",
                compress_type=zipfile.ZIP_STORED,
            )
            archive.writestr(
                "META-INF/container.xml",
                '<container><rootfiles><rootfile full-path="OEBPS/book.opf" '
                'media-type="application/oebps-package+xml"/>'
                "</rootfiles></container>",
            )
            archive.writestr(
                "OEBPS/book.opf",
                '<package><manifest><item id="chapter" '
                'href="text/chapter.xhtml" media-type="application/xhtml+xml"/>'
                '</manifest><spine><itemref idref="chapter"/></spine></package>',
            )
            archive.writestr("OEBPS/text/chapter.xhtml", chapter_html)
        return output.getvalue()

    def test_successful_ocr_processing(self):
        resource_file = self.create_resource_file()

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.user,
        )

        expected_text = "This is extracted text from the PDF document."

        with patch(
            "apps.document_processing.services.ocr_service.extract_pdf_text",
            return_value=expected_text,
        ), patch(
            "apps.document_processing.services.ocr_service.index_ocr_job",
            return_value=1,
        ) as mock_index:
            result = process_ocr_job(job)

        result.refresh_from_db()

        self.assertEqual(result.status, OCRJob.Status.COMPLETED)
        self.assertEqual(result.extracted_text, expected_text)
        self.assertEqual(result.error_message, "")
        self.assertEqual(
            result.indexing_status,
            OCRJob.IndexingStatus.COMPLETED,
        )
        self.assertEqual(result.indexing_error, "")
        self.assertIsNotNone(result.started_at)
        self.assertIsNotNone(result.completed_at)
        mock_index.assert_called_once_with(job)

    def test_indexing_failure_does_not_fail_ocr(self):
        resource_file = self.create_resource_file()

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.user,
        )

        expected_text = "Successfully extracted PDF text."

        with patch(
            "apps.document_processing.services.ocr_service.extract_pdf_text",
            return_value=expected_text,
        ), patch(
            "apps.document_processing.services.ocr_service.index_ocr_job",
            side_effect=Exception("Test indexing failure"),
        ):
            result = process_ocr_job(job)

        result.refresh_from_db()

        self.assertEqual(result.status, OCRJob.Status.COMPLETED)
        self.assertEqual(result.extracted_text, expected_text)
        self.assertEqual(result.error_message, "")
        self.assertEqual(
            result.indexing_status,
            OCRJob.IndexingStatus.FAILED,
        )
        self.assertEqual(
            result.indexing_error,
            "Test indexing failure",
        )
        self.assertIsNotNone(result.completed_at)

    @patch("apps.ai_search.services.indexing.QdrantService")
    @patch("apps.ai_search.services.indexing.OllamaEmbeddingService")
    def test_epub_file_is_extracted_and_indexed(
        self,
        embedding_class,
        qdrant_class,
    ):
        epub_bytes = self.create_epub_bytes(
            "<html><body><h1>English title</h1>"
            "<p>\u0645\u062a\u0646 \u0641\u0627\u0631\u0633\u06cc searchable phrase.</p>"
            "<p>Ù…ØªÙ† ÙØ§Ø±Ø³ÛŒ searchable phrase.</p>"
            "<script>hidden script phrase</script></body></html>"
        )
        uploaded = SimpleUploadedFile(
            "sample.epub", epub_bytes, content_type="application/epub+zip"
        )
        resource_file = ResourceFile.objects.create(
            resource=self.resource,
            file=uploaded,
            file_type=ResourceFile.FileType.EPUB,
            size_bytes=len(epub_bytes),
            sha256=hashlib.sha256(epub_bytes).hexdigest(),
            version=1,
            is_active=True,
        )

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.user,
        )

        embedding_class.return_value.embed.return_value = [0.1] * 1024
        result = process_ocr_job(job)
        result.refresh_from_db()

        self.assertEqual(result.status, OCRJob.Status.COMPLETED)
        self.assertIn("English title", result.extracted_text)
        self.assertIn(
            "\u0645\u062a\u0646 \u0641\u0627\u0631\u0633\u06cc searchable phrase",
            result.extracted_text,
        )
        self.assertIn("Ù…ØªÙ† ÙØ§Ø±Ø³ÛŒ searchable phrase", result.extracted_text)
        self.assertNotIn("hidden script phrase", result.extracted_text)
        self.assertEqual(result.indexing_status, OCRJob.IndexingStatus.COMPLETED)
        self.assertGreater(ResourceChunk.objects.filter(resource_file=resource_file).count(), 0)
        qdrant_class.return_value.upsert_point.assert_called()
        self.assertTrue(
            AuditLog.objects.filter(
                action="EPUB_TEXT_EXTRACTED",
                target_id=str(job.pk),
            ).exists()
        )

    def test_malformed_epub_is_rejected_safely(self):
        with tempfile.NamedTemporaryFile(suffix=".epub") as epub_file:
            epub_file.write(b"not a zip archive")
            epub_file.flush()
            with self.assertRaises(OCRProcessingError):
                extract_epub_text(epub_file.name)

    def test_ocr_processing_error_is_saved(self):
        resource_file = self.create_resource_file()

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.user,
        )

        with patch(
            "apps.document_processing.services.ocr_service.extract_pdf_text",
            side_effect=OCRProcessingError("Test OCR failure"),
        ):
            result = process_ocr_job(job)

        result.refresh_from_db()

        self.assertEqual(result.status, OCRJob.Status.FAILED)
        self.assertEqual(result.error_message, "Test OCR failure")
        self.assertIsNotNone(result.started_at)
        self.assertIsNotNone(result.completed_at)

    def test_librarian_can_create_ocr_job(self):
        resource_file = self.create_resource_file()

        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "fas+eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        job = OCRJob.objects.get(id=response.data["id"])

        self.assertEqual(job.status, OCRJob.Status.PENDING)
        self.assertEqual(job.resource_file, resource_file)
        self.assertEqual(job.created_by, self.librarian)
        self.assertEqual(job.language, "fas+eng")

    def test_admin_can_create_ocr_job(self):
        resource_file = self.create_resource_file()

        self.client.force_authenticate(user=self.admin)

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)

        job = OCRJob.objects.get(id=response.data["id"])

        self.assertEqual(job.created_by, self.admin)
        self.assertEqual(job.status, OCRJob.Status.PENDING)

    def test_regular_user_cannot_create_ocr_job(self):
        resource_file = self.create_resource_file()

        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "fas+eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(OCRJob.objects.count(), 0)

    def test_anonymous_user_cannot_create_ocr_job(self):
        resource_file = self.create_resource_file()

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "fas+eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(OCRJob.objects.count(), 0)

    def test_librarian_can_create_epub_extraction_job(self):
        resource_file = self.create_resource_file(
            file_type="EPUB",
            filename="sample.epub",
        )

        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "fas+eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(OCRJob.objects.count(), 1)

    def test_inactive_epub_cannot_create_ocr_job(self):
        resource_file = self.create_resource_file(
            file_type="EPUB",
            filename="inactive.epub",
            is_active=False,
        )
        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "fas+eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(OCRJob.objects.count(), 0)

    def test_inactive_pdf_cannot_create_ocr_job(self):
        resource_file = self.create_resource_file(
            is_active=False,
        )

        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/resources/{resource_file.id}/ocr/",
            {"language": "fas+eng"},
            format="json",
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(OCRJob.objects.count(), 0)

    def test_librarian_can_view_ocr_job(self):
        resource_file = self.create_resource_file()

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.librarian,
            extracted_text="متن استخراج شده",
        )

        self.client.force_authenticate(user=self.librarian)

        response = self.client.get(
            f"/api/v1/ocr/{job.id}/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["id"], job.id)
        self.assertEqual(
            response.data["extracted_text"],
            "متن استخراج شده",
        )

    def test_regular_user_cannot_view_ocr_job(self):
        resource_file = self.create_resource_file()

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.librarian,
            extracted_text="Private OCR result",
        )

        self.client.force_authenticate(user=self.user)

        response = self.client.get(
            f"/api/v1/ocr/{job.id}/"
        )

        self.assertEqual(response.status_code, 403)
