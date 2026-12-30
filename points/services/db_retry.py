"""MySQL 8.0 / 8.4 InnoDB deadlock & lock-wait retry decorator."""
import functools
import logging
import random
import time

from django.db import OperationalError

logger = logging.getLogger(__name__)

_RETRYABLE_MYSQL_ERRNOS = {1205, 1213}


def _is_retryable_db_error(exc: Exception) -> bool:
    if not isinstance(exc, OperationalError):
        return False
    args = getattr(exc, "args", ())
    if args and args[0] in _RETRYABLE_MYSQL_ERRNOS:
        return True
    msg = str(exc).lower()
    return "deadlock" in msg or "lock wait timeout" in msg or "database is locked" in msg


def retry_on_deadlock(max_retries: int = 3, base_delay: float = 0.05):
    """
    Retry a DB transaction function on MySQL InnoDB deadlock (1213),
    lock-wait timeout (1205), or SQLite transient lock contention.
    """

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except OperationalError as exc:
                    if not _is_retryable_db_error(exc) or attempt >= max_retries:
                        raise
                    last_exc = exc
                    sleep_sec = base_delay * (2 ** attempt) + random.uniform(0, base_delay)
                    logger.warning(
                        "[retry_on_deadlock] %s attempt %d/%d retrying in %.3fs: %s",
                        func.__name__,
                        attempt + 1,
                        max_retries,
                        sleep_sec,
                        exc,
                    )
                    time.sleep(sleep_sec)
            raise last_exc  # pragma: no cover

        return wrapper

    return decorator
