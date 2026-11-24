"""Append-only tool activity log (data/activity.jsonl)."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from core import settings


def _path():
    return settings.data_dir() / "activity.jsonl"


def log_call(tool: str, ok: bool, args: dict[str, Any] | None = None) -> None:
    try:
        rec: dict[str, Any] = {"ts": datetime.now().astimezone().isoformat(), "tool": tool, "ok": bool(ok)}
        if args:
            rec["args"] = args
        line = json.dumps(rec, default=str)
        with _path().open("a") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001 - logging must never break a tool call
        pass


def actions_today() -> dict[str, Any]:
    today = datetime.now().astimezone().date()
    n = 0
    try:
        with _path().open() as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    if rec.get("ok") and datetime.fromisoformat(rec["ts"]).astimezone().date() == today:
                        n += 1
                except (ValueError, KeyError, TypeError):
                    continue
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001
        return {"status": "error", "actions_today": 0}
    return {"status": "ok", "actions_today": n}


def label_for(tool: str, args: dict[str, Any] | None) -> str:
    a = args or {}
    n = str(a.get("name") or "").strip()
    try:
        if tool == "open_app" and n:
            return f"Opened {n}"
        if tool == "quit_app" and n:
            return f"Quit {n}"
        if tool == "set_volume" and "level" in a:
            return f"Set volume to {int(round(float(a['level'])))}%"
        if tool == "get_volume":
            return "Checked the volume"
        if tool == "create_note" and a.get("title"):
            return f'Note "{a["title"]}"'
        if tool == "add_reminder" and a.get("title"):
            return f'Reminder "{a["title"]}"'
        if tool == "travel_time" and a.get("destination"):
            return f"Travel time to {str(a['destination']).strip()}"
        if tool == "next_passes":
            n = str(a.get("name") or "ISS").strip()
            return f"{n if n.lower() != 'iss' else 'ISS'} passes"
    except (TypeError, ValueError):
        pass
    fixed = {
        "get_datetime": "Checked the time",
        "get_weather": "Checked the weather",
        "get_events": "Checked your calendar",
        "get_reminders": "Checked your reminders",
        "get_today_overview": "Read your day overview",
        "what_is_flying_over": "Checked planes overhead",
        "next_passes": "ISS passes",
        "launches_today": "Launches today",
        "safety_check": "Safety check",
        "travel_time": "Travel time",
    }
    return fixed.get(tool) or tool.replace("_", " ").capitalize()


def recent_actions(limit: int = 10) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        lines = _path().read_text().splitlines()
    except OSError:
        return out
    for line in reversed(lines):
        try:
            rec = json.loads(line)
            out.append({"ts": rec["ts"], "tool": rec["tool"], "label": label_for(rec["tool"], rec.get("args")),
                        "ok": bool(rec.get("ok"))})
        except (ValueError, KeyError, TypeError):
            continue
        if len(out) >= limit:
            break
    return out
