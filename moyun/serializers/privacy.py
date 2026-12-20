from rest_framework import serializers


class SamplePackRequestSerializer(serializers.Serializer):
    work_id = serializers.UUIDField(required=False)
    channel = serializers.ChoiceField(choices=("poetry", "mengxue"), required=False)
    slug = serializers.CharField(max_length=128, required=False)
    email = serializers.EmailField(max_length=254)


class TokenConfirmSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=256)
