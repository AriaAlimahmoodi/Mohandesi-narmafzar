
import logging
import shutil
import posixpath
import stat
import tempfile
import zipfile
import uuid
from django.db import transaction
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

import pymupdf
import pytesseract
from django.utils import timezone
from PIL import Image

from apps.resources.models import Resource, ResourceFile
from apps.document_processing.models import OCRJob
from apps.ai_search.services.indexing import (
    index_ocr_job,
)
from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog


logger = logging.getLogger(__name__)


class OCRProcessingError(Exception):
    pass


class _EPUBTextParser(HTMLParser):
    BLOCK_TAGS = {
        "address", "article", "blockquote", "br", "div", "h1", "h2",
        "h3", "h4", "h5", "h6", "li", "p", "section", "tr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.ignored_depth += 1
        elif not self.ignored_depth and tag in self.BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self.ignored_depth:
            self.ignored_depth -= 1
        elif not self.ignored_depth and tag in self.BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.ignored_depth:
            self.parts.append(data)


def _safe_epub_member_path(base_path, href):
    href = unquote(href)
    path = href.split("#", 1)[0].split("?", 1)[0]
    if not path or ":" in path or path.startswith(("/", "\\")):
        return None
    normalized = posixpath.normpath(posixpath.join(base_path, path))
    if normalized in (".", "..") or normalized.startswith("../"):
        return None
    return normalized


def extract_epub_text(file_path):
    file_path = Path(file_path)
    if not file_path.exists() or not file_path.is_file():
        raise OCRProcessingError("EPUB file does not exist.")
    if file_path.suffix.lower() != ".epub":
        raise OCRProcessingError("EPUB extraction requires an EPUB file.")

    max_entries = 10000
    max_uncompressed_size = 100 * 1024 * 1024

    try:
        with zipfile.ZipFile(file_path) as archive:
            entries = archive.infolist()
            if not entries or len(entries) > max_entries:
                raise OCRProcessingError("The EPUB archive is invalid or too large.")
            if sum(item.file_size for item in entries) > max_uncompressed_size:
                raise OCRProcessingError("The EPUB expands beyond the extraction limit.")
            if any(
                stat.S_ISLNK(item.external_attr >> 16)
                for item in entries
            ):
                raise OCRProcessingError("EPUB symbolic links are not supported.")
            if (
                entries[0].filename != "mimetype"
                or entries[0].compress_type != zipfile.ZIP_STORED
                or archive.read("mimetype") != b"application/epub+zip"
            ):
                raise OCRProcessingError("The EPUB mimetype declaration is invalid.")

            container = ElementTree.fromstring(
                archive.read("META-INF/container.xml")
            )
            rootfile = next(
                (
                    node.get("full-path")
                    for node in container.iter()
                    if node.tag.rsplit("}", 1)[-1] == "rootfile"
                ),
                None,
            )
            package_path = _safe_epub_member_path("", rootfile or "")
            if package_path is None:
                raise OCRProcessingError("The EPUB package path is invalid.")
            package = ElementTree.fromstring(archive.read(package_path))

            manifest = {}
            for node in package.iter():
                if node.tag.rsplit("}", 1)[-1] == "item":
                    item_id = node.get("id")
                    href = node.get("href")
                    media_type = node.get("media-type", "").lower()
                    member_path = _safe_epub_member_path(
                        posixpath.dirname(package_path), href or ""
                    )
                    if item_id and member_path and media_type in {
                        "application/xhtml+xml", "text/html",
                    }:
                        manifest[item_id] = member_path

            text_parts = []
            for node in package.iter():
                if node.tag.rsplit("}", 1)[-1] != "itemref":
                    continue
                member_path = manifest.get(node.get("idref"))
                if member_path is None:
                    continue
                try:
                    markup = archive.read(member_path).decode("utf-8", "replace")
                except KeyError:
                    continue
                parser = _EPUBTextParser()
                parser.feed(markup)
                text = " ".join("".join(parser.parts).split())
                if text:
                    text_parts.append(text)

            extracted = "\n\n".join(text_parts)
            if not extracted:
                raise OCRProcessingError("No readable text was found in the EPUB.")
            return extracted
    except OCRProcessingError:
        raise
    except (OSError, zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise OCRProcessingError("The EPUB archive could not be safely read.") from exc


def extract_pdf_text(file_path, language="fas+eng", dpi=250):
    file_path = Path(file_path)

    if not file_path.exists() or not file_path.is_file():
        raise OCRProcessingError("PDF file does not exist.")

    if file_path.suffix.lower() != ".pdf":
        raise OCRProcessingError("OCR currently supports PDF files only.")

    extracted_pages = []

    try:
        with pymupdf.open(file_path) as document:
            if document.is_encrypted:
                raise OCRProcessingError(
                    "Encrypted PDF files are not supported."
                )

            for page_number, page in enumerate(document, start=1):
                text = page.get_text("text").strip()

                if len(text) < 30:
                    pixmap = page.get_pixmap(
                        dpi=dpi,
                        colorspace=pymupdf.csRGB,
                        alpha=False,
                    )

                    image = Image.frombytes(
                        "RGB",
                        (pixmap.width, pixmap.height),
                        pixmap.samples,
                    )

                    text = pytesseract.image_to_string(
                        image,
                        lang=language,
                        config="--psm 3",
                    ).strip()

                if text:
                    extracted_pages.append(
                        f"--- Page {page_number} ---\n{text}"
                    )

    except OCRProcessingError:
        raise
    except Exception as exc:
        raise OCRProcessingError(
            f"PDF processing failed: {exc}"
        ) from exc

    return "\n\n".join(extracted_pages)




def process_ocr_job(job, lease_token=None):
    job_id = job.pk

    # Direct calls (for example, tests) may claim a pending job themselves.
    if lease_token is None:
        lease_token = uuid.uuid4()
        with transaction.atomic():
            locked_job = (
                OCRJob.objects.select_for_update()
                .filter(pk=job_id, status=OCRJob.Status.PENDING)
                .first()
            )
            if locked_job is None:
                return OCRJob.objects.filter(pk=job_id).first() or job

            now = timezone.now()
            locked_job.status = OCRJob.Status.PROCESSING
            locked_job.started_at = now
            locked_job.completed_at = None
            locked_job.error_message = ""
            locked_job.extracted_text = ""
            locked_job.indexing_status = OCRJob.IndexingStatus.NOT_STARTED
            locked_job.indexing_error = ""
            locked_job.lease_token = lease_token
            locked_job.heartbeat_at = now
            locked_job.save(update_fields=[
                "status", "started_at", "completed_at",
                "error_message", "extracted_text",
                "indexing_status", "indexing_error",
                "lease_token", "heartbeat_at",
            ])

    def get_owned_job():
        return OCRJob.objects.filter(
            pk=job_id,
            status__in=[
                OCRJob.Status.PROCESSING,
                OCRJob.Status.COMPLETED,
            ],
            lease_token=lease_token,
        ).first()

    def update_owned_job(**fields):
        updated = OCRJob.objects.filter(
            pk=job_id,
            status__in=[
                OCRJob.Status.PROCESSING,
                OCRJob.Status.COMPLETED,
            ],
            lease_token=lease_token,
        ).update(**fields)
        if not updated:
            return None
        return get_owned_job()

    current_job = get_owned_job()
    if current_job is None:
        return OCRJob.objects.filter(pk=job_id).first() or job

    def job_resource_is_indexable():
        return ResourceFile.objects.select_related("resource").filter(
            pk=current_job.resource_file_id,
            is_active=True,
            resource__status=Resource.Status.PUBLISHED,
        ).first()

    try:
        resource_file = job_resource_is_indexable()
        if resource_file is None:
            raise OCRProcessingError(
                "The resource file is no longer active or available for indexing."
            )

        if not resource_file.file:
            raise OCRProcessingError("No file is attached to this resource.")

        if resource_file.file_type == ResourceFile.FileType.PDF:
            file_suffix = ".pdf"
        elif resource_file.file_type == ResourceFile.FileType.EPUB:
            file_suffix = ".epub"
        else:
            raise OCRProcessingError("Unsupported resource file type.")

        with tempfile.TemporaryDirectory(prefix="library-ocr-") as temp_dir:
            temp_file_path = Path(temp_dir) / f"source{file_suffix}"

            with resource_file.file.open("rb") as source_file:
                with temp_file_path.open("wb") as destination_file:
                    shutil.copyfileobj(source_file, destination_file)

            if resource_file.file_type == ResourceFile.FileType.PDF:
                extracted_text = extract_pdf_text(
                    temp_file_path,
                    language=current_job.language,
                )
            else:
                extracted_text = extract_epub_text(temp_file_path)

        if not extracted_text.strip():
            raise OCRProcessingError(
                "No readable text could be extracted from this file."
            )

        current_job = update_owned_job(
            extracted_text=extracted_text,
            status=OCRJob.Status.COMPLETED,
            completed_at=timezone.now(),
            error_message="",
        )
        if current_job is None:
            return OCRJob.objects.filter(pk=job_id).first() or job

        if resource_file.file_type == ResourceFile.FileType.EPUB:
            record_audit_event(
                actor=current_job.created_by,
                action="EPUB_TEXT_EXTRACTED",
                target_type="OCRJob",
                target_id=current_job.pk,
                target_label=f"Resource file {resource_file.pk}",
                source=AuditLog.Source.SYSTEM,
                details={
                    "resource_id": resource_file.resource_id,
                    "resource_file_id": resource_file.pk,
                },
            )

    except Exception as exc:
        logger.exception("OCR processing failed for job %s", job_id)
        failed_job = update_owned_job(
            status=OCRJob.Status.FAILED,
            error_message=str(exc),
            completed_at=timezone.now(),
            lease_token=None,
            heartbeat_at=None,
        )
        return failed_job or OCRJob.objects.filter(pk=job_id).first() or job

    current_job = update_owned_job(
        indexing_status=OCRJob.IndexingStatus.PROCESSING,
        indexing_error="",
    )
    if current_job is None:
        return OCRJob.objects.filter(pk=job_id).first() or job

    try:
        if job_resource_is_indexable() is None:
            raise OCRProcessingError(
                "The resource file became unavailable before indexing."
            )

        indexed_count = index_ocr_job(current_job)
        logger.info(
            "OCR job %s indexed successfully: %s chunks",
            job_id,
            indexed_count,
        )
        indexing_fields = {
            "indexing_status": OCRJob.IndexingStatus.COMPLETED,
            "indexing_error": "",
            "lease_token": None,
            "heartbeat_at": None,
        }

    except Exception as exc:
        logger.exception("Indexing failed for OCR job %s", job_id)
        indexing_fields = {
            "indexing_status": OCRJob.IndexingStatus.FAILED,
            "indexing_error": str(exc),
            "lease_token": None,
            "heartbeat_at": None,
        }

    updated_job = update_owned_job(**indexing_fields)
    return updated_job or OCRJob.objects.filter(pk=job_id).first() or job
