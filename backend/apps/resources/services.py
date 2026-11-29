from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Max
from django.utils import timezone
from rest_framework import serializers

from apps.access_control.models import AccessGrant, AccessGroupMembership, AuditLog
from apps.access_control.audit import record_audit_event
from apps.subscriptions.models import UserSubscription

from .models import Collection, Resource, ResourceFile
from .validators import validate_resource_file, sha256


def register_resource(*, user, resource_data, uploaded_file):
    file_type = validate_resource_file(uploaded_file)
    fingerprint = sha256(uploaded_file)

    if ResourceFile.objects.filter(sha256=fingerprint).exists():
        raise serializers.ValidationError({
            "file": "A resource with the same file content already exists."
        })

    stored_file_name = None
    file_storage = None

    try:
        with transaction.atomic():
            resource = Resource.objects.create(
                created_by=user,
                **resource_data,
            )

            new_file = ResourceFile(
                resource=resource,
                file_type=file_type,
                size_bytes=uploaded_file.size,
                sha256=fingerprint,
                version=1,
                is_active=True,
                uploaded_by=user,
            )

            new_file.file.save(
                uploaded_file.name,
                uploaded_file,
                save=False,
            )

            file_storage = new_file.file.storage
            stored_file_name = new_file.file.name

            new_file.save()

        record_audit_event(
            actor=user,
            action="RESOURCE_CREATED",
            target_type="Resource",
            target_id=resource.pk,
            target_label=resource.title,
            source=AuditLog.Source.API,
        )
        return resource

    except Exception as exc:
        if stored_file_name and file_storage:
            file_storage.delete(stored_file_name)

        if "unique_resource_file_sha256" in str(exc):
            raise serializers.ValidationError({
                "file": "A resource with the same file content already exists."
            }) from exc

        raise


def replace_resource_file(*, resource_id, user, uploaded_file, source=AuditLog.Source.API):
    file_type = validate_resource_file(uploaded_file)
    fingerprint = sha256(uploaded_file)

    stored_file_name = None
    file_storage = None

    try:
        with transaction.atomic():
            resource = (
                Resource.objects
                .select_for_update()
                .filter(pk=resource_id)
                .first()
            )

            if resource is None:
                raise serializers.ValidationError({
                    "resource": "Resource not found."
                })

            if ResourceFile.objects.filter(
                sha256=fingerprint
            ).exists():
                raise serializers.ValidationError({
                    "file": "A resource with the same file content already exists."
                })

            active_file = ResourceFile.objects.filter(
                resource=resource,
                is_active=True,
            ).first()

            latest_version = (
                ResourceFile.objects
                .filter(resource=resource)
                .aggregate(max_version=Max("version"))["max_version"]
                or 0
            )

            new_file = ResourceFile(
                resource=resource,
                file_type=file_type,
                size_bytes=uploaded_file.size,
                sha256=fingerprint,
                version=latest_version + 1,
                is_active=False,
                uploaded_by=user,
            )

            new_file.file.save(
                uploaded_file.name,
                uploaded_file,
                save=False,
            )

            file_storage = new_file.file.storage
            stored_file_name = new_file.file.name

            new_file.save()

            if active_file:
                active_file.is_active = False
                active_file.save(update_fields=["is_active"])

            new_file.is_active = True
            new_file.save(update_fields=["is_active"])

        record_audit_event(
            actor=user,
            action="RESOURCE_FILE_REPLACED",
            target_type="Resource",
            target_id=resource.pk,
            target_label=resource.title,
            source=source,
            details={
                "version": new_file.version,
                "file_type": new_file.file_type,
            },
        )
        return new_file

    except Exception as exc:
        if stored_file_name and file_storage:
            file_storage.delete(stored_file_name)

        if "unique_resource_file_sha256" in str(exc):
            raise serializers.ValidationError({
                "file": "A resource with the same file content already exists."
            }) from exc

        raise


def get_accessible_resources(user):
    queryset = (
        Resource.objects
        .prefetch_related("authors", "files")
        .select_related("category", "created_by")
    )

    authenticated = getattr(user, "is_authenticated", False)

    if authenticated and not user.is_active:
        return queryset.none()

    if authenticated and user.is_super_admin():
        return queryset

    queryset = queryset.filter(status=Resource.Status.PUBLISHED)

    collection_policy_aliases = {}
    policy_conditions = {}

    for policy in Resource.AccessPolicy.values:
        matching_collections = Collection.objects.filter(
            resources=OuterRef("pk"),
            is_active=True,
            access_policy=policy,
        )
        conflicting_collections = (
            Collection.objects
            .filter(resources=OuterRef("pk"), is_active=True)
            .exclude(access_policy=policy)
        )

        matching_alias = f"_has_collection_policy_{policy.lower()}"
        conflict_alias = f"_has_conflicting_policy_{policy.lower()}"

        collection_policy_aliases[matching_alias] = Exists(
            matching_collections
        )
        collection_policy_aliases[conflict_alias] = Exists(
            conflicting_collections
        )

        policy_conditions[policy] = (
            Q(access_policy=policy)
            | Q(
                access_policy__isnull=True,
                **{
                    matching_alias: True,
                    conflict_alias: False,
                },
            )
        )

    queryset = queryset.alias(**collection_policy_aliases)

    public_access = policy_conditions[Resource.AccessPolicy.PUBLIC]
    registered_access = policy_conditions[
        Resource.AccessPolicy.REGISTERED_ONLY
    ]

    if not authenticated:
        return queryset.filter(public_access).distinct()

    now = timezone.now()

    active_groups = AccessGroupMembership.objects.filter(
        user=user,
        group__is_active=True,
    ).values("group_id")

    valid_grants = (
        AccessGrant.objects
        .filter(operation=AccessGrant.Operation.VIEW_METADATA)
        .filter(
            Q(valid_from__isnull=True) | Q(valid_from__lte=now),
            Q(valid_until__isnull=True) | Q(valid_until__gt=now),
        )
        .filter(
            Q(resource_id=OuterRef("pk"))
            | Q(
                collection__resources=OuterRef("pk"),
                collection__is_active=True,
            )
        )
        .filter(
            Q(user=user)
            | Q(group_id__in=active_groups)
        )
    )

    valid_subscriptions = (
        UserSubscription.objects
        .filter(
            user=user,
            status=UserSubscription.Status.ACTIVE,
            start_date__lte=now,
            end_date__gt=now,
            plan__is_active=True,
        )
        .filter(
            Q(
                plan__resource_permissions__resource_id=OuterRef("pk"),
                plan__resource_permissions__operation=(
                    AccessGrant.Operation.VIEW_METADATA
                ),
            )
            | Q(
                plan__collection_permissions__collection__resources=OuterRef("pk"),
                plan__collection_permissions__collection__is_active=True,
                plan__collection_permissions__operation=(
                    AccessGrant.Operation.VIEW_METADATA
                ),
            )
        )
    )

    queryset = queryset.alias(
        _has_metadata_grant=Exists(valid_grants),
        _has_subscription_metadata=Exists(valid_subscriptions),
    )

    subscription_access = (
        policy_conditions[Resource.AccessPolicy.SUBSCRIPTION_LIMITED]
        & Q(_has_subscription_metadata=True)
    )

    return queryset.filter(
        public_access
        | registered_access
        | Q(_has_metadata_grant=True)
        | subscription_access
    ).distinct()
