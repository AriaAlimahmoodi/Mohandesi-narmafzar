from django.db import transaction
from django.shortcuts import get_object_or_404

from rest_framework import generics, serializers, status
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.access_control.api_permissions import IsSuperAdmin
from apps.access_control.audit import record_audit_event
from apps.access_control.models import (
    AccessGrant,
    AccessGroup,
    AccessGroupMembership,
)
from apps.access_control.serializers import (
    AccessGrantSerializer,
    AccessGroupSerializer,
)
from apps.identity.models import User


class AccessGroupListCreateView(generics.ListCreateAPIView):
    queryset = AccessGroup.objects.all().order_by("name")
    serializer_class = AccessGroupSerializer
    permission_classes = [IsSuperAdmin]

    @transaction.atomic
    def perform_create(self, serializer):
        group = serializer.save()

        record_audit_event(
            actor=self.request.user,
            action="ACCESS_GROUP_CREATED",
            target_type="AccessGroup",
            target_id=group.pk,
            target_label=group.name,
            details={
                "name": group.name,
                "is_active": group.is_active,
            },
        )


class AccessGroupDetailView(generics.RetrieveUpdateDestroyAPIView):
    queryset = AccessGroup.objects.all()
    serializer_class = AccessGroupSerializer
    permission_classes = [IsSuperAdmin]

    @transaction.atomic
    def perform_update(self, serializer):
        group = serializer.instance
        previous = {
            "name": group.name,
            "description": group.description,
            "is_active": group.is_active,
        }

        group = serializer.save()

        record_audit_event(
            actor=self.request.user,
            action="ACCESS_GROUP_UPDATED",
            target_type="AccessGroup",
            target_id=group.pk,
            target_label=group.name,
            details={
                "previous": previous,
                "new": {
                    "name": group.name,
                    "description": group.description,
                    "is_active": group.is_active,
                },
            },
        )

    @transaction.atomic
    def perform_destroy(self, instance):
        group_id = instance.pk
        group_name = instance.name

        record_audit_event(
            actor=self.request.user,
            action="ACCESS_GROUP_DELETED",
            target_type="AccessGroup",
            target_id=group_id,
            target_label=group_name,
            details={"name": group_name},
        )

        instance.delete()


class AccessGroupMembershipView(APIView):
    permission_classes = [IsSuperAdmin]

    @extend_schema(
        request=None,
        responses={
            201: inline_serializer(
                name="AccessGroupMembershipCreated",
                fields={
                    "detail": serializers.CharField(),
                    "group_id": serializers.IntegerField(),
                    "user_id": serializers.IntegerField(),
                },
            ),
            200: inline_serializer(
                name="AccessGroupMembershipAlreadyExists",
                fields={
                    "detail": serializers.CharField(),
                    "group_id": serializers.IntegerField(),
                    "user_id": serializers.IntegerField(),
                },
            ),
        },
    )
    @transaction.atomic
    def post(self, request, group_id, user_id):
        group = get_object_or_404(AccessGroup, pk=group_id)
        user = get_object_or_404(User, pk=user_id)

        membership, created = AccessGroupMembership.objects.get_or_create(
            group=group,
            user=user,
        )

        if created:
            record_audit_event(
                actor=request.user,
                action="ACCESS_GROUP_MEMBER_ADDED",
                target_type="AccessGroupMembership",
                target_id=membership.pk,
                target_label=f"{group.name} / {user.username}",
                details={
                    "group_id": group.pk,
                    "group_name": group.name,
                    "user_id": user.pk,
                    "username": user.username,
                },
            )

        return Response(
            {
                "detail": (
                    "Ø¹Ø¶ÙˆÛŒØª Ø§ÛŒØ¬Ø§Ø¯ Ø´Ø¯."
                    if created
                    else "Ø§ÛŒÙ† Ú©Ø§Ø±Ø¨Ø± Ø§Ø² Ù‚Ø¨Ù„ Ø¹Ø¶Ùˆ Ú¯Ø±ÙˆÙ‡ Ø§Ø³Øª."
                ),
                "group_id": group.id,
                "user_id": user.id,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @extend_schema(
        request=None,
        responses={204: None},
    )
    @transaction.atomic
    def delete(self, request, group_id, user_id):
        membership = get_object_or_404(
            AccessGroupMembership.objects.select_related("group", "user"),
            group_id=group_id,
            user_id=user_id,
        )

        group_id = membership.group_id
        group_name = membership.group.name
        user_id = membership.user_id
        username = membership.user.username
        membership_id = membership.pk

        record_audit_event(
            actor=request.user,
            action="ACCESS_GROUP_MEMBER_REMOVED",
            target_type="AccessGroupMembership",
            target_id=membership_id,
            target_label=f"{group_name} / {username}",
            details={
                "group_id": group_id,
                "group_name": group_name,
                "user_id": user_id,
                "username": username,
            },
        )

        membership.delete()

        return Response(status=status.HTTP_204_NO_CONTENT)


class AccessGrantListCreateView(generics.ListCreateAPIView):
    serializer_class = AccessGrantSerializer
    permission_classes = [IsSuperAdmin]

    def get_queryset(self):
        queryset = (
            AccessGrant.objects
            .select_related("user", "group", "resource", "collection", "created_by")
            .order_by("-created_at")
        )

        user_id = self.request.query_params.get("user")
        group_id = self.request.query_params.get("group")
        resource_id = self.request.query_params.get("resource")
        collection_id = self.request.query_params.get("collection")

        if user_id:
            queryset = queryset.filter(user_id=user_id)

        if group_id:
            queryset = queryset.filter(group_id=group_id)

        if resource_id:
            queryset = queryset.filter(resource_id=resource_id)

        if collection_id:
            queryset = queryset.filter(collection_id=collection_id)

        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        grant = serializer.save(created_by=self.request.user)

        record_audit_event(
            actor=self.request.user,
            action="ACCESS_GRANT_CREATED",
            target_type="AccessGrant",
            target_id=grant.pk,
            target_label=str(grant),
            details={
                "operation": grant.operation,
                "user_id": grant.user_id,
                "group_id": grant.group_id,
                "resource_id": grant.resource_id,
                "collection_id": grant.collection_id,
            },
        )


class AccessGrantDetailView(generics.RetrieveDestroyAPIView):
    queryset = AccessGrant.objects.select_related(
        "user",
        "group",
        "resource",
        "collection",
        "created_by",
    )
    serializer_class = AccessGrantSerializer
    permission_classes = [IsSuperAdmin]

    @transaction.atomic
    def perform_destroy(self, instance):
        grant_id = instance.pk
        grant_label = str(instance)

        record_audit_event(
            actor=self.request.user,
            action="ACCESS_GRANT_REVOKED",
            target_type="AccessGrant",
            target_id=grant_id,
            target_label=grant_label,
            details={
                "operation": instance.operation,
                "user_id": instance.user_id,
                "group_id": instance.group_id,
                "resource_id": instance.resource_id,
                "collection_id": instance.collection_id,
            },
        )

        instance.delete()
