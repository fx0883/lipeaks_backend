from rest_framework import serializers
from moyun.constants import ANNOTATION_CHOICES, SCRIPT_CHOICES, UI_LOCALE_CHOICES


class MagicLinkRequestSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    next = serializers.CharField(max_length=200, required=False, allow_blank=True, default="/account/")


class MagicLinkVerifySerializer(serializers.Serializer):
    token = serializers.CharField(max_length=256)


class RefreshSerializer(serializers.Serializer):
    refresh_token = serializers.CharField(max_length=2048)


class PreferencesPatchSerializer(serializers.Serializer):
    default_script = serializers.ChoiceField(choices=SCRIPT_CHOICES, required=False)
    default_annotation = serializers.ChoiceField(choices=ANNOTATION_CHOICES, required=False)
    preferred_locale = serializers.ChoiceField(choices=UI_LOCALE_CHOICES, required=False)
