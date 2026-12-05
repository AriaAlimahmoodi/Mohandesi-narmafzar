import logging
import threading
import time
import uuid
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, models, transaction
from django.utils import timezone

from apps.document_processing.models import OCRJob
from apps.document_processing.services.ocr_service import process_ocr_job


logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL = 30
LEASE_TIMEOUT = timedelta(minutes=5)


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

    def recover_abandoned_jobs(self):
        cutoff = timezone.now() - LEASE_TIMEOUT
        with transaction.atomic():
            abandoned = list(
                OCRJob.objects.select_for_update(skip_locked=True).filter(
                    models.Q(heartbeat_at__lt=cutoff)
                    | models.Q(heartbeat_at__isnull=True, started_at__lt=cutoff)
                ).filter(
                    models.Q(status=OCRJob.Status.PROCESSING)
                    | models.Q(
                        status=OCRJob.Status.COMPLETED,
                        indexing_status=OCRJob.IndexingStatus.PROCESSING,
                    )
                )
            )
            for job in abandoned:
                if job.status == OCRJob.Status.PROCESSING:
                    job.status = OCRJob.Status.FAILED
                    job.error_message = (
                        "OCR worker lease expired; processing was interrupted."
                    )
                else:
                    job.indexing_status = OCRJob.IndexingStatus.FAILED
                    job.indexing_error = (
                        "OCR worker lease expired; indexing was interrupted."
                    )
                job.completed_at = timezone.now()
                job.lease_token = None
                job.heartbeat_at = None
                job.save(update_fields=[
                    "status", "error_message", "indexing_status",
                    "indexing_error", "completed_at",
                    "lease_token", "heartbeat_at",
                ])
        return len(abandoned)

    def claim_next_job(self):
        with transaction.atomic():
            job = (
                OCRJob.objects.select_for_update(skip_locked=True)
                .filter(status=OCRJob.Status.PENDING)
                .order_by("created_at", "pk")
                .first()
            )
            if job is not None:
                now = timezone.now()
                job.status = OCRJob.Status.PROCESSING
                job.started_at = now
                job.completed_at = None
                job.error_message = ""
                job.lease_token = uuid.uuid4()
                job.heartbeat_at = now
                job.save(update_fields=[
                    "status", "started_at", "completed_at",
                    "error_message", "lease_token", "heartbeat_at",
                ])
            return job

    def heartbeat(self, job_id, lease_token, stop_event):
        while not stop_event.wait(HEARTBEAT_INTERVAL):
            close_old_connections()
            try:
                OCRJob.objects.filter(
                    pk=job_id,
                    status__in=[
                        OCRJob.Status.PROCESSING,
                        OCRJob.Status.COMPLETED,
                    ],
                    lease_token=lease_token,
                ).update(heartbeat_at=timezone.now())
            except Exception:
                logger.exception("Heartbeat failed for OCR job %s", job_id)
            finally:
                close_old_connections()

    def handle(self, *args, **options):
        once = options["once"]
        poll_interval = options["poll_interval"]

        if poll_interval <= 0:
            raise CommandError("--poll-interval must be greater than zero.")

        self.stdout.write(self.style.SUCCESS("OCR worker started."))

        while True:
            recovered = self.recover_abandoned_jobs()
            if recovered:
                logger.warning("Recovered %s abandoned OCR jobs.", recovered)

            job = self.claim_next_job()
            if job is None:
                if once:
                    self.stdout.write("No pending OCR jobs found.")
                    return
                time.sleep(poll_interval)
                continue

            token = job.lease_token
            self.stdout.write(f"Processing OCR job {job.pk}...")

            stop_event = threading.Event()
            heartbeat_thread = threading.Thread(
                target=self.heartbeat,
                args=(job.pk, token, stop_event),
                daemon=True,
            )
            heartbeat_thread.start()

            try:
                process_ocr_job(job, lease_token=token)
                job.refresh_from_db()
                if job.status == OCRJob.Status.COMPLETED:
                    self.stdout.write(self.style.SUCCESS(
                        f"OCR job {job.pk} completed. "
                        f"Indexing status: {job.indexing_status}."
                    ))
                elif job.status == OCRJob.Status.FAILED:
                    self.stdout.write(self.style.ERROR(
                        f"OCR job {job.pk} failed: {job.error_message}"
                    ))
                else:
                    self.stdout.write(
                        f"OCR job {job.pk} is no longer owned by this worker."
                    )
            except OCRJob.DoesNotExist:
                self.stdout.write(self.style.WARNING(
                    f"OCR job {job.pk} was removed during processing."
                ))
            except Exception as exc:
                logger.exception(
                    "Unexpected error while processing OCR job %s", job.pk
                )
                with transaction.atomic():
                    owned_job = (
                        OCRJob.objects.select_for_update()
                        .filter(pk=job.pk, lease_token=token)
                        .filter(
                            models.Q(status=OCRJob.Status.PROCESSING)
                            | models.Q(
                                status=OCRJob.Status.COMPLETED,
                                indexing_status=OCRJob.IndexingStatus.PROCESSING,
                            )
                        )
                        .first()
                    )

                    if owned_job is not None:
                        if owned_job.status == OCRJob.Status.PROCESSING:
                            owned_job.status = OCRJob.Status.FAILED
                            owned_job.error_message = str(exc)
                        else:
                            owned_job.indexing_status = OCRJob.IndexingStatus.FAILED
                            owned_job.indexing_error = str(exc)

                        owned_job.completed_at = timezone.now()
                        owned_job.lease_token = None
                        owned_job.heartbeat_at = None
                        owned_job.save(update_fields=[
                            "status",
                            "error_message",
                            "indexing_status",
                            "indexing_error",
                            "completed_at",
                            "lease_token",
                            "heartbeat_at",
                        ])
                self.stdout.write(self.style.ERROR(
                    f"Unexpected error for OCR job {job.pk}: {exc}"
                ))
            finally:
                stop_event.set()
                heartbeat_thread.join(timeout=HEARTBEAT_INTERVAL + 5)

            if once:
                return
