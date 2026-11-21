"""Persisted schedule (data/schedule.json): timers, reminders and routines, plus natural-time parsing."""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any

from core import settings

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
LOCK = threading.RLock()


def _path():
    return settings.data_dir() / "schedule.json"


def now() -> datetime:
    return datetime.now().astimezone()


def new_id() -> str:
    return uuid.uuid4().hex[:8]


def _default() -> dict[str, Any]:
    return {"timers": [], "reminders": [], "routines": [], "seeded": False}


def _seed(data: dict[str, Any]) -> bool:
    if data.get("seeded"):
        return False
    t = settings.load_settings().get("briefing_earliest") or "06:30"
    data["routines"].append(
        {
            "id": new_id(),
            "name": "Morning briefing",
            "prompt": "Give me my morning briefing.",
            "time": t,
            "days": DAYS[:5],
            "enabled": False,
            "last_run": None,
        }
    )
    data["seeded"] = True
    return True


def load() -> dict[str, Any]:
    with LOCK:
        data = _default()
        try:
            raw = json.loads(_path().read_text())
            if isinstance(raw, dict):
                for k in ("timers", "reminders", "routines"):
                    if isinstance(raw.get(k), list):
                        data[k] = raw[k]
                data["seeded"] = bool(raw.get("seeded"))
        except (OSError, ValueError):
            pass
        if _seed(data):
            save(data)
        return data


def save(data: dict[str, Any]) -> None:
    with LOCK:
        p = _path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, p)


# ---------- time parsing ----------

_EVENING = re.compile(r"\b(tonight|this evening)\b", re.I)
_EXPLICIT_DATE = re.compile(
    r"\b(today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|next|in\s+\d|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d{4}-\d{2}-\d{2}|\d+/\d+)",
    re.I,
)


_BARE_HOUR = re.compile(r"(\bat\s+)(\d{1,2})\b(?!\s*(?::|am|pm|a\.m|p\.m|\d))", re.I)


def parse_when(text: str, base: datetime | None = None) -> datetime | None:
    """Parse ISO or a natural phrase into an aware local datetime in the future, or None."""
    import dateparser

    base = base or now()
    text = (text or "").strip()
    if not text:
        return None
    try:
        iso = datetime.fromisoformat(text)
        return iso if iso.tzinfo else iso.replace(tzinfo=base.tzinfo)
    except ValueError:
        pass
    evening = bool(_EVENING.search(text))
    phrase = _EVENING.sub("today", text)
    # dateparser misreads "at 9" / "tomorrow at 9" (it drops the hour), so make bare hours explicit
    phrase = _BARE_HOUR.sub(lambda m: f"{m.group(1)}{int(m.group(2))}:00", phrase)
    has_meridiem = bool(re.search(r"\d\s*(am|pm|a\.m|p\.m)", text, re.I))
    dt = dateparser.parse(
        phrase,
        settings={
            "PREFER_DATES_FROM": "future",
            "RELATIVE_BASE": base.replace(tzinfo=None),
            "RETURN_AS_TIMEZONE_AWARE": False,
        },
    )
    if dt is None:
        return None
    naive_base = base.replace(tzinfo=None)
    if not has_meridiem and dt.hour < 12:
        pm = dt.replace(hour=dt.hour + 12)
        if evening:
            dt = pm  # "tonight at 8" means 8pm
        elif not _EXPLICIT_DATE.search(text):
            today_pm = naive_base.replace(hour=pm.hour, minute=dt.minute, second=0, microsecond=0)
            if today_pm > naive_base and dt.date() != naive_base.date() or dt <= naive_base < today_pm:
                dt = today_pm  # "at 5" in the afternoon means 5pm today
    dt = dt.replace(tzinfo=base.tzinfo)
    if dt <= base and not _EXPLICIT_DATE.search(text):
        dt += timedelta(days=1)
    return dt


# ---------- helpers ----------


def normalize_days(days: Any) -> list[str]:
    if isinstance(days, str):
        low = days.strip().lower()
        if low in ("daily", "every day", "everyday", "all", "*", ""):
            return list(DAYS)
        if low in ("weekdays", "weekday"):
            return DAYS[:5]
        if low in ("weekends", "weekend"):
            return DAYS[5:]
        days = re.split(r"[,\s]+", low)
    out: list[str] = []
    for d in days or []:
        key = str(d).strip().lower()[:3]
        if key in DAYS and key not in out:
            out.append(key)
    out.sort(key=DAYS.index)
    return out


def normalize_time(t: str) -> str | None:
    m = _HHMM.match(str(t or "").strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def clean_routine(spec: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate a routine spec (merged over base); raises ValueError with a speakable message."""
    r = dict(base or {"id": new_id(), "enabled": True, "last_run": None, "days": list(DAYS)})
    for k in ("name", "prompt", "time", "days", "enabled"):
        if k in spec:
            r[k] = spec[k]
    r["name"] = str(r.get("name") or "").strip()[:80]
    r["prompt"] = str(r.get("prompt") or "").strip()[:1000]
    if not r["name"]:
        raise ValueError("A routine needs a name.")
    if not r["prompt"]:
        raise ValueError("A routine needs a prompt.")
    t = normalize_time(r.get("time"))
    if not t:
        raise ValueError("Time must be HH:MM.")
    r["time"] = t
    days = normalize_days(r.get("days"))
    if not days:
        raise ValueError("Pick at least one day.")
    r["days"] = days
    r["enabled"] = bool(r.get("enabled", True))
    return r


def find(items: list[dict[str, Any]], query: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
    q = str(query or "").strip().lower()
    if not q:
        return []
    exact = [i for i in items if i.get("id") == q]
    if exact:
        return exact
    return [i for i in items if any(q in str(i.get(f, "")).lower() for f in fields)]


def human_time(dt: datetime, base: datetime | None = None) -> str:
    base = base or now()
    if dt.date() == base.date():
        day = "today"
    elif dt.date() == (base + timedelta(days=1)).date():
        day = "tomorrow"
    else:
        day = dt.strftime("%A %d %B")
    return f"{day} at {dt.strftime('%H:%M')}"
