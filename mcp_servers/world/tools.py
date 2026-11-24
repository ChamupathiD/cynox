"""World voice tools: planes overhead, satellite passes, launches, safety, travel time. Read-only; never raise."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from core.tools import tool
from mcp_servers.world import commute, planes, safety, sky
from mcp_servers.world.common import WorldError

log = logging.getLogger("world")


def _safe(fn: Callable[[], str]) -> str:
    try:
        return fn()
    except WorldError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001
        log.info("world tool failed", exc_info=True)
        return f"That didn't work: {exc}"


@tool(
    "what_is_flying_over",
    "List the nearest aircraft flying near the user right now (callsign, type, altitude, direction, route). Live data from adsb.lol.",
    {"type": "object", "properties": {"radius_km": {"type": "number", "description": "Search radius in km (default 40, max 92)."}}},
)
def what_is_flying_over(radius_km: float = 40) -> str:
    return _safe(lambda: planes.spoken(planes.overhead(radius_km)))


@tool(
    "next_passes",
    "When a satellite (default the ISS; also e.g. Tiangong) will next pass over the user: rise, peak, set, direction and whether it is visible.",
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Satellite name, default ISS."},
            "days": {"type": "number", "description": "How many days ahead (1-10, default 3)."},
            "visible_only": {"type": "boolean", "description": "Only passes visible to the naked eye (default true)."},
        },
    },
)
def next_passes(name: str = "ISS", days: float = 3, visible_only: bool = True) -> str:
    def run() -> str:
        res = sky.next_passes(name or "ISS", days, bool(visible_only))
        return sky.passes_spoken(res, "ISS" if (name or "ISS").strip().lower() == "iss" else res["satellite"])

    return _safe(run)


@tool(
    "launches_today",
    "Rocket launches scheduled today (or the next few days): rocket, provider, pad and time in the user's timezone.",
    {"type": "object", "properties": {"days": {"type": "integer", "description": "Days to look ahead, default 1 (today)."}}},
)
def launches_today(days: int = 1) -> str:
    return _safe(lambda: sky.launches_spoken(sky.launches_in_window(days)))


@tool(
    "safety_check",
    "Check for earthquakes in the last 24 hours and active GDACS disaster alerts (cyclones, floods, volcanoes, wildfires) near the user.",
)
def safety_check() -> str:
    return _safe(lambda: safety.spoken(safety.fetch_events()))


@tool(
    "travel_time",
    "How long it takes to get to a place, with distance. Starts from home if one is set, otherwise from the user's location.",
    {
        "type": "object",
        "properties": {
            "destination": {"type": "string", "description": "Place name or address."},
            "mode": {"type": "string", "enum": ["driving", "walking", "cycling"], "description": "Defaults to the user's setting."},
            "from_place": {"type": "string", "description": "Optional start place; default home or current location."},
        },
        "required": ["destination"],
    },
)
def travel_time(destination: str, mode: str | None = None, from_place: str | None = None) -> str:
    return _safe(lambda: commute.travel_spoken(commute.travel(destination, mode, from_place)))
