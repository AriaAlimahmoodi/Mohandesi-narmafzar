from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from .models import User
class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8)
    class Meta:
        model = User
        fields = ("username","password","first_name","last_name","email","display_name")
    def validate_password(self, value):
        validate_password(value)
        return value
    def create(self, validated_data): return User.objects.create_user(**validated_data)
class MeSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ("id","username","first_name","last_name","email","display_name","role","is_active")
class LibraryTokenSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user); token["role"] = user.role; token["username"] = user.username; return token
    def validate(self, attrs):
        data = super().validate(attrs); data["user"] = MeSerializer(self.user).data; return data


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True)
    new_password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        request = self.context["request"]
        user = request.user
        if not user.check_password(attrs["current_password"]):
            raise serializers.ValidationError({
                "current_password": "Current password is incorrect."
            })
        validate_password(attrs["new_password"], user=user)
        return attrs
