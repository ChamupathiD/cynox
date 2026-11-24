"""Shared helpers for the World live-data features: settings gates, cached HTTP, geo maths, rate limiting."""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from core import settings

log = logging.getLogger("world")

USER_AGENT = "CYNOX/1.0 personal assistant"
TIMEOUT = 8.0
FEATURES = ("planes", "sky", "safety", "commute", "radar")
ATTRIBUTIONS = {
    "planes": "Aircraft data: adsb.lol (ODbL)",
    "sky": "Satellites: CelesTrak; launches: Launch Library 2 (The Space Devs)",
    "safety": "Earthquakes: USGS; disasters: GDACS",
    "commute": "Routes: OSRM / © OpenStreetMap contributors",
    "radar": "Radar: RainViewer",
}
OFF_MESSAGE = "That's switched off in CYNOX Control → World."


class WorldError(RuntimeError):
    """A data source failed; the message is safe to show (spoken) to the user."""


# ---------- settings gates ----------


def world_settings() -> dict[str, Any]:
    return settings.load_settings()["world"]


def feature_on(feature: str, s: dict[str, Any] | None = None) -> bool:
    w = (s or settings.load_settings())["world"]
    return bool(w.get("enabled")) and bool(w.get(feature))


def location() -> tuple[float, float]:
    """The user's (lat, lon) from settings, geocoding the city once if needed."""
    s = settings.load_settings()
    if s.get("latitude") is None or s.get("longitude") is None:
        try:
            s = settings.resolve_location()
        except Exception as exc:  # noqa: BLE001
            raise WorldError("I don't know your location yet.") from exc
    return float(s["latitude"]), float(s["longitude"])


def tz_name() -> str | None:
    return settings.load_settings().get("timezone")


def local_tz():
    """tzinfo for the user's timezone (falls back to the system zone)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        n = tz_name()
        if n:
            return ZoneInfo(n)
    except Exception:  # noqa: BLE001
        pass
    return datetime.now().astimezone().tzinfo


# ---------- cached HTTP ----------

_cache: dict[str, tuple[float, Any]] = {}
_cache_lock = threading.Lock()
_rate_lock = threading.Lock()
_last_call: dict[str, float] = {}


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
    _last_call.clear()


def cache_get(key: str, ttl: float) -> Any | None:
    with _cache_lock:
        hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    return None


def cache_put(key: str, value: Any) -> None:
    with _cache_lock:
        _cache[key] = (time.monotonic(), value)


def throttle(bucket: str, min_gap: float = 1.0) -> None:
    """Block so calls in the same bucket are at least min_gap seconds apart (OSRM / Nominatim policy)."""
    with _rate_lock:
        wait = _last_call.get(bucket, 0.0) + min_gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[bucket] = time.monotonic()


def fetch(method: str, url: str, *, params: dict[str, Any] | None = None, json_body: Any = None,
          ttl: float = 0.0, timeout: float = TIMEOUT, as_text: bool = False, empty_ok: bool = False) -> Any:
    """HTTP with timeout, UA and optional TTL cache. Returns parsed JSON (or text); raises WorldError.

    A 204/empty body returns None when empty_ok. Only successful responses are cached.
    """
    key = f"{method}|{url}|{json.dumps(params, sort_keys=True, default=str)}|{json.dumps(json_body, sort_keys=True, default=str)}"
    if ttl:
        hit = cache_get(key, ttl)
        if hit is not None:
            return hit
    try:
        r = httpx.request(method, url, params=params, json=json_body, timeout=timeout,
                          headers={"User-Agent": USER_AGENT}, follow_redirects=True)
        r.raise_for_status()
        if as_text:
            data: Any = r.text
        elif r.status_code == 204 or not r.content.strip():
            if not empty_ok:
                raise WorldError("The data source returned nothing.")
            return None
        else:
            data = r.json()
    except WorldError:
        raise
    except Exception as exc:  # noqa: BLE001 - includes timeouts and bad JSON
        log.info("fetch failed %s: %s", url.split("?")[0], exc)
        raise WorldError("That data source isn't answering right now.") from exc
    if ttl:
        cache_put(key, data)
    return data


# ---------- disk cache ----------


def cache_dir() -> Path:
    d = settings.data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- geo ----------

_COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def compass(deg: float) -> str:
    """Spoken 8-point direction, e.g. 'north-west'."""
    return _COMPASS[int((deg % 360) / 45 + 0.5) % 8]


def hhmm(dt) -> str:
    return f"{dt.hour % 12 or 12}:{dt.minute:02d} {'am' if dt.hour < 12 else 'pm'}"
