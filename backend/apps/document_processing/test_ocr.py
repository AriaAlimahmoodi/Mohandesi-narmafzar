import hashlib
import io
import tempfile
import zipfile
import stat
import threading
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.document_processing.models import OCRJob
from apps.document_processing.management.commands.process_ocr_jobs import Command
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
            status=Resource.Status.PUBLISHED,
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

    def test_worker_does_not_reclaim_job_already_claimed(self):
        resource_file = self.create_resource_file(filename="first.pdf")
        job = OCRJob.objects.create(resource_file=resource_file)

        worker = Command()
        first_claim = worker.claim_next_job()
        second_claim = worker.claim_next_job()

        self.assertEqual(first_claim.pk, job.pk)
        self.assertIsNone(second_claim)

        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.PROCESSING)
        self.assertEqual(job.lease_token, first_claim.lease_token)

    def test_worker_recovers_stale_ocr_job(self):
        resource_file = self.create_resource_file()
        stale_time = timezone.now() - timedelta(minutes=10)
        job = OCRJob.objects.create(
            resource_file=resource_file,
            status=OCRJob.Status.PROCESSING,
            started_at=stale_time,
            heartbeat_at=stale_time,
            lease_token=__import__("uuid").uuid4(),
        )

        recovered = Command().recover_abandoned_jobs()

        self.assertEqual(recovered, 1)
        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.FAILED)
        self.assertIn("lease expired", job.error_message)
        self.assertIsNone(job.lease_token)
        self.assertIsNone(job.heartbeat_at)
        self.assertIsNotNone(job.completed_at)

    def test_worker_recovers_stale_indexing_without_failing_ocr(self):
        resource_file = self.create_resource_file()
        stale_time = timezone.now() - timedelta(minutes=10)
        job = OCRJob.objects.create(
            resource_file=resource_file,
            status=OCRJob.Status.COMPLETED,
            indexing_status=OCRJob.IndexingStatus.PROCESSING,
            started_at=stale_time,
            heartbeat_at=stale_time,
            lease_token=__import__("uuid").uuid4(),
            extracted_text="Previously extracted text",
        )

        recovered = Command().recover_abandoned_jobs()

        self.assertEqual(recovered, 1)
        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.COMPLETED)
        self.assertEqual(job.indexing_status, OCRJob.IndexingStatus.FAILED)
        self.assertIn("lease expired", job.indexing_error)
        self.assertEqual(job.extracted_text, "Previously extracted text")
        self.assertIsNone(job.lease_token)
        self.assertIsNone(job.heartbeat_at)

    def test_worker_recovers_stale_job_without_heartbeat(self):
        resource_file = self.create_resource_file()
        stale_time = timezone.now() - timedelta(minutes=10)
        job = OCRJob.objects.create(
            resource_file=resource_file,
            status=OCRJob.Status.PROCESSING,
            started_at=stale_time,
            heartbeat_at=None,
            lease_token=__import__("uuid").uuid4(),
        )

        recovered = Command().recover_abandoned_jobs()

        self.assertEqual(recovered, 1)
        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.FAILED)
        self.assertIsNone(job.lease_token)

    def test_old_worker_cannot_claim_job_owned_by_another_worker(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(
            resource_file=resource_file,
            status=OCRJob.Status.PROCESSING,
            lease_token=__import__("uuid").uuid4(),
            heartbeat_at=timezone.now(),
            started_at=timezone.now(),
        )
        original_token = job.lease_token

        result = process_ocr_job(job, lease_token=__import__("uuid").uuid4())

        job.refresh_from_db()
        self.assertEqual(job.lease_token, original_token)
        self.assertEqual(job.status, OCRJob.Status.PROCESSING)
        self.assertEqual(result.lease_token, original_token)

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

    def test_epub_path_traversal_is_rejected(self):
        epub_bytes = self.create_epub_bytes("<html><body>text</body></html>")
        epub_bytes = io.BytesIO(epub_bytes)
        output = io.BytesIO()
        with zipfile.ZipFile(epub_bytes, "r") as source, zipfile.ZipFile(output, "w") as archive:
            for item in source.infolist():
                archive.writestr(item, source.read(item.filename))
            archive.writestr(
                "OEBPS/book.opf",
                '<package><manifest><item id="chapter" href="../../outside.xhtml" '
                'media-type="application/xhtml+xml"/></manifest>'
                '<spine><itemref idref="chapter"/></spine></package>',
            )
        with tempfile.NamedTemporaryFile(suffix=".epub") as epub_file:
            epub_file.write(output.getvalue())
            epub_file.flush()
            with self.assertRaises(OCRProcessingError):
                extract_epub_text(epub_file.name)

    def test_epub_symlink_entry_is_rejected(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            link = zipfile.ZipInfo("META-INF/link")
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "../outside")
        with tempfile.NamedTemporaryFile(suffix=".epub") as epub_file:
            epub_file.write(output.getvalue())
            epub_file.flush()
            with self.assertRaises(OCRProcessingError):
                extract_epub_text(epub_file.name)

    def test_epub_excessive_entry_count_is_rejected(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            for index in range(10001):
                archive.writestr(f"item-{index}", "")
        with tempfile.NamedTemporaryFile(suffix=".epub") as epub_file:
            epub_file.write(output.getvalue())
            epub_file.flush()
            with self.assertRaises(OCRProcessingError):
                extract_epub_text(epub_file.name)

    def test_epub_expansion_limit_is_rejected(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("large.bin", b"x" * (100 * 1024 * 1024 + 1))
        with tempfile.NamedTemporaryFile(suffix=".epub") as epub_file:
            epub_file.write(output.getvalue())
            epub_file.flush()
            with self.assertRaises(OCRProcessingError):
                extract_epub_text(epub_file.name)

    def test_replaced_file_prevents_old_job_from_indexing(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(resource_file=resource_file, created_by=self.librarian)
        resource_file.is_active = False
        resource_file.save(update_fields=["is_active"])

        with patch("apps.document_processing.services.ocr_service.extract_pdf_text") as mock_extract, patch(
            "apps.document_processing.services.ocr_service.index_ocr_job"
        ) as mock_index:
            result = process_ocr_job(job)

        result.refresh_from_db()
        self.assertEqual(result.status, OCRJob.Status.FAILED)
        mock_extract.assert_not_called()
        mock_index.assert_not_called()

    def test_worker_marks_indexing_failed_on_unexpected_exception(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.librarian,
        )

        def fail_during_indexing(processed_job, lease_token=None):
            processed_job.status = OCRJob.Status.COMPLETED
            processed_job.indexing_status = OCRJob.IndexingStatus.PROCESSING
            processed_job.extracted_text = "OCR completed successfully"
            processed_job.save(update_fields=[
                "status",
                "indexing_status",
                "extracted_text",
            ])
            raise RuntimeError("Unexpected worker indexing error")

        with patch(
            "apps.document_processing.management.commands."
            "process_ocr_jobs.process_ocr_job",
            side_effect=fail_during_indexing,
        ):
            call_command("process_ocr_jobs", "--once")

        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.COMPLETED)
        self.assertEqual(
            job.indexing_status,
            OCRJob.IndexingStatus.FAILED,
        )
        self.assertIn("Unexpected worker indexing error", job.indexing_error)
        self.assertEqual(job.extracted_text, "OCR completed successfully")
        self.assertIsNone(job.lease_token)
        self.assertIsNone(job.heartbeat_at)

    def test_worker_continues_when_job_is_deleted_during_processing(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.librarian,
        )

        def delete_during_processing(processed_job, lease_token=None):
            OCRJob.objects.filter(pk=processed_job.pk).delete()

        with patch(
            "apps.document_processing.management.commands."
            "process_ocr_jobs.process_ocr_job",
            side_effect=delete_during_processing,
        ):
            call_command("process_ocr_jobs", "--once")

        self.assertFalse(OCRJob.objects.filter(pk=job.pk).exists())

    def test_deleted_resource_job_is_not_indexed(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(resource_file=resource_file, created_by=self.librarian)
        resource_file.delete()

        result = process_ocr_job(job)

        self.assertFalse(OCRJob.objects.filter(pk=job.pk).exists())

    def test_draft_resource_job_is_not_indexed(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(resource_file=resource_file, created_by=self.librarian)
        self.resource.status = Resource.Status.DRAFT
        self.resource.save(update_fields=["status"])

        with patch(
            "apps.document_processing.services.ocr_service.extract_pdf_text",
            return_value="Extracted draft text",
        ), patch(
            "apps.document_processing.services.ocr_service.index_ocr_job"
        ) as mock_index:
            result = process_ocr_job(job)

        result.refresh_from_db()
        self.assertEqual(result.status, OCRJob.Status.FAILED)
        mock_index.assert_not_called()

    def test_archived_resource_job_is_not_indexed(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(resource_file=resource_file, created_by=self.librarian)
        self.resource.status = Resource.Status.ARCHIVED
        self.resource.save(update_fields=["status"])

        with patch(
            "apps.document_processing.services.ocr_service.extract_pdf_text",
            return_value="Extracted archived text",
        ), patch(
            "apps.document_processing.services.ocr_service.index_ocr_job"
        ) as mock_index:
            result = process_ocr_job(job)

        result.refresh_from_db()
        self.assertEqual(result.status, OCRJob.Status.FAILED)
        mock_index.assert_not_called()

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

    def test_librarian_can_retry_failed_ocr_job(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.librarian,
            status=OCRJob.Status.FAILED,
            indexing_status=OCRJob.IndexingStatus.FAILED,
            error_message="Extraction failed",
            indexing_error="Qdrant unavailable",
            extracted_text="old text",
        )
        self.client.force_authenticate(user=self.librarian)

        response = self.client.post(
            f"/api/v1/ocr/{job.pk}/retry/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.PENDING)
        self.assertEqual(job.indexing_status, OCRJob.IndexingStatus.NOT_STARTED)
        self.assertEqual(job.error_message, "")
        self.assertEqual(job.indexing_error, "")
        self.assertEqual(job.extracted_text, "")
        self.assertTrue(
            AuditLog.objects.filter(
                action="OCR_JOB_RETRIED",
                target_id=str(job.pk),
            ).exists()
        )

    def test_regular_user_cannot_retry_ocr_job(self):
        resource_file = self.create_resource_file()
        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.librarian,
            status=OCRJob.Status.FAILED,
        )
        self.client.force_authenticate(user=self.user)

        response = self.client.post(
            f"/api/v1/ocr/{job.pk}/retry/",
            {},
            format="json",
        )

        self.assertEqual(response.status_code, 403)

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


class OCRConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.temp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_media.cleanup)

        self.media_settings = override_settings(MEDIA_ROOT=self.temp_media.name)
        self.media_settings.enable()
        self.addCleanup(self.media_settings.disable)

        self.librarian = User.objects.create_user(
            username="ocr_concurrency_librarian",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )

        self.resource = Resource.objects.create(
            title="OCR Concurrency Resource",
            created_by=self.librarian,
            status=Resource.Status.PUBLISHED,
        )

        uploaded_file = SimpleUploadedFile(
            "concurrency.pdf",
            b"Concurrency test file",
            content_type="application/pdf",
        )
        self.resource_file = ResourceFile.objects.create(
            resource=self.resource,
            file=uploaded_file,
            file_type="PDF",
            size_bytes=uploaded_file.size,
            sha256="b" * 64,
            version=1,
            is_active=True,
        )

    def run_concurrently(self, target):
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def runner():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                results.append(target())
            except Exception as exc:
                errors.append(exc)
            finally:
                close_old_connections()

        threads = [
            threading.Thread(target=runner),
            threading.Thread(target=runner),
        ]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join(timeout=30)

        self.assertFalse(
            any(thread.is_alive() for thread in threads),
            "A concurrency test thread did not finish.",
        )
        self.assertEqual(errors, [], f"Thread errors: {errors}")
        self.assertEqual(len(results), 2)
        return results

    def test_two_workers_cannot_claim_the_same_job(self):
        job = OCRJob.objects.create(resource_file=self.resource_file)

        def claim():
            return Command().claim_next_job()

        results = self.run_concurrently(claim)
        claimed = [result for result in results if result is not None]
        unclaimed = [result for result in results if result is None]

        self.assertEqual(len(claimed), 1)
        self.assertEqual(len(unclaimed), 1)
        self.assertEqual(claimed[0].pk, job.pk)

        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.PROCESSING)
        self.assertEqual(job.lease_token, claimed[0].lease_token)

    def test_concurrent_retry_requests_only_retry_once(self):
        job = OCRJob.objects.create(
            resource_file=self.resource_file,
            created_by=self.librarian,
            status=OCRJob.Status.FAILED,
            indexing_status=OCRJob.IndexingStatus.FAILED,
            error_message="Extraction failed",
            indexing_error="Indexing failed",
        )

        def retry():
            close_old_connections()
            user = User.objects.get(pk=self.librarian.pk)
            client = APIClient()
            client.force_authenticate(user=user)
            response = client.post(
                f"/api/v1/ocr/{job.pk}/retry/",
                {},
                format="json",
            )
            return response.status_code

        statuses = sorted(self.run_concurrently(retry))

        self.assertEqual(statuses, [200, 409])

        job.refresh_from_db()
        self.assertEqual(job.status, OCRJob.Status.PENDING)
        self.assertEqual(
            job.indexing_status,
            OCRJob.IndexingStatus.NOT_STARTED,
        )
        self.assertEqual(
            AuditLog.objects.filter(
                action="OCR_JOB_RETRIED",
                target_id=str(job.pk),
            ).count(),
            1,
        )
