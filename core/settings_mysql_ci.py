"""MySQL 8.0 + Redis production-parity CI settings (no DisableMigrations, real middleware)."""
import os
os.environ.setdefault(
    "SECRET_KEY",
    "ci-only-moyun-testing-secret-key-9x4k2m7p8q1r5t3v6w0y2z4b8d1f3h5",
)
from .settings import *  # noqa: F401,F403
from .settings import _get_cache_backend_config  # explicit import: underscore name excluded from import *

DEBUG = False
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": os.environ.get("CI_DB_NAME", "moyun_ci"),
        "USER": os.environ.get("CI_DB_USER", "root"),
        "PASSWORD": os.environ.get("CI_DB_PASSWORD", "root"),
        "HOST": os.environ.get("CI_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("CI_DB_PORT", "3306"),
        "OPTIONS": {
            "charset": "utf8mb4",
            "use_unicode": True,
            "init_command": "SET NAMES 'utf8mb4' COLLATE 'utf8mb4_unicode_ci'",
            "autocommit": True,
        },
        "TEST": {
            "NAME": os.environ.get("CI_TEST_DB_NAME", "test_moyun_ci"),
            "CHARSET": "utf8mb4",
            "COLLATION": "utf8mb4_unicode_ci",
        },
    }
}

REDIS_URL = os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/1")
CACHES = {
    "default": _get_cache_backend_config(REDIS_URL)
}

CELERY_ENABLED = os.environ.get("CELERY_ENABLED", "true").lower() == "true"
CELERY_TASK_ALWAYS_EAGER = not CELERY_ENABLED
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://127.0.0.1:6379/2")
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://127.0.0.1:6379/2")

API_CACHE_ENABLED = True
API_LOG_SYNC = True
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
MOYUN_USE_ACCEL_REDIRECT = os.environ.get("MOYUN_USE_ACCEL_REDIRECT", "True").lower() == "true"
MOYUN_TOKEN_PEPPER = os.environ.get("MOYUN_TOKEN_PEPPER", "ci-only-32-byte-moyun-token-pepper!!")
MOYUN_REVALIDATE_SECRET = os.environ.get("MOYUN_REVALIDATE_SECRET", "ci-only-revalidate-secret-value")
MOYUN_DELETE_GRACE_SECONDS = int(os.environ.get("MOYUN_DELETE_GRACE_SECONDS", "30"))
