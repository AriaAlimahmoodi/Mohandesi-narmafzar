from django.db import transaction
from django.urls import reverse
from rest_framework import serializers

from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog

from .models import Author, Category, Resource, ResourceFile
from .services import register_resource, replace_resource_file


class AuthorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Author
        fields = ("id", "name")


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ("id", "name", "parent")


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


class ResourceSerializer(serializers.ModelSerializer):
    authors = AuthorSerializer(many=True, read_only=True)

    author_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        source="authors",
        queryset=Author.objects.all(),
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
    file = serializers.FileField(write_only=True, required=False)

    class Meta:
        model = Resource
        fields = (
            "id",
            "title",
            "authors",
            "author_ids",
            "publisher",
            "publication_year",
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
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "created_at",
            "updated_at",
            "files",
        )

    def create(self, validated_data):
        uploaded = validated_data.pop("file", None)
        authors = validated_data.pop("authors", [])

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

        return resource

    @transaction.atomic
    def update(self, instance, validated_data):
        previous_status = instance.status
        previous_policy = instance.access_policy

        uploaded = validated_data.pop("file", None)
        authors = validated_data.pop("authors", None)

        for key, value in validated_data.items():
            setattr(instance, key, value)

        instance.save()

        if authors is not None:
            instance.authors.set(authors)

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