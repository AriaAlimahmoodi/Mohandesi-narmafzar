from django.conf import settings
from django.db import models
from django.db.models import Q

from .validators import sha256


class Author(models.Model):
    name = models.CharField(max_length=255)
    normalized_name = models.CharField(
        max_length=255,
        db_index=True,
        blank=True,
    )

    def save(self, *args, **kwargs):
        self.normalized_name = " ".join(self.name.split()).casefold()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Category(models.Model):
    name = models.CharField(max_length=150, unique=True)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="children",
    )

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.CharField(max_length=100, unique=True)

    def __str__(self):
        return self.name


class Resource(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        PUBLISHED = "PUBLISHED", "Published"
        ARCHIVED = "ARCHIVED", "Archived"

    class AccessPolicy(models.TextChoices):
        PUBLIC = "PUBLIC", "Public"
        REGISTERED_ONLY = "REGISTERED_ONLY", "Registered only"
        SUBSCRIPTION_LIMITED = "SUBSCRIPTION_LIMITED", "Subscription limited"
        GROUP_SPECIFIC = "GROUP_SPECIFIC", "Group specific"
        CONFIDENTIAL = "CONFIDENTIAL", "Confidential"

    title = models.CharField(max_length=500)
    authors = models.ManyToManyField(
        Author,
        blank=True,
        related_name="resources",
    )
    tags = models.ManyToManyField(
        Tag,
        blank=True,
        related_name="resources",
    )
    publisher = models.CharField(max_length=255, blank=True)
    publication_year = models.PositiveIntegerField(null=True, blank=True)
    publication_year_calendar = models.CharField(
        max_length=12,
        choices=[
            ("GREGORIAN", "Gregorian"),
            ("JALALI", "Solar Hijri"),
        ],
        null=True,
        blank=True,
    )
    language = models.CharField(max_length=50, blank=True)
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="resources",
    )
    keywords = models.TextField(blank=True)
    description = models.TextField(blank=True)
    isbn = models.CharField(max_length=32, blank=True)
    cover_url = models.URLField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )
    access_policy = models.CharField(
        max_length=30,
        choices=AccessPolicy.choices,
        null=True,
        blank=True,
        default=None,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_resources",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        return self.title


class Collection(models.Model):
    name = models.CharField(max_length=200, unique=True)
    access_policy = models.CharField(
        max_length=30,
        choices=Resource.AccessPolicy.choices,
        default=Resource.AccessPolicy.PUBLIC,
    )
    description = models.TextField(blank=True)
    resources = models.ManyToManyField(
        Resource,
        blank=True,
        related_name="collections",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_collections",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class ResourceFile(models.Model):
    class FileType(models.TextChoices):
        PDF = "PDF", "PDF"
        EPUB = "EPUB", "EPUB"

    resource = models.ForeignKey(
        Resource,
        on_delete=models.PROTECT,
        related_name="files",
    )
    file = models.FileField(upload_to="resources/%Y/%m/")
    file_type = models.CharField(max_length=10, choices=FileType.choices)
    size_bytes = models.PositiveBigIntegerField(blank=True)
    sha256 = models.CharField(max_length=64, db_index=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="uploaded_resource_files",
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("resource", "version"),
                name="unique_resource_file_version",
            ),
            models.UniqueConstraint(
                fields=("resource",),
                condition=Q(is_active=True),
                name="one_active_file_per_resource",
            ),
            models.UniqueConstraint(
                fields=("sha256",),
                condition=~Q(sha256=""),
                name="unique_resource_file_sha256",
            ),
        ]

    def __str__(self):
        return f"{self.resource.title} v{self.version}"

    def save(self, *args, **kwargs):
        file_has_content = bool(self.file) and (
            not getattr(self.file, "_committed", True)
            or self.file.storage.exists(self.file.name)
        )

        if file_has_content and (
            not self.size_bytes or not self.sha256
        ):
            self.size_bytes = self.file.size
            self.sha256 = sha256(self.file)

        super().save(*args, **kwargs)

class ResourceActivity(models.Model):
    class EventType(models.TextChoices):
        VIEW = "VIEW", "View"
        DOWNLOAD = "DOWNLOAD", "Download"
        READ = "READ", "Read"

    resource = models.ForeignKey(
        Resource,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activities",
    )
    resource_title = models.CharField(max_length=500)
    event_type = models.CharField(
        max_length=10,
        choices=EventType.choices,
        db_index=True,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resource_activities",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=("event_type", "created_at")),
            models.Index(fields=("resource", "event_type")),
        ]

    def __str__(self):
        return f"{self.event_type} - {self.resource_title}"
