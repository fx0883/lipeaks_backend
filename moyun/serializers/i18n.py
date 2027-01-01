import json
import re

from rest_framework import serializers

from moyun.constants import ALLOWED_TRANSLATION_LOCALES

_FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_TRANSLATIONS_JSON_BYTES = 262144  # 256 KB


def validate_translations_json(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise serializers.ValidationError("translations_json must be a JSON object keyed by locale.")

    normalized: dict[str, dict] = {}
    for locale, bucket in value.items():
        if not isinstance(locale, str) or locale not in ALLOWED_TRANSLATION_LOCALES:
            allowed = ", ".join(sorted(ALLOWED_TRANSLATION_LOCALES))
            raise serializers.ValidationError(
                f"Unsupported locale key '{locale}'. Allowed locales: {allowed}."
            )
        if not isinstance(bucket, dict):
            raise serializers.ValidationError(
                f"translations_json['{locale}'] must be a JSON object."
            )
        clean_bucket: dict = {}
        for field_key, field_val in bucket.items():
            if not isinstance(field_key, str) or not _FIELD_KEY_RE.match(field_key):
                raise serializers.ValidationError(
                    f"Invalid translation field key '{field_key}' under locale '{locale}'."
                )
            if field_val is None:
                continue
            if isinstance(field_val, str) and not field_val.strip():
                continue
            clean_bucket[field_key] = field_val
        if clean_bucket:
            normalized[locale] = clean_bucket

    encoded_size = len(json.dumps(normalized, ensure_ascii=False).encode("utf-8"))
    if encoded_size > MAX_TRANSLATIONS_JSON_BYTES:
        raise serializers.ValidationError(
            f"translations_json exceeds maximum size of {MAX_TRANSLATIONS_JSON_BYTES} bytes."
        )
    return normalized


class TranslationsJsonValidationMixin:
    def validate_translations_json(self, value):
        return validate_translations_json(value)
