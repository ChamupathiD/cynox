"""Mac vitals via psutil."""
from __future__ import annotations

from typing import Any

import psutil

from mcp_servers.dashboard.cache import guarded

psutil.cpu_percent(interval=None)  # priming call


def _read() -> dict[str, Any]:
    batt = None
    try:
        b = psutil.sensors_battery()
        if b is not None:
            batt = {"percent": int(round(b.percent)), "charging": bool(b.power_plugged)}
    except Exception:  # noqa: BLE001
        batt = None
    du = psutil.disk_usage("/")
    return {
        "status": "ok",
        "battery": batt,
        "memory_percent": int(round(psutil.virtual_memory().percent)),
        "disk_free_gb": round(du.free / 1e9, 1),
        "disk_percent_used": int(round(du.percent)),
        "cpu_percent": int(round(psutil.cpu_percent(interval=None))),
    }


def get_mac() -> dict[str, Any]:
    return guarded("mac", 5, 3, _read)
