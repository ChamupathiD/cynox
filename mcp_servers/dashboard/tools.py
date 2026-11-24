"""Voice tools for the Today dashboard data."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from core.tools import tool
from mcp_servers.dashboard import calendar, weather

_PERM = "I can't read your {what} yet. Please allow access in Cynox's Today screen."


def _perm_msg(status: str, what: str) -> str | None:
    if status == "ok":
        return None
    if status in ("needs_permission", "denied"):
        return _PERM.format(what=what)
    return f"I couldn't read your {what} right now."


def _t(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'am' if d.hour < 12 else 'pm'}"


def _weather_text(w: dict[str, Any]) -> str:
    if w.get("status") != "ok":
        return "I couldn't get the weather right now."
    s = f"{w['summary']} in {w['city']}, {w['temp']} degrees, feels like {w['feels']}. High {w['high']}, low {w['low']}."
    return s + (f" {w['rain_note']}." if w.get("rain_note") else "")


def _events_text(ev: dict[str, Any], label: str) -> str:
    msg = _perm_msg(ev["status"], "calendar")
    if msg:
        return msg
    if not ev["items"]:
        return f"Nothing on your calendar {label}."
    parts = [i["title"] + (" (all day)" if i["all_day"] else f" at {_t(i['start'])}") for i in ev["items"]]
    return f"{len(parts)} event{'s' if len(parts) != 1 else ''} {label}: " + "; ".join(parts) + "."


def _reminders_text(r: dict[str, Any]) -> str:
    msg = _perm_msg(r["status"], "reminders")
    if msg:
        return msg
    if not r["open"]:
        return "No reminders due today."
    parts = [i["title"] + (" (overdue)" if i["overdue"] else "") for i in r["open"]]
    return "Reminders: " + "; ".join(parts) + "."


@tool("get_weather", "Get the current weather and today's forecast for the user's city.")
def get_weather() -> str:
    return _weather_text(weather.get_weather())


@tool(
    "get_events",
    "Get the user's calendar events for today or tomorrow.",
    {
        "type": "object",
        "properties": {"day": {"type": "string", "enum": ["today", "tomorrow"]}},
    },
)
def get_events(day: str = "today") -> str:
    tomorrow = str(day).lower() == "tomorrow"
    return _events_text(calendar.get_events(1 if tomorrow else 0), "tomorrow" if tomorrow else "today")


@tool("get_reminders", "Get the user's reminders that are due today or overdue.")
def get_reminders() -> str:
    return _reminders_text(calendar.get_reminders())


@tool(
    "add_reminder",
    "Add a reminder to the user's default Apple Reminders list.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "due_iso": {"type": "string", "description": "Optional due date/time, ISO 8601, local time."},
        },
        "required": ["title"],
    },
    side_effect="local",
)
def add_reminder(title: str, due_iso: str | None = None) -> str:
    title = (title or "").strip()
    if not title:
        return "I need a title for the reminder."
    due = None
    if due_iso:
        try:
            due = datetime.fromisoformat(due_iso)
            if due.tzinfo is None:
                due = due.astimezone()
        except ValueError:
            return "I couldn't understand that due time."
    res = calendar.add_reminder_item(title, due)
    msg = _perm_msg(res["status"], "reminders")
    if msg:
        return msg
    if res["status"] != "ok":
        return f"Couldn't add the reminder: {res.get('error', 'unknown error')}"
    return f"Added reminder '{title}'." + (f" Due {due.strftime('%a %d %b, %H:%M')}." if due else "")


@tool("get_today_overview", "Get a compact spoken-style overview of the user's day: greeting, weather, events, reminders, Mac battery.")
async def get_today_overview() -> str:
    from core.today import today

    d = await today()
    lines = [d["greeting"] + "."]
    if d["weather"].get("status") != "hidden":
        lines.append(_weather_text(d["weather"]))
    if d["events"].get("status") != "hidden":
        lines.append(_events_text(d["events"], "today"))
    if d["reminders"].get("status") != "hidden":
        lines.append(_reminders_text(d["reminders"]))
    from core import settings as _settings

    w = _settings.load_settings()["world"]
    if w["enabled"]:
        from mcp_servers.world import commute, safety

        if w["commute"] and d["events"].get("status") == "ok":
            lb = commute.leave_by_line(d["events"])
            if lb:
                lines.append(lb)
        if w["safety"]:
            try:
                near = await asyncio.wait_for(asyncio.to_thread(safety.overview_line), 6)
            except Exception:  # noqa: BLE001
                near = None
            if near:
                lines.append(near)
    b = d["mac"].get("battery") if d["mac"].get("status") == "ok" else None
    if b:
        lines.append(f"Mac battery {b['percent']} percent{', charging' if b['charging'] else ''}.")
    return " ".join(lines)
