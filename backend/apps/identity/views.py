from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import generics, permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from apps.access_control.api_permissions import IsSuperAdmin
from apps.access_control.audit import record_audit_event
from apps.access_control.models import AuditLog

from .models import User
from .serializers import (
    RegisterSerializer,
    MeSerializer,
    LibraryTokenSerializer,
    PasswordChangeSerializer,
)
from .admin_serializers import (
    AdminUserSerializer,
    AdminUserCreateSerializer,
    AdminUserStatusSerializer,
)


class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "registration"


class LoginView(TokenObtainPairView):
    serializer_class = LibraryTokenSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"


class PasswordChangeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=PasswordChangeSerializer,
        responses={
            200: inline_serializer(
                name="PasswordChangeResponse",
                fields={"detail": serializers.CharField()},
            ),
        },
    )
    def post(self, request):
        serializer = PasswordChangeSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        user = request.user
        with transaction.atomic():
            user.set_password(serializer.validated_data["new_password"])
            user.save(update_fields=["password"])

            outstanding_tokens = OutstandingToken.objects.filter(user=user)
            for outstanding in outstanding_tokens:
                BlacklistedToken.objects.get_or_create(token=outstanding)

            record_audit_event(
                actor=user,
                action="PASSWORD_CHANGED",
                target_type="User",
                target_id=user.pk,
                target_label=user.display_name or user.username,
                source=AuditLog.Source.API,
            )

        return Response({"detail": "Password changed successfully."})


class LogoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        request=inline_serializer(
            name="LogoutRequest",
            fields={"refresh": serializers.CharField()},
        ),
        responses={
            200: inline_serializer(
                name="LogoutResponse",
                fields={"detail": serializers.CharField()},
            ),
        },
    )
    def post(self, request):
        refresh = request.data.get("refresh")
        if not refresh:
            raise serializers.ValidationError({"refresh": "This field is required."})

        try:
            token = RefreshToken(str(refresh))
            token_user_id = token.get(api_settings.USER_ID_CLAIM)

            if (
                token_user_id is None
                or str(token_user_id) != str(request.user.pk)
            ):
                raise serializers.ValidationError({
                    "refresh": "This refresh token does not belong to the authenticated user."
                })

            token.blacklist()

        except (TokenError, ValueError, TypeError):
            raise serializers.ValidationError({
                "refresh": "The refresh token is invalid or already invalidated."
            })

        return Response({"detail": "Successfully logged out."})

class CurrentUserView(generics.RetrieveAPIView):
    serializer_class = MeSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user


class AdminUserPagination(PageNumberPagination):
    page_size = 25
    page_size_query_param = "page_size"
    max_page_size = 100


class AdminUserListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsSuperAdmin]
    pagination_class = AdminUserPagination

    def get_queryset(self):
        queryset = User.objects.all().order_by("-date_joined")

        search = self.request.query_params.get("search")
        if search:
            queryset = queryset.filter(
                Q(username__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(email__icontains=search)
                | Q(display_name__icontains=search)
            )

        role = self.request.query_params.get("role")
        if role:
            queryset = queryset.filter(role=role)

        is_active = self.request.query_params.get("is_active")
        if is_active is not None:
            if is_active.lower() in ("true", "1"):
                queryset = queryset.filter(is_active=True)
            elif is_active.lower() in ("false", "0"):
                queryset = queryset.filter(is_active=False)

        return queryset

    def get_serializer_class(self):
        if self.request.method == "POST":
            return AdminUserCreateSerializer
        return AdminUserSerializer

    def perform_create(self, serializer):
        user = serializer.save()
        record_audit_event(
            actor=self.request.user,
            action="USER_CREATED",
            target_type="User",
            target_id=user.pk,
            target_label=user.display_name or user.username,
            source=AuditLog.Source.API,
            details={"role": user.role},
        )


class AdminUserDetailView(generics.RetrieveUpdateAPIView):
    permission_classes = [IsSuperAdmin]
    serializer_class = AdminUserSerializer
    queryset = User.objects.all()
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        user = super().get_object()
        if user.role == User.Role.ADMIN or user.is_superuser:
            raise PermissionDenied(
                "Admin accounts cannot be managed through this API."
            )
        return user

    def perform_update(self, serializer):
        previous_role = self.get_object().role
        user = serializer.save()

        if previous_role != user.role:
            record_audit_event(
                actor=self.request.user,
                action="USER_ROLE_CHANGED",
                target_type="User",
                target_id=user.pk,
                target_label=user.display_name or user.username,
                source=AuditLog.Source.API,
                details={
                    "previous_role": previous_role,
                    "new_role": user.role,
                },
            )


class AdminUserStatusView(APIView):
    permission_classes = [IsSuperAdmin]

    @extend_schema(
        request=AdminUserStatusSerializer,
        responses={200: AdminUserSerializer},
    )
    def patch(self, request, pk):
        user = get_object_or_404(User, pk=pk)

        if user.role == User.Role.ADMIN or user.is_superuser:
            raise PermissionDenied(
                "Admin account status cannot be changed through this API."
            )

        if user.pk == request.user.pk:
            raise PermissionDenied(
                "You cannot change your own account status."
            )

        serializer = AdminUserStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_status = serializer.validated_data["is_active"]

        if user.is_active != new_status:
            previous_status = user.is_active

            with transaction.atomic():
                user.is_active = new_status
                user.save(update_fields=["is_active"])

                record_audit_event(
                    actor=request.user,
                    action="USER_STATUS_CHANGED",
                    target_type="User",
                    target_id=user.pk,
                    target_label=user.display_name or user.username,
                    source=AuditLog.Source.API,
                    details={
                        "previous_is_active": previous_status,
                        "new_is_active": new_status,
                    },
                )

        return Response(AdminUserSerializer(user).data)
