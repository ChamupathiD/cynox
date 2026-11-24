"""Aggregate everything the Today dashboard needs."""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from core import settings
from mcp_servers.dashboard import activity, calendar, mac, weather


def greeting(hour: int, name: str) -> str:
    if 5 <= hour <= 11:
        part = "Good morning"
    elif 12 <= hour <= 16:
        part = "Good afternoon"
    elif 17 <= hour <= 21:
        part = "Good evening"
    else:
        part = "Hey"
    return f"{part}, {name}"


HIDDEN = {"status": "hidden"}


async def today() -> dict[str, Any]:
    s = settings.load_settings()
    tiles = s["tiles"]

    async def section(tile: str, fn, *args):
        return await asyncio.to_thread(fn, *args) if tiles.get(tile, True) else dict(HIDDEN)

    w, ev, rem, m, act = await asyncio.gather(
        section("weather", weather.get_weather),
        section("calendar", calendar.get_events, 0),
        section("reminders", calendar.get_reminders),
        section("mac", mac.get_mac),
        asyncio.to_thread(activity.actions_today),
    )
    if s["world"]["enabled"] and s["world"]["commute"] and ev.get("status") == "ok":
        from mcp_servers.world import commute  # leave-by for the next located event; never blocks the dashboard for long

        try:
            ev = await asyncio.wait_for(asyncio.to_thread(commute.annotate_events, ev), 7)
        except Exception:  # noqa: BLE001
            pass
    now = datetime.now().astimezone()
    return {
        "now": now.isoformat(),
        "name": s["name"],
        "greeting": greeting(now.hour, s["name"]),
        "weather": w,
        "events": ev,
        "reminders": rem,
        "mac": m,
        "activity": act,
        "inbox": dict(HIDDEN) if not tiles.get("inbox", True) else {"status": "not_connected"},
    }
