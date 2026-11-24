"""Rain radar frames from RainViewer."""
from __future__ import annotations

from typing import Any

from mcp_servers.world import common
from mcp_servers.world.common import WorldError

URL = "https://api.rainviewer.com/public/weather-maps.json"
TTL = 300
ZOOM = 7
ATTRIBUTION = "Radar: RainViewer"
TILE_SUFFIX = "/256/{z}/{x}/{y}/2/1_1.png"


def build(raw: dict[str, Any], lat: float, lon: float) -> dict[str, Any]:
    host = str(raw.get("host") or "").rstrip("/")
    past = ((raw.get("radar") or {}).get("past")) or []
    frames = [{"time": int(f["time"]), "path": f["path"], "tile": host + f["path"] + TILE_SUFFIX}
              for f in past[-6:] if isinstance(f, dict) and "time" in f and "path" in f]
    if not host or not frames:
        raise WorldError("No radar frames available.")
    return {"status": "ok", "host": host, "frames": frames, "lat": lat, "lon": lon, "zoom": ZOOM,
            "tile_template": host + "{path}" + TILE_SUFFIX, "attribution": ATTRIBUTION}


def get_radar() -> dict[str, Any]:
    """Payload for GET /api/radar. {"status": "hidden"} when off; never raises."""
    if not common.feature_on("radar"):
        return {"status": "hidden"}
    try:
        lat, lon = common.location()
        return build(common.fetch("GET", URL, ttl=TTL), lat, lon)
    except WorldError:
        return {"status": "error"}
    except Exception:  # noqa: BLE001
        return {"status": "error"}
