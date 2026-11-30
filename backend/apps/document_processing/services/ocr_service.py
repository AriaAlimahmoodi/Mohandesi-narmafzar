
import logging
import posixpath
import stat
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

import pymupdf
import pytesseract
from django.utils import timezone
from PIL import Image

from apps.resources.models import ResourceFile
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


def extract_pdf_text(file_path, language="fas+eng", dpi=200):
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


def process_ocr_job(job):
    job.status = OCRJob.Status.PROCESSING
    job.started_at = timezone.now()
    job.completed_at = None
    job.error_message = ""
    job.extracted_text = ""
    job.indexing_status = OCRJob.IndexingStatus.NOT_STARTED
    job.indexing_error = ""

    job.save(
        update_fields=[
            "status",
            "started_at",
            "completed_at",
            "error_message",
            "extracted_text",
            "indexing_status",
            "indexing_error",
        ]
    )

    try:
        resource_file = job.resource_file

        if not resource_file.file:
            raise OCRProcessingError("No file is attached to this resource.")
        if resource_file.file_type == ResourceFile.FileType.PDF:
            extracted_text = extract_pdf_text(
                resource_file.file.path,
                language=job.language,
            )
        elif resource_file.file_type == ResourceFile.FileType.EPUB:
            extracted_text = extract_epub_text(resource_file.file.path)
        else:
            raise OCRProcessingError("Unsupported resource file type.")

        if not extracted_text.strip():
            raise OCRProcessingError(
                "No readable text could be extracted from this file."
            )

        job.extracted_text = extracted_text
        job.status = OCRJob.Status.COMPLETED
        job.completed_at = timezone.now()
        job.error_message = ""

        job.save(
            update_fields=[
                "extracted_text",
                "status",
                "completed_at",
                "error_message",
            ]
        )
        if resource_file.file_type == ResourceFile.FileType.EPUB:
            record_audit_event(
                actor=job.created_by,
                action="EPUB_TEXT_EXTRACTED",
                target_type="OCRJob",
                target_id=job.pk,
                target_label=f"Resource file {resource_file.pk}",
                source=AuditLog.Source.SYSTEM,
                details={
                    "resource_id": resource_file.resource_id,
                    "resource_file_id": resource_file.pk,
                },
            )

    except Exception as exc:
        logger.exception("OCR processing failed for job %s", job.pk)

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

        return job

    job.indexing_status = OCRJob.IndexingStatus.PROCESSING
    job.indexing_error = ""
    job.save(
        update_fields=[
            "indexing_status",
            "indexing_error",
        ]
    )

    try:
        indexed_count = index_ocr_job(job)

        job.indexing_status = OCRJob.IndexingStatus.COMPLETED
        job.indexing_error = ""

        logger.info(
            "OCR job %s indexed successfully: %s chunks",
            job.pk,
            indexed_count,
        )

    except Exception as exc:
        logger.exception(
            "Indexing failed for OCR job %s",
            job.pk,
        )

        job.indexing_status = OCRJob.IndexingStatus.FAILED
        job.indexing_error = str(exc)

    job.save(
        update_fields=[
            "indexing_status",
            "indexing_error",
        ]
    )

    return job
