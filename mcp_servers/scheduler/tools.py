"""Scheduler tools: timers, reminders, routines."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from core.tools import tool
from mcp_servers.scheduler import store


@tool(
    "set_timer",
    "Start a countdown timer. FRIDAY speaks up when it is done.",
    {
        "type": "object",
        "properties": {
            "minutes": {"type": "number", "description": "Length in minutes (fractions allowed)."},
            "label": {"type": "string", "description": "Optional name, e.g. pasta."},
        },
        "required": ["minutes"],
    },
    side_effect="local",
)
def set_timer(minutes: float, label: str = "") -> str:
    try:
        mins = float(minutes)
    except (TypeError, ValueError):
        return "I need the timer length in minutes."
    if not 0 < mins <= 7 * 24 * 60:
        return "A timer must be between a moment and a week."
    fires = store.now() + timedelta(minutes=mins)
    with store.LOCK:
        data = store.load()
        data["timers"].append({"id": store.new_id(), "label": (label or "").strip()[:60], "fires_at": fires.isoformat(timespec="seconds")})
        store.save(data)
    shown = f"{mins:g} minute{'s' if mins != 1 else ''}"
    return f"Timer set for {shown}" + (f" ({label.strip()})." if (label or "").strip() else ".")


@tool(
    "remind_me",
    "Set a reminder that FRIDAY will announce at a time. `when` can be natural: 'in 20 minutes', 'at 5pm', 'tomorrow at 9', 'tonight at 8', or ISO.",
    {
        "type": "object",
        "properties": {"text": {"type": "string"}, "when": {"type": "string"}},
        "required": ["text", "when"],
    },
    side_effect="local",
)
def remind_me(text: str, when: str) -> str:
    text = (text or "").strip()[:300]
    if not text:
        return "What should I remind you about?"
    dt = store.parse_when(when)
    if dt is None:
        return f"I couldn't understand the time '{when}'. Try something like 'in 20 minutes' or 'tomorrow at 9'."
    if dt <= store.now():
        return "That time has already passed."
    with store.LOCK:
        data = store.load()
        data["reminders"].append({"id": store.new_id(), "text": text, "fires_at": dt.isoformat(timespec="seconds")})
        store.save(data)
    return f"Okay, I'll remind you {store.human_time(dt)}: {text}."


@tool("list_schedule", "List active timers and reminders.", side_effect="none")
def list_schedule() -> str:
    data = store.load()
    rows: list[tuple[str, str]] = []
    for t in data["timers"]:
        d = store.parse_when(t["fires_at"])
        rows.append((t["fires_at"], f"{t['id']}: timer{' ' + t['label'] if t.get('label') else ''} {store.human_time(d) if d else ''}"))
    for r in data["reminders"]:
        d = store.parse_when(r["fires_at"])
        rows.append((r["fires_at"], f"{r['id']}: reminder '{r['text']}' {store.human_time(d) if d else ''}"))
    if not rows:
        return "Nothing is scheduled."
    return "\n".join(line for _, line in sorted(rows))


@tool(
    "cancel",
    "Cancel a timer or reminder by id or by describing it.",
    {"type": "object", "properties": {"query_or_id": {"type": "string"}}, "required": ["query_or_id"]},
    side_effect="local",
)
def cancel(query_or_id: str) -> str:
    with store.LOCK:
        data = store.load()
        hits: list[tuple[str, dict[str, Any]]] = [
            ("timers", i) for i in store.find(data["timers"], query_or_id, ("label",))
        ] + [("reminders", i) for i in store.find(data["reminders"], query_or_id, ("text",))]
        if not hits:
            return "I couldn't find a timer or reminder matching that."
        if len(hits) > 1:
            names = "; ".join(f"{i['id']}: {i.get('text') or i.get('label') or 'timer'}" for _, i in hits)
            return f"That matches more than one: {names}. Which one should I cancel?"
        key, item = hits[0]
        data[key] = [i for i in data[key] if i["id"] != item["id"]]
        store.save(data)
    return f"Cancelled {item.get('text') or item.get('label') or 'the timer'}."


@tool(
    "create_routine",
    "Create a routine: a prompt FRIDAY runs automatically at a time on chosen days.",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "prompt": {"type": "string", "description": "What FRIDAY should do or say when it runs."},
            "time": {"type": "string", "description": "HH:MM, 24 hour."},
            "days": {
                "type": "array",
                "items": {"type": "string", "enum": store.DAYS},
                "description": "Days of the week; omit for every day.",
            },
        },
        "required": ["name", "prompt", "time"],
    },
    side_effect="local",
)
def create_routine(name: str, prompt: str, time: str, days: list[str] | str | None = None) -> str:
    try:
        r = store.clean_routine({"name": name, "prompt": prompt, "time": time, "days": days if days else "daily"})
    except ValueError as exc:
        return str(exc)
    with store.LOCK:
        data = store.load()
        data["routines"].append(r)
        store.save(data)
    return f"Routine '{r['name']}' created for {r['time']} on {', '.join(r['days'])}."


@tool("list_routines", "List the user's routines.", side_effect="none")
def list_routines() -> str:
    rs = store.load()["routines"]
    if not rs:
        return "You have no routines."
    return "\n".join(
        f"{r['id']}: {r['name']} at {r['time']} on {', '.join(r['days'])} ({'on' if r.get('enabled') else 'off'})" for r in rs
    )


@tool(
    "delete_routine",
    "Delete a routine by id or name.",
    {"type": "object", "properties": {"query_or_id": {"type": "string"}}, "required": ["query_or_id"]},
    side_effect="local",
)
def delete_routine(query_or_id: str) -> str:
    with store.LOCK:
        data = store.load()
        hits = store.find(data["routines"], query_or_id, ("name",))
        if not hits:
            return "I couldn't find a routine matching that."
        if len(hits) > 1:
            return "That matches more than one routine: " + "; ".join(f"{r['id']}: {r['name']}" for r in hits) + ". Which one?"
        data["routines"] = [r for r in data["routines"] if r["id"] != hits[0]["id"]]
        store.save(data)
    return f"Deleted routine '{hits[0]['name']}'."
