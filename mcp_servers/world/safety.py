"""Nearby earthquakes (USGS) and disasters (GDACS): on-demand check plus a background watcher."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from core import settings
from mcp_servers.world import common
from mcp_servers.world.common import WorldError

log = logging.getLogger("world.safety")

USGS_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson"
GDACS_URL = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
SOURCE_TTL = 300
SEEN_KEEP = 7 * 86400
MAX_ALERTS_PER_RUN = 3
HTTP_TIMEOUT = 6.0
GDACS_NAMES = {"TC": "tropical cyclone", "EQ": "earthquake", "FL": "flood", "VO": "volcano", "WF": "wildfire"}
ATTRIBUTION = common.ATTRIBUTIONS["safety"]

_last: dict[str, Any] = {"status": "pending", "events": [], "checked": None}


def _seen_path():
    return settings.data_dir() / "world_seen.json"


def load_seen() -> dict[str, float]:
    try:
        d = json.loads(_seen_path().read_text())
        return {k: float(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_seen(seen: dict[str, float]) -> None:
    cut = time.time() - SEEN_KEEP
    try:
        _seen_path().write_text(json.dumps({k: v for k, v in seen.items() if v >= cut}))
    except OSError:
        log.info("could not save world_seen.json")


# ---------- parsing ----------


def parse_quakes(raw: dict[str, Any], lat: float, lon: float, radius_km: float, now_ms: float | None = None) -> list[dict[str, Any]]:
    out = []
    for f in (raw or {}).get("features") or []:
        try:
            qlon, qlat = f["geometry"]["coordinates"][:2]
            p = f["properties"]
            d = common.haversine_km(lat, lon, qlat, qlon)
            if d > radius_km:
                continue
            ts = float(p["time"]) / 1000
            out.append({
                "id": f"usgs:{f.get('id') or p.get('code')}", "source": "USGS", "kind": "earthquake",
                "magnitude": p.get("mag"), "place": p.get("place") or "", "time": ts,
                "lat": qlat, "lon": qlon, "distance_km": round(d), "url": p.get("url"),
                "direction": common.compass(common.bearing_deg(lat, lon, qlat, qlon)),
            })
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda e: e["distance_km"])
    return out


def _bbox_distance(lat: float, lon: float, bbox: list[float]) -> float:
    """Distance from the user to the nearest point of a [minlon, minlat, maxlon, maxlat] box."""
    minlon, minlat, maxlon, maxlat = bbox
    return common.haversine_km(lat, lon, min(max(lat, minlat), maxlat), min(max(lon, minlon), maxlon))


def parse_gdacs(raw: dict[str, Any] | None, lat: float, lon: float, radius_km: float, since: datetime | None = None) -> list[dict[str, Any]]:
    out = []
    for f in (raw or {}).get("features") or []:
        try:
            p = f["properties"]
            if p.get("alertlevel") not in ("Orange", "Red"):
                continue
            clon, clat = f["geometry"]["coordinates"][:2]
            d = common.haversine_km(lat, lon, clat, clon)
            bbox = f.get("bbox")
            if p.get("eventtype") == "TC" and isinstance(bbox, list) and len(bbox) == 4:
                d = min(d, _bbox_distance(lat, lon, [float(x) for x in bbox]))  # cyclone track extent, not just its centre
            if d > radius_km:
                continue
            end = datetime.fromisoformat(str(p.get("todate") or p["fromdate"])).replace(tzinfo=timezone.utc)
            if since and end < since and str(p.get("iscurrent")).lower() != "true":
                continue
            start = datetime.fromisoformat(str(p["fromdate"])).replace(tzinfo=timezone.utc)
            et = p.get("eventtype")
            out.append({
                "id": f"gdacs:{et}{p.get('eventid')}", "source": "GDACS", "kind": GDACS_NAMES.get(et, str(et)),
                "event_type": et, "alert": p.get("alertlevel"), "name": p.get("name") or p.get("eventname") or "",
                "country": p.get("country") or "", "severity": (p.get("severitydata") or {}).get("severitytext"),
                "time": start.timestamp(), "lat": clat, "lon": clon, "distance_km": round(d),
                "direction": common.compass(common.bearing_deg(lat, lon, clat, clon)),
                "url": (p.get("url") or {}).get("report"),
            })
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda e: e["distance_km"])
    return out


def _drop_duplicate_quakes(gdacs: list[dict[str, Any]], quakes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A GDACS earthquake that USGS already reports (same place, within 3 h) is the same event."""
    keep = []
    for g in gdacs:
        if g["event_type"] == "EQ" and any(
            common.haversine_km(g["lat"], g["lon"], q["lat"], q["lon"]) < 150 and abs(g["time"] - q["time"]) < 3 * 3600
            for q in quakes
        ):
            continue
        keep.append(g)
    return keep


# ---------- text ----------


def describe(e: dict[str, Any], now: float | None = None) -> str:
    now = now or time.time()
    where = f"about {e['distance_km']} km to the {e['direction']} of you"
    if e["source"] == "USGS":
        ago = max(0, int((now - e["time"]) / 60))
        when = f"{ago} minutes ago" if ago < 90 else f"{ago // 60} hours ago"
        return f"A magnitude {e['magnitude']} earthquake struck {where}, {e['place']}, {when}."
    label = e["name"] or f"{e['kind']} in {e['country']}".strip()
    sev = f" ({e['severity']})" if e.get("severity") else ""
    return f"GDACS {e['alert']} alert: {label}{sev}, {where}."


# ---------- fetch + check ----------


def fetch_events(radius_km: float | None = None, timeout: float = HTTP_TIMEOUT) -> dict[str, Any]:
    """Nearby quakes (24 h) and Orange/Red GDACS events. One source failing doesn't hide the other."""
    lat, lon = common.location()
    radius = float(radius_km or common.world_settings()["alert_radius_km"])
    events: list[dict[str, Any]] = []
    errors = 0
    quakes: list[dict[str, Any]] = []
    try:
        quakes = parse_quakes(common.fetch("GET", USGS_URL, ttl=SOURCE_TTL, timeout=timeout), lat, lon, radius)
    except WorldError:
        errors += 1
    gd: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    try:
        raw = common.fetch("GET", GDACS_URL, ttl=SOURCE_TTL, timeout=timeout, empty_ok=True, params={
            "alertlevel": "Orange;Red", "eventlist": "TC;EQ;FL;VO;WF",
            "fromdate": (now - timedelta(days=7)).strftime("%Y-%m-%d"), "todate": (now + timedelta(days=1)).strftime("%Y-%m-%d"),
        })
        gd = parse_gdacs(raw, lat, lon, radius, since=now - timedelta(days=1))
    except WorldError:
        errors += 1
    events = quakes + _drop_duplicate_quakes(gd, quakes)
    events.sort(key=lambda e: e["distance_km"])
    status = "ok" if errors < 2 else "error"
    res = {"status": status, "radius_km": round(radius), "events": events, "checked": datetime.now().astimezone().isoformat(),
           "attribution": ATTRIBUTION}
    if status == "ok":
        _last.update(res)
    return res


def last_result() -> dict[str, Any]:
    return dict(_last, attribution=ATTRIBUTION)


def spoken(res: dict[str, Any]) -> str:
    if res["status"] != "ok":
        return "I couldn't reach the earthquake and disaster feeds just now."
    if not res["events"]:
        return "All quiet near you."
    return " ".join(describe(e) for e in res["events"][:4]) + f" {ATTRIBUTION}."


def overview_line() -> str | None:
    """One sentence for the day overview, only when something is near."""
    if not common.feature_on("safety"):
        return None
    try:
        res = fetch_events(timeout=4)
    except Exception:  # noqa: BLE001
        return None
    if res["status"] == "ok" and res["events"]:
        return "Heads up: " + describe(res["events"][0])
    return None


# ---------- background watcher ----------


async def watch_once() -> list[dict[str, Any]]:
    """Check feeds; alert (once per id) on new nearby events. Returns the events alerted."""
    if not common.feature_on("safety"):
        return []
    try:
        res = await asyncio.to_thread(fetch_events)
    except Exception:  # noqa: BLE001
        log.info("safety watch failed", exc_info=True)
        return []
    if res["status"] != "ok":
        return []
    seen = load_seen()
    fresh = [e for e in res["events"] if e["id"] not in seen]
    now = time.time()
    for e in res["events"]:
        seen.setdefault(e["id"], now)
    save_seen(seen)
    alerted = fresh[:MAX_ALERTS_PER_RUN]
    if alerted:
        from mcp_servers.scheduler.engine import scheduler

        for e in alerted:
            try:
                await scheduler.fire("safety", {"id": e["id"], "text": describe(e)})
            except Exception:  # noqa: BLE001
                log.info("safety alert failed", exc_info=True)
    return alerted
