from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")

# PostgreSQL/PostgREST codes that indicate a temporary availability/connection
# problem. Constraint, permission, schema and validation errors are deliberately
# excluded: retrying those only adds load and hides the real defect.
_TRANSIENT_CODES = {
    "08000", "08001", "08003", "08004", "08006", "08007", "08P01",
    "40001", "40P01", "53300", "57P01", "57P02", "57P03",
    "PGRST000", "PGRST001", "PGRST002", "PGRST003", "PGRSTX00",
}
_TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504, 520}


def is_transient_database_error(error: BaseException) -> bool:
    """Return true only for known temporary transport/database failures."""
    try:
        import httpx
        if isinstance(error, httpx.TransportError):
            return True
    except ImportError:
        pass

    code = str(getattr(error, "code", "") or "").upper()
    if code in _TRANSIENT_CODES:
        return True

    candidates = (
        getattr(error, "status_code", None),
        getattr(error, "status", None),
        getattr(getattr(error, "response", None), "status_code", None),
    )
    for status in candidates:
        try:
            if int(status) in _TRANSIENT_HTTP_STATUSES:
                return True
        except (TypeError, ValueError):
            continue
    return False


def execute_idempotent(
    operation: Callable[[], T],
    *,
    max_attempts: int = 3,
    base_delay: float = 0.25,
    max_delay: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    jitter: Callable[[float, float], float] = random.uniform,
) -> T:
    """Retry an idempotent operation with capped exponential full jitter.

    Callers must not use this wrapper for non-idempotent INSERT/POST operations
    unless the database enforces a stable idempotency key.
    """
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            return operation()
        except Exception as error:
            if attempt + 1 >= attempts or not is_transient_database_error(error):
                raise
            ceiling = min(float(max_delay), float(base_delay) * (2 ** attempt))
            sleep(max(0.0, min(ceiling, float(jitter(0.0, ceiling)))))
    raise RuntimeError("Unreachable retry state")
