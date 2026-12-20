from django.apps import apps
from django.conf import settings


def test_moyun_app_installed_and_beat_registered():
    assert apps.is_installed("moyun")
    expected_tasks = {
        "moyun-execute-due-deletions": "moyun.tasks.execute_due_deletions",
        "moyun-cleanup-stale-staging": "moyun.tasks.cleanup_stale_staging",
        "moyun-cleanup-expired-exports": "moyun.tasks.cleanup_expired_exports",
        "moyun-cleanup-expired-sample-packs": "moyun.tasks.cleanup_expired_sample_packs",
        "moyun-reconcile-quarantine": "moyun.tasks.reconcile_quarantine",
    }
    for key, task_name in expected_tasks.items():
        assert key in settings.CELERY_BEAT_SCHEDULE
        assert settings.CELERY_BEAT_SCHEDULE[key]["task"] == task_name


def test_moyun_cors_csrf_and_upload_settings():
    assert "https://moyun.cloud" in settings.CORS_ALLOWED_ORIGINS
    assert "https://moyun.cloud" in settings.CSRF_TRUSTED_ORIGINS
    assert settings.MOYUN_DELETE_GRACE_SECONDS >= 30
    assert settings.FILE_UPLOAD_MAX_MEMORY_SIZE == 2 * 1024 * 1024
    assert settings.FILE_UPLOAD_HANDLERS == [
        "django.core.files.uploadhandler.TemporaryFileUploadHandler",
    ]
    assert settings.TIME_ZONE == "UTC"
    assert settings.USE_TZ is True


def test_settings_docker_merges_moyun_origins_and_celery_default_aligned():
    import importlib
    from core import celery as core_celery
    settings_docker = importlib.import_module("core.settings_docker")
    assert "https://moyun.cloud" in settings_docker.CORS_ALLOWED_ORIGINS
    assert "https://moyun.cloud" in settings_docker.CSRF_TRUSTED_ORIGINS
    assert hasattr(core_celery, "app")
