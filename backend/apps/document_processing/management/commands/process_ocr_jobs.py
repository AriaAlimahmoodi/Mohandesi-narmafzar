import logging
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.document_processing.models import OCRJob
from apps.document_processing.services.ocr_service import process_ocr_job


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process pending OCR jobs continuously or only once."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process at most one pending OCR job and exit.",
        )
        parser.add_argument(
            "--poll-interval",
            type=float,
            default=5.0,
            help="Seconds to wait when no pending job is available.",
        )

    def claim_next_job(self):
        with transaction.atomic():
            job = (
                OCRJob.objects
                .select_for_update(skip_locked=True)
                .filter(status=OCRJob.Status.PENDING)
                .order_by("created_at", "pk")
                .first()
            )

            if job is not None:
                job.status = OCRJob.Status.PROCESSING
                job.started_at = timezone.now()
                job.completed_at = None
                job.save(
                    update_fields=[
                        "status",
                        "started_at",
                        "completed_at",
                    ]
                )

            return job

    def handle(self, *args, **options):
        once = options["once"]
        poll_interval = options["poll_interval"]

        if poll_interval <= 0:
            raise CommandError("--poll-interval must be greater than zero.")

        self.stdout.write(self.style.SUCCESS("OCR worker started."))

        while True:
            job = self.claim_next_job()

            if job is None:
                if once:
                    self.stdout.write("No pending OCR jobs found.")
                    return

                time.sleep(poll_interval)
                continue

            self.stdout.write(f"Processing OCR job {job.pk}...")

            try:
                process_ocr_job(job)
                job.refresh_from_db()

                if job.status == OCRJob.Status.COMPLETED:
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"OCR job {job.pk} completed. "
                            f"Indexing status: {job.indexing_status}."
                        )
                    )
                else:
                    self.stdout.write(
                        self.style.ERROR(
                            f"OCR job {job.pk} failed: {job.error_message}"
                        )
                    )

            except Exception as exc:
                logger.exception(
                    "Unexpected error while processing OCR job %s",
                    job.pk,
                )

                job.refresh_from_db()

                if job.status == OCRJob.Status.PROCESSING:
                    job.status = OCRJob.Status.FAILED
                    job.error_message = str(exc)
                    job.completed_at = timezone.now()
                    job.save(
                        update_fields=[
                            "status",
                            "error_message",
                            "completed_at",
                        ]
                    )

                self.stdout.write(
                    self.style.ERROR(
                        f"Unexpected error for OCR job {job.pk}: {exc}"
                    )
                )

            if once:
                return
