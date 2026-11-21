"""User settings in data/settings.json (created with defaults on first use)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "name": "Chamupathi",
    "city": "Colombo",
    "latitude": None,
    "longitude": None,
    "timezone": None,
    "call_me": "name",
    "nickname": "",
    "humour": "plenty",
    "nudges": True,
    "reply_length": "short",
    "extra_instructions": "",
    "voice": "Kore",
    "model": "auto",
    "idle_back_secs": 15,
    "languages": ["en-US"],
    "english_only": True,
    "end_silence_ms": 700,
    "briefing_autoplay": True,
    "briefing_earliest": "06:30",
    "start_at_login": False,
    "last_briefing_date": None,
    "tiles": {"calendar": True, "reminders": True, "mac": True, "inbox": True, "weather": True},
    "tools": {"apps": True, "volume": True, "notes": True, "reminders": True, "search": True, "memory": True, "media": True},
    "theme": "night",
}

PRIVATE_KEYS = ("latitude", "longitude", "last_briefing_date")
ENUMS: dict[str, tuple[str, ...]] = {
    "call_me": ("name", "boss", "nickname"),
    "humour": ("off", "little", "plenty"),
    "reply_length": ("short", "normal", "detailed"),
    "theme": ("night", "blush", "auto"),
}
_LANG = re.compile(r"^[a-z]{2,3}-[A-Z]{2}$")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class SettingsError(ValueError):
    pass


def data_dir() -> Path:
    d = Path(os.environ.get("FRIDAY_DATA_DIR") or ROOT / "data")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path() -> Path:
    return data_dir() / "settings.json"


def _merge_defaults(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, default in DEFAULTS.items():
        if isinstance(default, dict):
            got = data.get(k)
            out[k] = {kk: (got[kk] if isinstance(got, dict) and isinstance(got.get(kk), bool) else dv)
                      for kk, dv in default.items()}
        else:
            out[k] = data.get(k, default)
    return out


def load_settings() -> dict[str, Any]:
    """Read settings.json fresh (the Control app edits the same file), merging in missing defaults."""
    p = _path()
    data: dict[str, Any] = {}
    try:
        data = json.loads(p.read_text())
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    merged = _merge_defaults(data)
    if not p.exists() or merged != data:
        _write(merged)
    return merged


def _write(settings: dict[str, Any]) -> None:
    _path().write_text(json.dumps(_merge_defaults(settings), indent=2))


def _validate(patch: dict[str, Any]) -> dict[str, Any]:
    """Return a cleaned copy of patch (known keys only); raise SettingsError on bad values."""
    clean: dict[str, Any] = {}
    for k, v in patch.items():
        if k not in DEFAULTS:
            continue
        if k in ENUMS:
            if v not in ENUMS[k]:
                raise SettingsError(f"{k} must be one of {', '.join(ENUMS[k])}")
        elif k == "idle_back_secs":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 5 <= v <= 300:
                raise SettingsError("idle_back_secs must be a number from 5 to 300")
            v = int(v)
        elif k == "languages":
            if not isinstance(v, list) or not 1 <= len(v) <= 4 or not all(isinstance(x, str) and _LANG.match(x.strip()) for x in v):
                raise SettingsError("languages must be 1 to 4 codes like en-US")
            v = list(dict.fromkeys(x.strip() for x in v))
        elif k == "end_silence_ms":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 300 <= v <= 2000:
                raise SettingsError("end_silence_ms must be a number from 300 to 2000")
            v = int(v)
        elif k == "briefing_earliest":
            if not isinstance(v, str) or not _HHMM.match(v):
                raise SettingsError("briefing_earliest must be HH:MM")
        elif k in ("nudges", "briefing_autoplay", "start_at_login", "english_only"):
            if not isinstance(v, bool):
                raise SettingsError(f"{k} must be true or false")
        elif k in ("tiles", "tools"):
            if not isinstance(v, dict):
                raise SettingsError(f"{k} must be an object")
            v = {kk: vv for kk, vv in v.items() if kk in DEFAULTS[k]}
            if not all(isinstance(vv, bool) for vv in v.values()):
                raise SettingsError(f"{k} values must be true or false")
        elif k in ("name", "city", "nickname", "voice", "model"):
            if not isinstance(v, str):
                raise SettingsError(f"{k} must be text")
            v = v.strip()
            if k in ("name", "city", "voice", "model") and not v:
                continue
            v = v[:80]
        elif k == "extra_instructions":
            if not isinstance(v, str):
                raise SettingsError("extra_instructions must be text")
            v = v.strip()[:2000]
        elif k in ("latitude", "longitude"):
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
                raise SettingsError(f"{k} must be a number or null")
        elif k in ("timezone", "last_briefing_date"):
            if v is not None and not isinstance(v, str):
                raise SettingsError(f"{k} must be text or null")
        clean[k] = v
    return clean


def save_settings(partial: dict[str, Any]) -> dict[str, Any]:
    """Validate and deep-merge a partial update into the file; returns the saved settings."""
    patch = _validate(partial or {})
    cur = load_settings()
    new = dict(cur)
    for k, v in patch.items():
        new[k] = {**cur[k], **v} if isinstance(v, dict) else v
    if "city" in patch and patch["city"] != cur["city"] and not {"latitude", "longitude"} & patch.keys():
        new["latitude"] = new["longitude"] = new["timezone"] = None
    _write(new)
    return new


# Backwards-compatible names used across the codebase.
load = load_settings


def save(settings: dict[str, Any]) -> None:
    _write(settings)


def update(name: str | None = None, city: str | None = None) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if name is not None:
        patch["name"] = name
    if city is not None:
        patch["city"] = city
    return save_settings(patch)


def public(settings: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in settings.items() if k not in PRIVATE_KEYS}


def resolve_location() -> dict[str, Any]:
    """Return settings with lat/lon filled, geocoding once via Open-Meteo and saving."""
    s = load()
    if s["latitude"] is not None and s["longitude"] is not None:
        return s
    r = httpx.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": s["city"], "count": 1},
        timeout=5,
    )
    r.raise_for_status()
    results = r.json().get("results") or []
    if not results:
        raise ValueError(f"Could not find city {s['city']!r}")
    top = results[0]
    s["latitude"], s["longitude"] = top["latitude"], top["longitude"]
    s["timezone"] = top.get("timezone")
    save(s)
    return s
