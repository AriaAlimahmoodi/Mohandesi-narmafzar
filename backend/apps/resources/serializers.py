
from django.db import transaction
from django.urls import reverse
from rest_framework import serializers
from rest_framework.exceptions import APIException

from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog

from .models import (
    Author,
    Category,
    Collection,
    Resource,
    ResourceFile,
    Tag,
)
from .services import register_resource, replace_resource_file


class AuthorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Author
        fields = ("id", "name")


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ("id", "name", "parent")


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ("id", "name")


class CollectionSerializer(serializers.ModelSerializer):
    resource_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        source="resources",
        queryset=Resource.objects.all(),
        write_only=True,
        required=False,
    )

    class Meta:
        model = Collection
        fields = (
            "id",
            "name",
            "access_policy",
            "description",
            "resource_ids",
            "is_active",
            "created_by",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "created_by",
            "created_at",
            "updated_at",
        )


class ResourceFileSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = ResourceFile
        fields = (
            "id",
            "file_type",
            "size_bytes",
            "sha256",
            "version",
            "is_active",
            "created_at",
            "download_url",
        )

    def get_download_url(self, obj) -> str | None:
        request = self.context.get("request")

        if request is None:
            return None

        url = reverse(
            "resource-file-download",
            kwargs={
                "resource_id": obj.resource_id,
                "file_id": obj.id,
            },
        )

        return request.build_absolute_uri(url)


class ResourceVersionConflict(APIException):
    status_code = 409
    default_detail = "Resource version conflict."
    default_code = "resource_version_conflict"


class ResourceLifecycleSerializer(serializers.Serializer):
    expected_updated_at = serializers.DateTimeField(required=True)


class ResourceSerializer(serializers.ModelSerializer):
    authors = AuthorSerializer(many=True, read_only=True)

    author_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        source="authors",
        queryset=Author.objects.all(),
        write_only=True,
        required=False,
    )

    tags = TagSerializer(many=True, read_only=True)

    tag_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        source="tags",
        queryset=Tag.objects.all(),
        write_only=True,
        required=False,
    )

    category = CategorySerializer(read_only=True)

    category_id = serializers.PrimaryKeyRelatedField(
        source="category",
        queryset=Category.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )

    files = ResourceFileSerializer(many=True, read_only=True)

    file = serializers.FileField(
        write_only=True,
        required=False,
    )

    expected_updated_at = serializers.DateTimeField(
        write_only=True,
        required=False,
    )

    class Meta:
        model = Resource
        fields = (
            "id",
            "title",
            "authors",
            "author_ids",
            "tags",
            "tag_ids",
            "publisher",
            "publication_year",
            "publication_year_calendar",
            "language",
            "category",
            "category_id",
            "keywords",
            "description",
            "isbn",
            "cover_url",
            "status",
            "access_policy",
            "files",
            "file",
            "expected_updated_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "status",
            "created_at",
            "updated_at",
            "files",
        )

    def validate(self, attrs):
        if "status" in self.initial_data:
            raise serializers.ValidationError({
                "status": (
                    "Change resource status through the publish or archive endpoint."
                )
            })
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        uploaded = validated_data.pop("file", None)
        authors = validated_data.pop("authors", [])
        tags = validated_data.pop("tags", [])

        if not uploaded:
            raise serializers.ValidationError({
                "file": "A resource file is required."
            })

        resource = register_resource(
            user=self.context["request"].user,
            resource_data=validated_data,
            uploaded_file=uploaded,
        )

        resource.authors.set(authors)
        resource.tags.set(tags)

        return resource

    @transaction.atomic
    def update(self, instance, validated_data):
        expected_updated_at = validated_data.pop(
            "expected_updated_at",
            None,
        )

        if expected_updated_at is None:
            raise serializers.ValidationError({
                "expected_updated_at": (
                    "This field is required when updating a resource."
                )
            })

        instance = Resource.objects.select_for_update().get(pk=instance.pk)

        if instance.updated_at != expected_updated_at:
            raise ResourceVersionConflict(detail={
                "detail": (
                    "This resource was modified by another request. "
                    "Reload it before trying again."
                ),
                "current_updated_at": instance.updated_at.isoformat(),
            })

        previous_status = instance.status
        previous_policy = instance.access_policy

        uploaded = validated_data.pop("file", None)
        authors = validated_data.pop("authors", None)
        tags = validated_data.pop("tags", None)

        for key, value in validated_data.items():
            setattr(instance, key, value)

        instance.save()

        if authors is not None:
            instance.authors.set(authors)

        if tags is not None:
            instance.tags.set(tags)

        if previous_status != instance.status:
            record_audit_event(
                actor=self.context["request"].user,
                action="RESOURCE_STATUS_CHANGED",
                target_type="Resource",
                target_id=instance.pk,
                target_label=instance.title,
                source=AuditLog.Source.API,
                details={
                    "previous_status": previous_status,
                    "new_status": instance.status,
                },
            )

        if previous_policy != instance.access_policy:
            record_audit_event(
                actor=self.context["request"].user,
                action="RESOURCE_ACCESS_POLICY_CHANGED",
                target_type="Resource",
                target_id=instance.pk,
                target_label=instance.title,
                source=AuditLog.Source.API,
                details={
                    "previous_policy": previous_policy,
                    "new_policy": instance.access_policy,
                },
            )

        if uploaded:
            replace_resource_file(
                resource_id=instance.pk,
                user=self.context["request"].user,
                uploaded_file=uploaded,
            )

        return instance
