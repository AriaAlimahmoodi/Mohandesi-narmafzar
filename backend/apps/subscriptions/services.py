from django.db import transaction
from django.utils import timezone

from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog

from .models import UserSubscription


@transaction.atomic
def expire_due_subscriptions(*, now=None, user=None):
    now = now or timezone.now()
    due_subscriptions = UserSubscription.objects.select_for_update().filter(
        status=UserSubscription.Status.ACTIVE,
        end_date__lte=now,
    )
    if user is not None:
        due_subscriptions = due_subscriptions.filter(user=user)

    expired_count = 0
    for subscription in due_subscriptions.select_related("user", "plan"):
        subscription.status = UserSubscription.Status.EXPIRED
        subscription.save(update_fields=["status"])
        record_audit_event(
            actor=None,
            action="SUBSCRIPTION_EXPIRED",
            target_type="UserSubscription",
            target_id=subscription.pk,
            target_label=str(subscription),
            source=AuditLog.Source.SYSTEM,
            details={"end_date": subscription.end_date.isoformat()},
        )
        expired_count += 1

    return expired_count
