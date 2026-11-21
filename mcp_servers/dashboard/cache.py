"""Tiny TTL cache + timeout wrapper shared by dashboard providers."""
from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable
from typing import Any

_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="dash")


def guarded(key: str, ttl: float, timeout: float, fn: Callable[[], dict[str, Any]],
            fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run fn with timeout and cache successful (status ok) results. Never raises."""
    now = time.monotonic()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        result = _pool.submit(fn).result(timeout=timeout)
    except Exception:  # noqa: BLE001 - includes TimeoutError
        return dict(fallback or {"status": "error"})
    if result.get("status") == "ok":
        _cache[key] = (now, result)
    return result


def clear(prefix: str = "") -> None:
    for k in [k for k in _cache if k.startswith(prefix)]:
        del _cache[k]
