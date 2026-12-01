
from django import forms
from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import OuterRef, Subquery
from rest_framework.exceptions import ValidationError as DRFValidationError

from apps.document_processing.models import OCRJob
from apps.access_control.models import AuditLog
from apps.access_control.audit import record_audit_event
from .models import Author, Category, Collection, Resource, ResourceActivity, ResourceFile, Tag
from .services import (
    archive_resource,
    delete_resource,
    publish_resource,
    replace_resource_file,
)
from .validators import validate_resource_file, sha256 as calculate_sha256


class ResourceFileAdminForm(forms.ModelForm):
    class Meta:
        model = ResourceFile
        fields = "__all__"

    def clean_file(self):
        uploaded_file = self.cleaned_data.get("file")

        if not uploaded_file and self.instance.pk:
            return self.instance.file

        if not uploaded_file:
            raise DjangoValidationError("A resource file is required.")

        try:
            self.validated_file_type = validate_resource_file(uploaded_file)
        except DRFValidationError as exc:
            raise DjangoValidationError(exc.detail)

        return uploaded_file

    def save(self, commit=True):
        instance = super().save(commit=False)

        if "file" in self.changed_data or not instance.pk:
            instance.file_type = self.validated_file_type

        if commit:
            instance.save()
            self.save_m2m()

        return instance


class ResourceAdminForm(forms.ModelForm):
    new_file = forms.FileField(
        required=False,
        label="Upload new file version",
        help_text="PDF or EPUB, maximum size 250 MB.",
    )

    class Meta:
        model = Resource
        fields = "__all__"

    def clean_new_file(self):
        uploaded_file = self.cleaned_data.get("new_file")

        if not uploaded_file:
            return uploaded_file

        try:
            validate_resource_file(uploaded_file)
        except DRFValidationError as exc:
            raise DjangoValidationError(exc.detail)

        file_hash = calculate_sha256(uploaded_file)

        if ResourceFile.objects.filter(sha256=file_hash).exists():
            raise DjangoValidationError(
                "A resource with the same file content already exists."
            )

        return uploaded_file



class ResourceFileTypeFilter(admin.SimpleListFilter):
    title = "File type"
    parameter_name = "file_type"

    def lookups(self, request, model_admin):
        return (
            ("PDF", "PDF"),
            ("EPUB", "EPUB"),
        )

    def queryset(self, request, queryset):
        if not self.value():
            return queryset

        matching_resources = ResourceFile.objects.filter(
            resource_id=OuterRef("pk"),
            is_active=True,
            file_type=self.value(),
        ).values("resource_id")

        return queryset.filter(
            pk__in=Subquery(matching_resources)
        )


class ResourceOCRStatusFilter(admin.SimpleListFilter):
    title = "OCR processing status"
    parameter_name = "ocr_status"

    def lookups(self, request, model_admin):
        return (
            ("PENDING", "Pending"),
            ("PROCESSING", "Processing"),
            ("COMPLETED", "Completed"),
            ("FAILED", "Failed"),
            ("NO_JOB", "No OCR job"),
        )

    def queryset(self, request, queryset):
        latest_ocr_status = OCRJob.objects.filter(
            resource_file__resource_id=OuterRef("pk"),
            resource_file__is_active=True,
        ).order_by(
            "-created_at",
            "-pk",
        ).values("status")[:1]

        queryset = queryset.annotate(
            _latest_ocr_status=Subquery(latest_ocr_status)
        )

        if self.value() == "NO_JOB":
            return queryset.filter(_latest_ocr_status__isnull=True)

        if self.value():
            return queryset.filter(_latest_ocr_status=self.value())

        return queryset


class ResourceIndexingStatusFilter(admin.SimpleListFilter):
    title = "Vector indexing status"
    parameter_name = "indexing_status"

    def lookups(self, request, model_admin):
        return tuple(OCRJob.IndexingStatus.choices) + (("NO_JOB", "No job"),)

    def queryset(self, request, queryset):
        latest_indexing_status = OCRJob.objects.filter(
            resource_file__resource_id=OuterRef("pk"),
            resource_file__is_active=True,
        ).order_by("-created_at", "-pk").values("indexing_status")[:1]
        queryset = queryset.annotate(
            _latest_indexing_status=Subquery(latest_indexing_status)
        )
        if self.value() == "NO_JOB":
            return queryset.filter(_latest_indexing_status__isnull=True)
        if self.value():
            return queryset.filter(_latest_indexing_status=self.value())
        return queryset

@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    list_display = ("name", "normalized_name")
    search_fields = ("name",)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "parent")
    search_fields = ("name",)


@admin.register(Resource)
class ResourceAdmin(admin.ModelAdmin):
    form = ResourceAdminForm

    list_display = (
        "title",
        "status",
        "access_policy",
        "category",
        "created_by",
        "created_at",
    )

    list_filter = (
        "status",
        "access_policy",
        "category",
        "language",
        "publication_year",
        "publication_year_calendar",
        ResourceFileTypeFilter,
        ResourceOCRStatusFilter,
        ResourceIndexingStatusFilter,
    )

    search_fields = (
        "title", "publisher", "isbn", "keywords", "authors__name"
    )
    filter_horizontal = ("authors", "tags")
    readonly_fields = ("status",)
    actions = ("publish_selected_resources", "archive_selected_resources")

    def has_delete_permission(self, request, obj=None):
        return bool(
            request.user
            and request.user.is_active
            and request.user.is_super_admin()
        )

    @admin.action(description="Publish selected draft resources")
    def publish_selected_resources(self, request, queryset):
        succeeded = 0
        for resource in queryset:
            try:
                publish_resource(
                    resource_id=resource.pk,
                    user=request.user,
                    expected_updated_at=resource.updated_at,
                    source=AuditLog.Source.ADMIN,
                )
                succeeded += 1
            except DRFValidationError as exc:
                self.message_user(
                    request,
                    f"{resource.title}: {exc.detail}",
                    level=messages.ERROR,
                )
        if succeeded:
            self.message_user(
                request,
                f"Published {succeeded} resource(s).",
                level=messages.SUCCESS,
            )

    @admin.action(description="Archive selected published resources")
    def archive_selected_resources(self, request, queryset):
        succeeded = 0
        for resource in queryset:
            try:
                archive_resource(
                    resource_id=resource.pk,
                    user=request.user,
                    expected_updated_at=resource.updated_at,
                    source=AuditLog.Source.ADMIN,
                )
                succeeded += 1
            except DRFValidationError as exc:
                self.message_user(
                    request,
                    f"{resource.title}: {exc.detail}",
                    level=messages.ERROR,
                )
        if succeeded:
            self.message_user(
                request,
                f"Archived {succeeded} resource(s).",
                level=messages.SUCCESS,
            )

    def save_model(self, request, obj, form, change):
        previous_values = None

        if change:
            previous_values = (
                Resource.objects
                .filter(pk=obj.pk)
                .values("status", "access_policy", "title")
                .first()
            )

        super().save_model(request, obj, form, change)

        if not change:
            record_audit_event(
                actor=request.user,
                action="RESOURCE_CREATED",
                target_type="Resource",
                target_id=obj.pk,
                target_label=obj.title,
                source=AuditLog.Source.ADMIN,
            )
        elif previous_values:
            if previous_values["status"] != obj.status:
                record_audit_event(
                    actor=request.user,
                    action="RESOURCE_STATUS_CHANGED",
                    target_type="Resource",
                    target_id=obj.pk,
                    target_label=obj.title,
                    source=AuditLog.Source.ADMIN,
                    details={
                        "previous_status": previous_values["status"],
                        "new_status": obj.status,
                    },
                )

            if previous_values["access_policy"] != obj.access_policy:
                record_audit_event(
                    actor=request.user,
                    action="RESOURCE_ACCESS_POLICY_CHANGED",
                    target_type="Resource",
                    target_id=obj.pk,
                    target_label=obj.title,
                    source=AuditLog.Source.ADMIN,
                    details={
                        "previous_policy": previous_values["access_policy"],
                        "new_policy": obj.access_policy,
                    },
                )

        uploaded_file = form.cleaned_data.get("new_file")

        if uploaded_file:
            try:
                replace_resource_file(
                    resource_id=obj.pk,
                    user=request.user,
                    uploaded_file=uploaded_file,
                    source=AuditLog.Source.ADMIN,
                )
            except DRFValidationError as exc:
                raise DjangoValidationError(exc.detail)
    def delete_model(self, request, obj):
        delete_resource(
            resource_id=obj.pk,
            user=request.user,
            source=AuditLog.Source.ADMIN,
        )

    def delete_queryset(self, request, queryset):
        for resource_id in queryset.values_list("pk", flat=True):
            delete_resource(
                resource_id=resource_id,
                user=request.user,
                source=AuditLog.Source.ADMIN,
            )

@admin.register(ResourceFile)
class ResourceFileAdmin(admin.ModelAdmin):
    list_display = (
        "resource",
        "version",
        "file_type",
        "size_bytes",
        "is_active",
        "uploaded_by",
        "created_at",
    )

    list_filter = ("file_type", "is_active")
    search_fields = ("resource__title", "sha256")

    readonly_fields = (
        "resource",
        "file",
        "file_type",
        "size_bytes",
        "sha256",
        "version",
        "is_active",
        "uploaded_by",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):
    list_display = ("name", "access_policy", "is_active", "created_by", "created_at")
    list_filter = ("access_policy", "is_active")
    search_fields = ("name", "description")
    filter_horizontal = ("resources",)
    readonly_fields = ("created_at", "updated_at")

    def save_model(self, request, obj, form, change):
        previous_policy = None
        if change:
            previous_policy = Collection.objects.filter(pk=obj.pk).values_list(
                "access_policy", flat=True
            ).first()

        super().save_model(request, obj, form, change)

        if not change:
            record_audit_event(
                actor=request.user,
                action="COLLECTION_CREATED",
                target_type="Collection",
                target_id=obj.pk,
                target_label=obj.name,
                source=AuditLog.Source.ADMIN,
            )
        elif previous_policy != obj.access_policy:
            record_audit_event(
                actor=request.user,
                action="COLLECTION_ACCESS_POLICY_CHANGED",
                target_type="Collection",
                target_id=obj.pk,
                target_label=obj.name,
                source=AuditLog.Source.ADMIN,
                details={
                    "previous_policy": previous_policy,
                    "new_policy": obj.access_policy,
                },
            )

    def delete_model(self, request, obj):
        collection_id, collection_name = obj.pk, obj.name
        super().delete_model(request, obj)
        record_audit_event(
            actor=request.user,
            action="COLLECTION_DELETED",
            target_type="Collection",
            target_id=collection_id,
            target_label=collection_name,
            source=AuditLog.Source.ADMIN,
        )


@admin.register(ResourceActivity)
class ResourceActivityAdmin(admin.ModelAdmin):
    list_display = ("resource_title", "event_type", "user", "created_at")
    list_filter = ("event_type", "created_at")
    search_fields = ("resource_title",)
    readonly_fields = (
        "resource",
        "resource_title",
        "event_type",
        "user",
        "created_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
