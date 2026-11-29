from pathlib import Path

from django.db import transaction
from django.http import FileResponse, Http404
from drf_spectacular.utils import extend_schema
from drf_spectacular.types import OpenApiTypes
from rest_framework import generics, permissions
from rest_framework.views import APIView
from rest_framework.response import Response
from .search import search_resources
from .services import get_accessible_resources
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
    TagSerializer,
)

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



class ResourceDetailView(generics.RetrieveUpdateAPIView):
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

        ResourceActivity.objects.create(
            resource=resource,
            resource_title=resource.title,
            event_type=ResourceActivity.EventType.DOWNLOAD,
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

    def get(self, request):
        data = search_resources(user=request.user, params=request.query_params)
        return Response(data)
