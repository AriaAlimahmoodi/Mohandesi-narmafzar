from django.utils import timezone
from django.utils.dateparse import parse_datetime

from rest_framework import generics
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination

from apps.access_control.api_permissions import IsSuperAdmin
from apps.access_control.audit_serializers import AuditLogSerializer
from apps.access_control.models import AuditLog


class AuditLogPagination(PageNumberPagination):
    page_size = 50
    page_query_param = "page"


class AuditLogListView(generics.ListAPIView):
    serializer_class = AuditLogSerializer
    permission_classes = [IsSuperAdmin]
    pagination_class = AuditLogPagination

    def get_queryset(self):
        queryset = (
            AuditLog.objects
            .select_related("actor")
            .order_by("-created_at", "-id")
        )
        params = self.request.query_params

        actor = params.get("actor")
        if actor:
            try:
                actor_id = int(actor)
            except (TypeError, ValueError):
                raise ValidationError({"actor": "Actor must be an integer."})
            queryset = queryset.filter(actor_id=actor_id)

        action = params.get("action")
        if action:
            queryset = queryset.filter(action=action)

        target_type = params.get("target_type")
        if target_type:
            queryset = queryset.filter(target_type=target_type)

        parsed_dates = {}

        for parameter, lookup in (
            ("from", "created_at__gte"),
            ("to", "created_at__lte"),
        ):
            value = params.get(parameter)
            if value:
                parsed = parse_datetime(value)
                if parsed is None:
                    raise ValidationError({
                        parameter: (
                            "Use an ISO 8601 datetime, for example "
                            "2026-11-28T10:30:00Z."
                        )
                    })
                if timezone.is_naive(parsed):
                    parsed = timezone.make_aware(parsed)

                parsed_dates[parameter] = parsed
                queryset = queryset.filter(**{lookup: parsed})

        if (
            "from" in parsed_dates
            and "to" in parsed_dates
            and parsed_dates["from"] > parsed_dates["to"]
        ):
            raise ValidationError({
                "detail": "'from' datetime must not be later than 'to' datetime."
            })

        return queryset
