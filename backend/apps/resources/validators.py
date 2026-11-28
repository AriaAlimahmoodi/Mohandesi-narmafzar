import hashlib
import zipfile
from pathlib import Path

from rest_framework import serializers


MAX_RESOURCE_FILE_SIZE = 250 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024


def validate_resource_file(upload):
    if not upload:
        raise serializers.ValidationError(
            "A resource file is required."
        )

    if upload.size > MAX_RESOURCE_FILE_SIZE:
        raise serializers.ValidationError(
            "File size exceeds the 250 MB limit."
        )

    extension = Path(upload.name).suffix.lower()

    kind = {
        ".pdf": "PDF",
        ".epub": "EPUB",
    }.get(extension)

    if not kind:
        raise serializers.ValidationError(
            "Only PDF and EPUB files are allowed."
        )

    original_position = upload.tell()

    try:
        upload.seek(0)

        if kind == "PDF":
            header = upload.read(8)

            if not header.startswith(b"%PDF-"):
                raise serializers.ValidationError(
                    "The uploaded file is not a valid PDF."
                )

        elif kind == "EPUB":
            upload.seek(0)

            try:
                with zipfile.ZipFile(upload) as archive:
                    entries = archive.infolist()

                    if not entries:
                        raise serializers.ValidationError(
                            "The uploaded file is not a valid EPUB."
                        )

                    mimetype = entries[0]

                    if (
                        mimetype.filename != "mimetype"
                        or mimetype.compress_type != zipfile.ZIP_STORED
                        or archive.read("mimetype") != b"application/epub+zip"
                    ):
                        raise serializers.ValidationError(
                            "The uploaded file is not a valid EPUB."
                        )

            except (zipfile.BadZipFile, KeyError):
                raise serializers.ValidationError(
                    "The uploaded file is not a valid EPUB."
                )

    finally:
        upload.seek(original_position)

    return kind


def sha256(upload):
    original_position = upload.tell()
    digest = hashlib.sha256()

    try:
        upload.seek(0)

        for chunk in iter(
            lambda: upload.read(CHUNK_SIZE),
            b"",
        ):
            digest.update(chunk)

    finally:
        upload.seek(original_position)

    return digest.hexdigest()
