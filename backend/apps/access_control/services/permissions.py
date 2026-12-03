from django.db.models import Q
from django.utils import timezone

from apps.access_control.models import AccessGrant, AccessGroupMembership
from apps.resources.models import Resource
from apps.subscriptions.models import UserSubscription


def _active_collection_ids(resource):
    return resource.collections.filter(
        is_active=True
    ).values_list("id", flat=True)


def _effective_access_policy(resource):
    if resource.access_policy:
        return resource.access_policy

    policies = list(
        resource.collections.filter(
            is_active=True
        ).values_list(
            "access_policy", flat=True
        ).distinct()
    )

    if len(policies) != 1:
        return None

    return policies[0]


def _has_valid_grant(user, resource, operation, now):
    if not getattr(user, "is_authenticated", False):
        return False

    grants = AccessGrant.objects.filter(
        operation=operation,
    ).filter(
        Q(resource=resource)
        | Q(collection_id__in=_active_collection_ids(resource))
    ).filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=now),
        Q(valid_until__isnull=True) | Q(valid_until__gt=now),
    )

    if grants.filter(user=user).exists():
        return True

    active_groups = AccessGroupMembership.objects.filter(
        user=user,
        group__is_active=True,
    ).values_list("group_id", flat=True)

    return grants.filter(group_id__in=active_groups).exists()


def can_access_resource(user, resource, operation):
    if operation not in AccessGrant.Operation.values:
        return False

    authenticated = getattr(user, "is_authenticated", False)

    if authenticated and not user.is_active:
        return False

    is_admin = (
        authenticated
        and getattr(user, "is_super_admin", lambda: False)()
    )

    if is_admin:
        return True

    now = timezone.now()

    if operation == AccessGrant.Operation.MANAGE_RESOURCE:
        if (
            authenticated
            and getattr(user, "is_librarian", lambda: False)()
            and resource.created_by_id == user.pk
        ):
            return True
        return _has_valid_grant(user, resource, operation, now)

    if resource.status == Resource.Status.DRAFT:
        if operation != AccessGrant.Operation.PREVIEW:
            return False

        if authenticated and getattr(user, "is_librarian", lambda: False)():
            if resource.created_by_id == user.pk:
                return True

            return _has_valid_grant(
                user,
                resource,
                AccessGrant.Operation.MANAGE_RESOURCE,
                now,
            )

        return False

    if resource.status != Resource.Status.PUBLISHED:
        return False

    policy = _effective_access_policy(resource)

    if policy is None:
        return False

    if (
        policy == Resource.AccessPolicy.PUBLIC
        and operation == AccessGrant.Operation.VIEW_METADATA
    ):
        return True

    if (
        policy == Resource.AccessPolicy.REGISTERED_ONLY
        and authenticated
        and operation == AccessGrant.Operation.VIEW_METADATA
    ):
        return True

    if _has_valid_grant(user, resource, operation, now):
        return True

    if (
        authenticated
        and policy == Resource.AccessPolicy.SUBSCRIPTION_LIMITED
    ):
        active_collections = resource.collections.filter(is_active=True)

        return UserSubscription.objects.filter(
            user=user,
            status=UserSubscription.Status.ACTIVE,
            start_date__lte=now,
            end_date__gt=now,
            plan__is_active=True,
        ).filter(
            Q(
                plan__resource_permissions__resource=resource,
                plan__resource_permissions__operation=operation,
            )
            | Q(
                plan__collection_permissions__collection__in=active_collections,
                plan__collection_permissions__operation=operation,
            )
        ).exists()

    return False
