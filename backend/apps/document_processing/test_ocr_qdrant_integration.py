import os
import uuid
import tempfile

import pymupdf

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings
from unittest.mock import patch

from qdrant_client import QdrantClient

from apps.document_processing.models import OCRJob
from apps.identity.models import User
from apps.resources.models import Resource, ResourceFile


@override_settings()
class OCRWorkerQdrantIntegrationTests(TransactionTestCase):
    databases = "__all__"

    def setUp(self):
        if os.getenv("RUN_QDRANT_INTEGRATION_TESTS") != "1":
            self.skipTest(
                "Set RUN_QDRANT_INTEGRATION_TESTS=1 to run this test."
            )

        from django.conf import settings

        self.temp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_media.cleanup)

        self.media_override = override_settings(
            MEDIA_ROOT=self.temp_media.name
        )
        self.media_override.enable()
        self.addCleanup(self.media_override.disable)

        self.collection_name = f"ocr_integration_{uuid.uuid4().hex[:16]}"

        self.qdrant = QdrantClient(url=settings.QDRANT_URL)

        self.collection_patch = patch(
            "apps.ai_search.services.vector_store.COLLECTION_NAME",
            self.collection_name,
        )
        self.collection_patch.start()
        self.addCleanup(self.collection_patch.stop)

        self.addCleanup(self.cleanup_qdrant_collection)

        self.user = User.objects.create_user(
            username=f"ocr_integration_{uuid.uuid4().hex[:8]}",
            password="TestPassword123",
            role=User.Role.LIBRARIAN,
        )

        self.resource = Resource.objects.create(
            title="OCR Qdrant Integration Test",
            created_by=self.user,
            status=Resource.Status.PUBLISHED,
        )

    def cleanup_qdrant_collection(self):
        if self.qdrant.collection_exists(self.collection_name):
            self.qdrant.delete_collection(self.collection_name)

    def test_worker_extracts_pdf_and_indexes_chunks_in_qdrant(self):
        pdf = pymupdf.open()
        page = pdf.new_page()

        expected_text = (
            "Digital Library integration testing verifies that the OCR "
            "worker extracts real PDF text and stores searchable document "
            "chunks with valid embedding vectors in Qdrant."
        )

        page.insert_textbox((72, 72, 540, 300), expected_text, fontsize=11)
        pdf_bytes = pdf.tobytes()
        pdf.close()

        uploaded_file = SimpleUploadedFile(
            "ocr-integration.pdf",
            pdf_bytes,
            content_type="application/pdf",
        )

        resource_file = ResourceFile.objects.create(
            resource=self.resource,
            file=uploaded_file,
            file_type=ResourceFile.FileType.PDF,
            size_bytes=len(pdf_bytes),
            sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            version=1,
            is_active=True,
            uploaded_by=self.user,
        )

        job = OCRJob.objects.create(
            resource_file=resource_file,
            created_by=self.user,
        )

        call_command("process_ocr_jobs", once=True)

        job.refresh_from_db()

        self.assertEqual(job.status, OCRJob.Status.COMPLETED)
        self.assertEqual(
            job.indexing_status,
            OCRJob.IndexingStatus.COMPLETED,
            job.indexing_error,
        )
        self.assertIn(" ".join(expected_text.split()), " ".join(job.extracted_text.split()))

        chunks = list(
            resource_file.ai_chunks.order_by("page_number", "chunk_index")
        )

        self.assertGreater(len(chunks), 0)

        for chunk in chunks:
            self.assertTrue(chunk.qdrant_point_id)
            self.assertIn(" ".join(expected_text.split()), " ".join(chunk.content.split()))

        qdrant_count = self.qdrant.count(
            collection_name=self.collection_name,
            exact=True,
        ).count

        self.assertEqual(qdrant_count, len(chunks))

        points, _ = self.qdrant.scroll(
            collection_name=self.collection_name,
            limit=100,
            with_payload=True,
            with_vectors=True,
        )

        self.assertEqual(len(points), len(chunks))

        for point in points:
            self.assertEqual(
                point.payload["resource_file_id"],
                resource_file.id,
            )
            self.assertEqual(
                point.payload["resource_id"],
                self.resource.id,
            )
            self.assertIn(" ".join(expected_text.split()), " ".join(point.payload["content"].split()))
            self.assertEqual(len(point.vector), 1024)
