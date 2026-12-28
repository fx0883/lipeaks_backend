from rest_framework import serializers
from moyun.constants import EXPORT_MODE_CHOICES, FILE_TYPE_CHOICES, LAYOUT_CHOICES, RECORD_STATUS_CHOICES
from moyun.models import WorksheetFile, WorksheetRecord, WorksheetUploadSession


class SessionCreateSerializer(serializers.Serializer):
    idempotency_key = serializers.CharField(max_length=128)
    export_mode = serializers.ChoiceField(choices=EXPORT_MODE_CHOICES)
    expected_record_status = serializers.ChoiceField(choices=RECORD_STATUS_CHOICES, default="complete")
    name = serializers.CharField(max_length=200)
    layout = serializers.ChoiceField(choices=LAYOUT_CHOICES)
    unique_char_count = serializers.IntegerField(min_value=0, default=0)
    params_snapshot_json = serializers.JSONField(required=False, default=dict)


class SessionCommitSerializer(serializers.Serializer):
    session_id = serializers.UUIDField()
    idempotency_key = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")


class WorksheetFileSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = WorksheetFile
        fields = (
            "id", "file_type", "unit_code", "volume_number", "display_filename",
            "mime_type", "size_bytes", "sha256", "sort_order", "download_url",
        )

    def get_download_url(self, obj):
        if not obj.record_id:
            return None
        return f"/api/v1/moyun/worksheets/{obj.record_id}/files/{obj.id}/download/"


class WorksheetUploadSessionSerializer(serializers.ModelSerializer):
    files = WorksheetFileSerializer(many=True, read_only=True)

    class Meta:
        model = WorksheetUploadSession
        fields = (
            "id", "export_mode", "expected_record_status", "name", "layout",
            "unique_char_count", "idempotency_key", "status", "expires_at", "files",
        )


class WorksheetRecordSerializer(serializers.ModelSerializer):
    files = WorksheetFileSerializer(many=True, read_only=True)

    class Meta:
        model = WorksheetRecord
        fields = (
            "id", "title", "export_mode", "status", "layout",
            "unique_char_count", "file_count", "index_count",
            "result_summary", "params_snapshot_json", "created_at", "files",
        )
