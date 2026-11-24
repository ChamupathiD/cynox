"""HTTP routes for the World features, plus registration of their background jobs with the scheduler."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter

from core import settings
from mcp_servers.world import common, planes, radar, safety, sky
from mcp_servers.world.common import WorldError

router = APIRouter()
HIDDEN = {"status": "hidden"}


def world_view() -> dict[str, Any]:
    s = settings.load_settings()
    w = s["world"]
    feats = {f: common.feature_on(f, s) for f in (*common.FEATURES, "globe", "iss_reminders")}
    return {
        "enabled": bool(w["enabled"]), "features": feats, "alert_radius_km": w["alert_radius_km"],
        "attributions": [common.ATTRIBUTIONS[f] for f in common.FEATURES if feats.get(f)],
    }


def _overhead() -> dict[str, Any]:
    if not common.feature_on("planes"):
        return dict(HIDDEN)
    try:
        return planes.overhead(routes=False)
    except WorldError as exc:
        return {"status": "error", "message": str(exc)}


def _passes() -> dict[str, Any]:
    if not common.feature_on("sky"):
        return dict(HIDDEN)
    try:
        return sky.passes_json(sky.next_passes("ISS", 3, True))
    except WorldError as exc:
        return {"status": "error", "message": str(exc)}


def _safety() -> dict[str, Any]:
    if not common.feature_on("safety"):
        return dict(HIDDEN)
    try:
        res = safety.fetch_events()
        return res if res["status"] == "ok" else {**safety.last_result(), "status": "error"}
    except WorldError as exc:
        return {"status": "error", "message": str(exc)}


@router.get("/api/world")
async def api_world() -> dict:
    return world_view()


@router.get("/api/world/overhead")
async def api_overhead() -> dict:
    return await asyncio.to_thread(_overhead)


@router.get("/api/world/passes")
async def api_passes() -> dict:
    return await asyncio.to_thread(_passes)


@router.get("/api/world/safety")
async def api_safety() -> dict:
    return await asyncio.to_thread(_safety)


@router.get("/api/radar")
async def api_radar() -> dict:
    return await asyncio.to_thread(radar.get_radar)


def register_jobs(sched: Any) -> None:
    """Hook the background jobs into the scheduler loop (idempotent)."""
    sched.register_periodic("world.safety", 600, safety.watch_once, first_delay=45)
    sched.register_periodic("world.iss", 6 * 3600, sky.iss_reminder_job, first_delay=60)
