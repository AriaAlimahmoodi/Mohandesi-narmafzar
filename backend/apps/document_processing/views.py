from django.http import Http404
from django.db import transaction
from django.shortcuts import get_object_or_404

from rest_framework import generics, status
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from apps.resources.models import ResourceFile
from apps.access_control.models import AccessGrant
from apps.access_control.services.permissions import can_access_resource
from apps.access_control.audit import record_audit_event

from .models import OCRJob
from .serializers import OCRJobCreateSerializer, OCRJobSerializer


class IsLibrarian(BasePermission):
    message = "Only librarians and administrators can access OCR operations."

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.is_active
            and request.user.is_librarian()
        )


class OCRJobCreateView(generics.CreateAPIView):
    serializer_class = OCRJobCreateSerializer
    permission_classes = [IsAuthenticated, IsLibrarian]

    def perform_create(self, serializer):
        resource_file = get_object_or_404(
            ResourceFile.objects.select_related("resource"),
            pk=self.kwargs["resource_file_id"],
            is_active=True,
            file_type__in=[
                ResourceFile.FileType.PDF,
                ResourceFile.FileType.EPUB,
            ],
        )
        if not can_access_resource(
            self.request.user,
            resource_file.resource,
            AccessGrant.Operation.MANAGE_RESOURCE,
        ):
            raise Http404

        serializer.save(
            resource_file=resource_file,
            created_by=self.request.user,
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)

        output_serializer = OCRJobSerializer(serializer.instance)

        return Response(
            output_serializer.data,
            status=status.HTTP_201_CREATED,
        )


class OCRJobDetailView(generics.RetrieveAPIView):
    queryset = OCRJob.objects.select_related(
        "resource_file",
        "resource_file__resource",
        "created_by",
    )
    serializer_class = OCRJobSerializer
    permission_classes = [IsAuthenticated, IsLibrarian]

    def get_object(self):
        job = super().get_object()
        if not can_access_resource(
            self.request.user,
            job.resource_file.resource,
            AccessGrant.Operation.MANAGE_RESOURCE,
        ):
            raise Http404
        return job


class OCRJobRetryView(generics.GenericAPIView):
    serializer_class = OCRJobSerializer
    permission_classes = [IsAuthenticated, IsLibrarian]
    queryset = OCRJob.objects.select_related(
        "resource_file",
        "resource_file__resource",
    )

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            # Lock the selected OCR job before checking its current state.
            self.queryset = self.get_queryset().select_for_update()
            job = self.get_object()

            if not can_access_resource(
                request.user,
                job.resource_file.resource,
                AccessGrant.Operation.MANAGE_RESOURCE,
            ):
                raise Http404

            if not job.resource_file.is_active:
                return Response(
                    {"detail": "The resource file is no longer active."},
                    status=status.HTTP_409_CONFLICT,
                )

            if (
                job.status != OCRJob.Status.FAILED
                and job.indexing_status != OCRJob.IndexingStatus.FAILED
            ):
                return Response(
                    {"detail": "Only failed OCR or indexing jobs can be retried."},
                    status=status.HTTP_409_CONFLICT,
                )

            job.status = OCRJob.Status.PENDING
            job.indexing_status = OCRJob.IndexingStatus.NOT_STARTED
            job.error_message = ""
            job.indexing_error = ""
            job.started_at = None
            job.completed_at = None
            job.extracted_text = ""
            job.lease_token = None
            job.heartbeat_at = None
            job.save(
                update_fields=[
                    "status",
                    "indexing_status",
                    "error_message",
                    "indexing_error",
                    "started_at",
                    "completed_at",
                    "extracted_text",
                    "lease_token",
                    "heartbeat_at",
                ]
            )

            record_audit_event(
                actor=request.user,
                action="OCR_JOB_RETRIED",
                target_type="OCRJob",
                target_id=job.pk,
                target_label=f"Resource file {job.resource_file_id}",
                source="API",
                details={
                    "resource_id": job.resource_file.resource_id,
                    "resource_file_id": job.resource_file_id,
                },
            )

            response_data = OCRJobSerializer(job).data

        return Response(response_data)
