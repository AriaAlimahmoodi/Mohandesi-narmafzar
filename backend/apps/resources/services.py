import logging

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Max
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.access_control.models import AccessGrant, AccessGroupMembership, AuditLog
from apps.access_control.audit import record_audit_event
from apps.subscriptions.models import UserSubscription

from .models import Collection, Resource, ResourceFile
from .validators import validate_resource_file, sha256


logger = logging.getLogger(__name__)


def register_resource(*, user, resource_data, uploaded_file):
    file_type = None
    fingerprint = None

    if uploaded_file is not None:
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
            if uploaded_file is not None:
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

            if active_file:
                from apps.ai_search.models import ResourceChunk

                ResourceChunk.objects.filter(
                    resource_file=active_file
                ).delete()

        if active_file:
            def cleanup_old_vector_points():
                try:
                    from apps.ai_search.services.vector_store import QdrantService

                    QdrantService().delete_resource_points(active_file.pk)
                except Exception:
                    logger.exception(
                        "Failed to clean Qdrant points for replaced resource file %s",
                        active_file.pk,
                    )

            transaction.on_commit(cleanup_old_vector_points)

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


def _locked_resource(resource_id):
    resource = (
        Resource.objects.select_for_update().filter(pk=resource_id).first()
    )
    if resource is None:
        raise serializers.ValidationError({"resource": "Resource not found."})
    return resource


def _check_resource_version(resource, expected_updated_at):
    if resource.updated_at != expected_updated_at:
        raise serializers.ValidationError({
            "expected_updated_at": (
                "This resource was modified by another request. "
                "Reload it before continuing."
            ),
            "current_updated_at": resource.updated_at.isoformat(),
        })


def validate_resource_for_publication(resource):
    errors = {}

    if not resource.title.strip():
        errors["title"] = "A non-empty title is required for publication."

    if resource.access_policy not in Resource.AccessPolicy.values:
        errors["access_policy"] = "Choose a valid access policy before publication."

    active_file = ResourceFile.objects.filter(
        resource=resource,
        is_active=True,
    ).first()
    if active_file is None:
        errors["file"] = "An active resource file is required for publication."
    else:
        file_opened = False
        try:
            if not active_file.file or not active_file.file.storage.exists(
                active_file.file.name
            ):
                raise serializers.ValidationError("The active file is missing.")

            active_file.file.open("rb")
            file_opened = True
            detected_type = validate_resource_file(active_file.file)
            actual_size = active_file.file.size
            actual_sha256 = sha256(active_file.file)
            if detected_type != active_file.file_type:
                errors["file"] = "The stored file type does not match its content."
            elif actual_size != active_file.size_bytes:
                errors["file"] = "The stored file size does not match its metadata."
            elif actual_sha256 != active_file.sha256:
                errors["file"] = "The stored file integrity check failed."
        except serializers.ValidationError as exc:
            errors["file"] = exc.detail
        except (OSError, ValueError) as exc:
            errors["file"] = f"The active file could not be validated: {exc}"
        finally:
            if file_opened:
                active_file.file.close()

    if errors:
        raise serializers.ValidationError(errors)


@transaction.atomic
def publish_resource(
    *, resource_id, user, expected_updated_at, source=AuditLog.Source.API
):
    resource = _locked_resource(resource_id)
    if resource.status == Resource.Status.PUBLISHED:
        raise serializers.ValidationError({
            "status": "This resource is already published."
        })
    if resource.status != Resource.Status.DRAFT:
        raise serializers.ValidationError({
            "status": "Only draft resources can be published."
        })

    _check_resource_version(resource, expected_updated_at)
    validate_resource_for_publication(resource)

    previous_status = resource.status
    resource.status = Resource.Status.PUBLISHED
    resource.save(update_fields=["status", "updated_at"])
    record_audit_event(
        actor=user,
        action="RESOURCE_PUBLISHED",
        target_type="Resource",
        target_id=resource.pk,
        target_label=resource.title,
        source=source,
        details={"previous_status": previous_status},
    )
    return resource


@transaction.atomic
def archive_resource(
    *, resource_id, user, expected_updated_at, source=AuditLog.Source.API
):
    resource = _locked_resource(resource_id)
    if resource.status == Resource.Status.ARCHIVED:
        return resource
    if resource.status != Resource.Status.PUBLISHED:
        raise serializers.ValidationError({
            "status": "Only published resources can be archived."
        })

    _check_resource_version(resource, expected_updated_at)
    resource.status = Resource.Status.ARCHIVED
    resource.save(update_fields=["status", "updated_at"])
    record_audit_event(
        actor=user,
        action="RESOURCE_ARCHIVED",
        target_type="Resource",
        target_id=resource.pk,
        target_label=resource.title,
        source=source,
        details={"previous_status": Resource.Status.PUBLISHED},
    )
    return resource


@transaction.atomic
def delete_resource(
    *, resource_id, user, source=AuditLog.Source.API
):
    if not getattr(user, "is_super_admin", lambda: False)():
        raise PermissionDenied(
            "Only a Super Admin can permanently delete resources."
        )

    resource = _locked_resource(resource_id)
    files = list(ResourceFile.objects.filter(resource=resource))
    file_snapshots = [
        {
            "id": item.pk,
            "version": item.version,
            "file_type": item.file_type,
            "sha256": item.sha256,
        }
        for item in files
    ]

    vector_cleanup_failed = False
    if files:
        from apps.ai_search.services.vector_store import QdrantService

        vector_store = QdrantService()
        for resource_file in files:
            try:
                vector_store.delete_resource_points(resource_file.pk)
            except Exception:
                vector_cleanup_failed = True
                logger.exception(
                    "Failed to clean Qdrant points for resource file %s",
                    resource_file.pk,
                )

    record_audit_event(
        actor=user,
        action="RESOURCE_DELETED",
        target_type="Resource",
        target_id=resource.pk,
        target_label=resource.title,
        source=source,
        details={
            "title": resource.title,
            "status": resource.status,
            "file_ids": [item["id"] for item in file_snapshots],
            "files": file_snapshots,
            "vector_cleanup_failed": vector_cleanup_failed,
        },
    )

    stored_files = [
        (resource_file.file.storage, resource_file.file.name)
        for resource_file in files
        if resource_file.file
    ]
    for resource_file in files:
        resource_file.delete()
    resource.delete()

    def remove_stored_files():
        for storage, name in stored_files:
            try:
                storage.delete(name)
            except Exception:
                logger.exception("Failed to remove stored resource file %s", name)

    transaction.on_commit(remove_stored_files)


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

    all_resources = queryset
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

    visible_resources = queryset.filter(
        public_access
        | registered_access
        | Q(_has_metadata_grant=True)
        | subscription_access
    ).distinct()

    if not user.is_librarian():
        return visible_resources

    now = timezone.now()
    active_groups = AccessGroupMembership.objects.filter(
        user=user,
        group__is_active=True,
    ).values("group_id")
    management_grants = (
        AccessGrant.objects
        .filter(operation=AccessGrant.Operation.MANAGE_RESOURCE)
        .filter(
            Q(valid_from__isnull=True) | Q(valid_from__lte=now),
            Q(valid_until__isnull=True) | Q(valid_until__gt=now),
        )
        .filter(Q(user=user) | Q(group_id__in=active_groups))
    )
    managed_ids = set(
        management_grants.filter(
            resource__isnull=False
        ).values_list("resource_id", flat=True)
    )
    collection_grant_ids = management_grants.filter(
        collection__isnull=False
    ).values("collection_id")
    managed_ids.update(
        Resource.objects.filter(
            collections__is_active=True,
            collections__id__in=collection_grant_ids,
        ).values_list("pk", flat=True)
    )

    return all_resources.filter(
        Q(pk__in=visible_resources.values("pk"))
        | Q(created_by=user)
        | Q(pk__in=managed_ids)
    ).distinct()
