import json
import logging
from pathlib import Path

from django.db import transaction
from django.http import FileResponse, Http404, StreamingHttpResponse
from drf_spectacular.utils import extend_schema, inline_serializer, OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from rest_framework import generics, permissions, serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.views import APIView
from rest_framework.response import Response
from .search import search_resources
from apps.access_control.audit import record_audit_event
from apps.access_control.models import AccessGrant
from apps.access_control.services.permissions import can_access_resource

from .models import Author, Category, Collection, Resource, ResourceActivity, ResourceFile, Tag
from .permissions import ResourceAccessPermission
from .serializers import (
    AuthorSerializer,
    CategorySerializer,
    CollectionSerializer,
    ResourceSerializer,
    ResourceLifecycleSerializer,
    TagSerializer,
)
from .services import (
    archive_resource,
    delete_resource,
    get_accessible_resources,
    publish_resource,
)


logger = logging.getLogger(__name__)

class AuthorListCreateView(generics.ListCreateAPIView):
    queryset = Author.objects.all().order_by("name")
    serializer_class = AuthorSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def perform_create(self, serializer):
        if not self.request.user.is_librarian():
            self.permission_denied(self.request)

        serializer.save()


class CategoryListCreateView(generics.ListCreateAPIView):
    queryset = Category.objects.all().order_by("name")
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    @transaction.atomic
    def perform_create(self, serializer):
        if not self.request.user.is_librarian():
            self.permission_denied(self.request)

        category = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="CATEGORY_CREATED",
            target_type="Category",
            target_id=category.pk,
            target_label=category.name,
            details={"name": category.name, "parent_id": category.parent_id},
        )


class ResourceListCreateView(generics.ListCreateAPIView):
    serializer_class = ResourceSerializer
    permission_classes = [ResourceAccessPermission]

    def get_queryset(self):
        return get_accessible_resources(self.request.user)



class ResourceDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ResourceSerializer
    permission_classes = [ResourceAccessPermission]

    def get_queryset(self):
        return get_accessible_resources(self.request.user)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        response = Response(serializer.data)

        if request.method == "GET":
            ResourceActivity.objects.create(
                resource=instance,
                resource_title=instance.title,
                event_type=ResourceActivity.EventType.VIEW,
                user=request.user if request.user.is_authenticated else None,
            )

        return response

    @transaction.atomic
    def perform_destroy(self, instance):
        if not self.request.user.is_super_admin():
            raise PermissionDenied(
                "Only a Super Admin can permanently delete resources."
            )
        delete_resource(resource_id=instance.pk, user=self.request.user)


class ResourceLifecycleView(generics.GenericAPIView):
    serializer_class = ResourceLifecycleSerializer
    permission_classes = [ResourceAccessPermission]

    def get_queryset(self):
        return get_accessible_resources(self.request.user)

    def action_response(self, resource):
        return Response(
            ResourceSerializer(
                resource,
                context=self.get_serializer_context(),
            ).data,
            status=status.HTTP_200_OK,
        )


class ResourcePublishView(ResourceLifecycleView):
    @transaction.atomic
    def post(self, request, *args, **kwargs):
        resource = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        resource = publish_resource(
            resource_id=resource.pk,
            user=request.user,
            expected_updated_at=serializer.validated_data[
                "expected_updated_at"
            ],
        )
        return self.action_response(resource)


class ResourceArchiveView(ResourceLifecycleView):
    @transaction.atomic
    def post(self, request, *args, **kwargs):
        resource = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        resource = archive_resource(
            resource_id=resource.pk,
            user=request.user,
            expected_updated_at=serializer.validated_data[
                "expected_updated_at"
            ],
        )
        return self.action_response(resource)


class BulkResourceRegistrationView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=inline_serializer(
            name="BulkResourceRegistrationRequest",
            fields={
                "items": serializers.ListField(
                    child=serializers.DictField()
                ),
            },
        ),
        responses=inline_serializer(
            name="BulkResourceRegistrationResponse",
            fields={
                "results": serializers.ListField(
                    child=inline_serializer(
                        name="BulkResourceRegistrationResult",
                        fields={
                            "index": serializers.IntegerField(),
                            "success": serializers.BooleanField(),
                            "error": serializers.JSONField(required=False),
                            "resource_id": serializers.IntegerField(required=False),
                        },
                    )
                ),
            },
        ),
        description="Register multiple resources and return an individual result for each item.",
    )
    def post(self, request):
        if not request.user.is_active or not request.user.is_librarian():
            self.permission_denied(request)

        raw_items = request.data.get("items")
        if isinstance(raw_items, str):
            try:
                raw_items = json.loads(raw_items)
            except (TypeError, ValueError) as exc:
                raise ValidationError({
                    "items": "Provide items as a JSON array."
                }) from exc
        if not isinstance(raw_items, list) or not raw_items:
            raise ValidationError({
                "items": "Provide a non-empty array of registration items."
            })

        results = []
        for index, raw_item in enumerate(raw_items):
            if not isinstance(raw_item, dict):
                item_result = {
                    "index": index,
                    "success": False,
                    "error": "Each registration item must be an object.",
                }
                record_audit_event(
                    actor=request.user,
                    action="RESOURCE_BULK_REGISTRATION_FAILED",
                    target_type="ResourceBatchItem",
                    target_id=index,
                    target_label=f"Bulk item {index}",
                    details=item_result,
                )
                results.append(item_result)
                continue

            item_data = dict(raw_item)
            file_key = item_data.pop("file_key", "")
            uploaded_file = request.FILES.get(file_key) if file_key else None
            item_data["file"] = uploaded_file
            serializer = ResourceSerializer(
                data=item_data,
                context={"request": request},
            )

            try:
                serializer.is_valid(raise_exception=True)
                resource = serializer.save()
            except ValidationError as exc:
                item_result = {
                    "index": index,
                    "success": False,
                    "error": exc.detail,
                }
                record_audit_event(
                    actor=request.user,
                    action="RESOURCE_BULK_REGISTRATION_FAILED",
                    target_type="ResourceBatchItem",
                    target_id=index,
                    target_label=f"Bulk item {index}",
                    details=item_result,
                )
            except Exception:
                logger.exception("Bulk resource item %s failed", index)
                item_result = {
                    "index": index,
                    "success": False,
                    "error": "Registration failed due to an internal error.",
                }
                record_audit_event(
                    actor=request.user,
                    action="RESOURCE_BULK_REGISTRATION_FAILED",
                    target_type="ResourceBatchItem",
                    target_id=index,
                    target_label=f"Bulk item {index}",
                    details=item_result,
                )
            else:
                item_result = {
                    "index": index,
                    "success": True,
                    "resource_id": resource.pk,
                }
                record_audit_event(
                    actor=request.user,
                    action="RESOURCE_BULK_REGISTERED",
                    target_type="Resource",
                    target_id=resource.pk,
                    target_label=resource.title,
                    details={"item_index": index},
                )

            results.append(item_result)

        return Response({"results": results}, status=status.HTTP_200_OK)


class ResourceFileDownloadView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        responses={
            200: OpenApiTypes.BINARY,
        },
        description="Download an accessible resource file.",
    )
    def get(self, request, resource_id, file_id):
        resource = Resource.objects.filter(pk=resource_id).first()

        if resource is None:
            raise Http404

        if not can_access_resource(
            request.user,
            resource,
            AccessGrant.Operation.DOWNLOAD,
        ):
            raise Http404

        resource_file = ResourceFile.objects.filter(
            pk=file_id,
            resource=resource,
            is_active=True,
        ).first()

        if resource_file is None:
            raise Http404

        try:
            file_handle = resource_file.file.open("rb")
        except (OSError, ValueError):
            raise Http404

        filename = Path(resource_file.file.name).name

        content_types = {
            ResourceFile.FileType.PDF: "application/pdf",
            ResourceFile.FileType.EPUB: "application/epub+zip",
        }

        response = FileResponse(
            file_handle,
            as_attachment=True,
            filename=filename,
            content_type=content_types.get(
                resource_file.file_type,
                "application/octet-stream",
            ),
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"

        ResourceActivity.objects.create(
            resource=resource,
            resource_title=resource.title,
            event_type=ResourceActivity.EventType.DOWNLOAD,
            user=request.user if request.user.is_authenticated else None,
        )

        return response


class ResourceFileReadView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        responses={
            200: OpenApiTypes.BINARY,
            206: OpenApiTypes.BINARY,
            416: OpenApiTypes.OBJECT,
        },
        description="Read an accessible resource file inline with single-range support.",
    )
    def get(self, request, resource_id, file_id):
        resource = Resource.objects.filter(pk=resource_id).first()
        if resource is None:
            raise Http404

        if not can_access_resource(
            request.user,
            resource,
            AccessGrant.Operation.READ,
        ):
            raise Http404

        resource_file = ResourceFile.objects.filter(
            pk=file_id,
            resource=resource,
            is_active=True,
        ).first()
        if resource_file is None:
            raise Http404

        try:
            file_size = resource_file.file.size
            file_handle = resource_file.file.open("rb")
        except (OSError, ValueError):
            raise Http404

        range_header = request.headers.get("Range")
        start = 0
        end = file_size - 1
        response_status = 200

        if range_header and range_header.startswith("bytes=") and "," not in range_header:
            try:
                range_value = range_header[6:].strip()
                first, last = range_value.split("-", 1)

                if not first:
                    suffix_length = int(last)
                    if suffix_length <= 0 or file_size == 0:
                        raise ValueError
                    start = max(file_size - suffix_length, 0)
                else:
                    start = int(first)
                    end = int(last) if last else file_size - 1

                if start < 0 or start >= file_size or end < start:
                    raise ValueError

                end = min(end, file_size - 1)
                response_status = 206
            except (ValueError, TypeError):
                file_handle.close()
                response = StreamingHttpResponse(status=416)
                response["Content-Range"] = f"bytes */{file_size}"
                response["Accept-Ranges"] = "bytes"
                response["Cache-Control"] = "private, no-store"
                response["X-Content-Type-Options"] = "nosniff"
                return response

        if response_status == 200:
            start = 0
            end = file_size - 1

        content_length = max(end - start + 1, 0)

        content_types = {
            ResourceFile.FileType.PDF: "application/pdf",
            ResourceFile.FileType.EPUB: "application/epub+zip",
        }

        def file_chunks():
            remaining = content_length
            try:
                file_handle.seek(start)
                while remaining > 0:
                    chunk = file_handle.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                file_handle.close()

        response = StreamingHttpResponse(
            file_chunks(),
            status=response_status,
            content_type=content_types.get(
                resource_file.file_type,
                "application/octet-stream",
            ),
        )
        response._resource_closers.append(file_handle.close)
        response["Content-Disposition"] = "inline"
        response["Content-Length"] = str(content_length)
        response["Accept-Ranges"] = "bytes"
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"

        if response_status == 206:
            response["Content-Range"] = (
                f"bytes {start}-{end}/{file_size}"
            )

        ResourceActivity.objects.create(
            resource=resource,
            resource_title=resource.title,
            event_type=ResourceActivity.EventType.READ,
            user=request.user if request.user.is_authenticated else None,
        )

        return response

class TaxonomyAuditMixin:
    @staticmethod
    def _audit_snapshot(instance):
        snapshot = {"name": instance.name}

        if hasattr(instance, "parent_id"):
            snapshot["parent_id"] = instance.parent_id

        for field in ("access_policy", "description", "is_active"):
            if hasattr(instance, field):
                snapshot[field] = getattr(instance, field)

        if hasattr(instance, "resources"):
            snapshot["resource_ids"] = list(
                instance.resources.order_by("pk").values_list("pk", flat=True)
            )

        return snapshot

    @transaction.atomic
    def perform_update(self, serializer):
        instance = serializer.instance
        previous = self._audit_snapshot(instance)
        instance = serializer.save()
        model_name = instance.__class__.__name__

        record_audit_event(
            actor=self.request.user,
            action=f"{model_name.upper()}_UPDATED",
            target_type=model_name,
            target_id=instance.pk,
            target_label=instance.name,
            details={
                "previous": previous,
                "new": self._audit_snapshot(instance),
            },
        )

    @transaction.atomic
    def perform_destroy(self, instance):
        model_name = instance.__class__.__name__
        snapshot = self._audit_snapshot(instance)

        record_audit_event(
            actor=self.request.user,
            action=f"{model_name.upper()}_DELETED",
            target_type=model_name,
            target_id=instance.pk,
            target_label=instance.name,
            details=snapshot,
        )
        instance.delete()


class TagListCreateView(generics.ListCreateAPIView):
    queryset = Tag.objects.all().order_by("name")
    serializer_class = TagSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    @transaction.atomic
    def perform_create(self, serializer):
        if not self.request.user.is_librarian():
            self.permission_denied(self.request)

        tag = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="TAG_CREATED",
            target_type="Tag",
            target_id=tag.pk,
            target_label=tag.name,
            details={"name": tag.name},
        )


class TagDetailView(TaxonomyAuditMixin, generics.RetrieveUpdateDestroyAPIView):
    queryset = Tag.objects.all()
    serializer_class = TagSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def check_permissions(self, request):
        if request.method not in permissions.SAFE_METHODS:
            if not request.user.is_authenticated or not request.user.is_librarian():
                self.permission_denied(request)
        super().check_permissions(request)


class CollectionListCreateView(generics.ListCreateAPIView):
    serializer_class = CollectionSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        queryset = Collection.objects.select_related("created_by").prefetch_related("resources")
        if self.request.user.is_authenticated and self.request.user.is_librarian():
            return queryset
        return queryset.filter(is_active=True)

    @transaction.atomic
    def perform_create(self, serializer):
        if not self.request.user.is_librarian():
            self.permission_denied(self.request)

        collection = serializer.save(created_by=self.request.user)
        record_audit_event(
            actor=self.request.user,
            action="COLLECTION_CREATED",
            target_type="Collection",
            target_id=collection.pk,
            target_label=collection.name,
            details=TaxonomyAuditMixin._audit_snapshot(collection),
        )


class CollectionDetailView(TaxonomyAuditMixin, generics.RetrieveUpdateDestroyAPIView):
    serializer_class = CollectionSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def get_queryset(self):
        queryset = Collection.objects.select_related("created_by").prefetch_related("resources")
        if self.request.user.is_authenticated and self.request.user.is_librarian():
            return queryset
        return queryset.filter(is_active=True)

    def check_permissions(self, request):
        if request.method not in permissions.SAFE_METHODS:
            if not request.user.is_authenticated or not request.user.is_librarian():
                self.permission_denied(request)
        super().check_permissions(request)


class CategoryDetailView(TaxonomyAuditMixin, generics.RetrieveUpdateDestroyAPIView):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly]

    def check_permissions(self, request):
        if request.method not in permissions.SAFE_METHODS:
            if not request.user.is_authenticated or not request.user.is_librarian():
                self.permission_denied(request)
        super().check_permissions(request)


class ResourceSearchView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        parameters=[
            OpenApiParameter("q", OpenApiTypes.STR, description="Search query"),
            OpenApiParameter("page", OpenApiTypes.INT, description="Page number"),
            OpenApiParameter("page_size", OpenApiTypes.INT, description="Results per page"),
            OpenApiParameter("status", OpenApiTypes.STR),
            OpenApiParameter("ocr_status", OpenApiTypes.STR),
            OpenApiParameter("indexing_status", OpenApiTypes.STR),
            OpenApiParameter("access_status", OpenApiTypes.STR),
            OpenApiParameter("sort", OpenApiTypes.STR),
        ],
        responses={
            200: inline_serializer(
                name="ResourceSearchResponse",
                fields={
                    "query": serializers.CharField(),
                    "count": serializers.IntegerField(),
                    "page": serializers.IntegerField(),
                    "page_size": serializers.IntegerField(),
                    "total_pages": serializers.IntegerField(),
                    "results": serializers.ListField(
                        child=inline_serializer(
                            name="ResourceSearchResult",
                            fields={
                                "id": serializers.IntegerField(),
                                "title": serializers.CharField(),
                                "authors": serializers.ListField(
                                    child=serializers.CharField()
                                ),
                                "publisher": serializers.CharField(allow_null=True),
                                "publication_year": serializers.IntegerField(allow_null=True),
                                "publication_year_calendar": serializers.CharField(allow_null=True),
                                "language": serializers.CharField(allow_null=True),
                                "category": serializers.JSONField(allow_null=True),
                                "format": serializers.CharField(allow_null=True),
                                "access_status": serializers.CharField(),
                                "permissions": serializers.JSONField(),
                                "snippet": serializers.CharField(),
                                "resource_file_id": serializers.IntegerField(allow_null=True),
                            },
                        )
                    ),
                    "suggestions": serializers.ListField(
                        child=serializers.CharField()
                    ),
                    "spelling_suggestions": serializers.ListField(
                        child=serializers.JSONField()
                    ),
                },
            ),
            400: OpenApiTypes.OBJECT,
        },
        description="Search accessible resources using metadata and readable OCR text.",
    )
    def get(self, request):
        data = search_resources(user=request.user, params=request.query_params)
        return Response(data)
