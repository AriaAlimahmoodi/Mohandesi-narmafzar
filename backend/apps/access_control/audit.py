from apps.access_control.models import AuditLog


def record_audit_event(
    *,
    actor=None,
    action,
    target_type,
    target_id="",
    target_label="",
    result=AuditLog.Result.SUCCESS,
    source=AuditLog.Source.API,
    details=None,
):
    return AuditLog.objects.create(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else "",
        target_label=str(target_label)[:255],
        result=result,
        source=source,
        details=details or {},
    )
