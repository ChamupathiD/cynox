"""Aircraft overhead via adsb.lol (keyless, ODbL)."""
from __future__ import annotations

from typing import Any

from mcp_servers.world import common
from mcp_servers.world.common import WorldError

POINT_URL = "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}"
ROUTE_URL = "https://vrs-standing-data.adsb.lol/routes/{prefix}/{callsign}.json"  # what adsb.lol's /api/0/route redirects to; /routeset now returns an empty 201
MAX_NM = 50
KM_PER_NM = 1.852
ATTRIBUTION = common.ATTRIBUTIONS["planes"]


def parse_aircraft(raw: dict[str, Any], lat: float, lon: float, limit: int = 5) -> list[dict[str, Any]]:
    """Nearest airborne aircraft with a position, as clean dicts."""
    out: list[dict[str, Any]] = []
    for ac in (raw or {}).get("ac") or []:
        try:
            alat, alon = float(ac["lat"]), float(ac["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        alt = ac.get("alt_baro")
        if alt == "ground" or ac.get("alt_baro") is None and ac.get("alt_geom") is None:
            continue
        if alt is None or isinstance(alt, str):
            alt = ac.get("alt_geom")
        alt_ft = int(alt) if isinstance(alt, (int, float)) else None
        gs = ac.get("gs")
        track = ac.get("track", ac.get("true_heading"))
        d = common.haversine_km(lat, lon, alat, alon)
        out.append({
            "callsign": str(ac.get("flight") or "").strip() or None,
            "registration": ac.get("r") or None,
            "type": ac.get("t") or None,
            "lat": alat, "lon": alon,
            "altitude_ft": alt_ft,
            "altitude_m": round(alt_ft * 0.3048) if alt_ft is not None else None,
            "speed_kt": round(gs) if isinstance(gs, (int, float)) else None,
            "speed_kmh": round(gs * KM_PER_NM) if isinstance(gs, (int, float)) else None,
            "heading": round(track) if isinstance(track, (int, float)) else None,
            "distance_km": round(d, 1),
            "direction": common.compass(common.bearing_deg(lat, lon, alat, alon)),
            "origin": None, "destination": None,
        })
    out.sort(key=lambda a: a["distance_km"])
    return out[:limit]


def _route_for(callsign: str) -> dict[str, Any] | None:
    key = f"route|{callsign}"
    hit = common.cache_get(key, 3600)
    if hit is not None:
        return hit or None
    try:
        data = common.fetch("GET", ROUTE_URL.format(prefix=callsign[:2], callsign=callsign), ttl=3600, timeout=6)
    except WorldError:
        common.cache_put(key, {})  # unknown callsign (404) or offline: don't retry on every refresh
        return None
    return data if isinstance(data, dict) else None


def _attach_routes(planes: list[dict[str, Any]]) -> None:
    """Best effort: fill origin/destination from adsb.lol's route data. Silent on any failure."""
    from concurrent.futures import ThreadPoolExecutor

    todo = [p for p in planes if p["callsign"]]
    if not todo:
        return
    with ThreadPoolExecutor(max_workers=len(todo)) as pool:
        routes = list(pool.map(lambda p: _route_for(p["callsign"]), todo))
    for p, r in zip(todo, routes):
        airports = (r or {}).get("_airports") or []
        if len(airports) >= 2 and all(isinstance(a, dict) for a in airports):
            names = [a.get("location") or a.get("name") for a in (airports[0], airports[-1])]
            p["origin"], p["destination"] = names
            p["origin_code"] = airports[0].get("iata") or airports[0].get("icao")
            p["destination_code"] = airports[-1].get("iata") or airports[-1].get("icao")


def overhead(radius_km: float = 40, limit: int = 5, routes: bool = True) -> dict[str, Any]:
    lat, lon = common.location()
    try:
        radius_km = float(radius_km)
    except (TypeError, ValueError):
        radius_km = 40.0
    nm = max(1, min(MAX_NM, round(radius_km / KM_PER_NM)))
    raw = common.fetch("GET", POINT_URL.format(lat=round(lat, 4), lon=round(lon, 4), radius=nm), ttl=30)  # keyless limit: 500 requests/day
    planes = parse_aircraft(raw, lat, lon, limit)
    if routes:
        _attach_routes(planes)
    return {"status": "ok", "radius_km": round(nm * KM_PER_NM), "total": len((raw or {}).get("ac") or []),
            "aircraft": planes, "attribution": ATTRIBUTION}


def _describe(p: dict[str, Any]) -> str:
    who = p["callsign"] or p["registration"] or "An aircraft"
    extra = ", ".join(x for x in (p["type"], p["registration"] if p["callsign"] else None) if x)
    s = f"{who}{' (' + extra + ')' if extra else ''} is {p['distance_km']:g} km to the {p['direction']}"
    if p["altitude_ft"] is not None:
        s += f" at {p['altitude_ft']:,} feet ({p['altitude_m']:,} metres)"
    if p["heading"] is not None:
        s += f", heading {common.compass(p['heading'])}"
    if p["speed_kmh"] is not None:
        s += f" at about {p['speed_kmh']} km/h"
    if p.get("origin") and p.get("destination"):
        s += f", flying {p['origin']} to {p['destination']}"
    return s + "."


def spoken(res: dict[str, Any]) -> str:
    planes = res["aircraft"]
    if not planes:
        return f"No aircraft in range right now (within {res['radius_km']} km). {ATTRIBUTION}."
    head = f"{len(planes)} aircraft nearby within {res['radius_km']} km. " if len(planes) > 1 else "One aircraft nearby. "
    return head + " ".join(_describe(p) for p in planes) + f" {ATTRIBUTION}."
