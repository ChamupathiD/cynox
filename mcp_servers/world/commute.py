"""Travel time and leave-by: Photon/Nominatim geocoding + OSRM routing (keyless)."""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Any

from core import settings
from mcp_servers.world import common
from mcp_servers.world.common import WorldError

log = logging.getLogger("world.commute")

PHOTON_URL = "https://photon.komoot.io/api/"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://routing.openstreetmap.de/routed-{server}/route/v1/{profile}/{coords}"
MODES = {"driving": ("car", "driving", "by car"), "walking": ("foot", "foot", "on foot"), "cycling": ("bike", "bike", "by bike")}
MODE_ALIASES = {"car": "driving", "drive": "driving", "drove": "driving", "walk": "walking", "foot": "walking",
                "bike": "cycling", "cycle": "cycling", "bicycle": "cycling"}
BUFFER = timedelta(minutes=10)
LEAVE_TTL = 900
ATTRIBUTION = common.ATTRIBUTIONS["commute"]
GEO_TTL = 24 * 3600


def norm_mode(mode: str | None) -> str:
    m = (mode or "").strip().lower()
    m = MODE_ALIASES.get(m, m)
    return m if m in MODES else common.world_settings().get("commute_mode", "driving")


# ---------- geocoding ----------


def geocode(query: str, timeout: float = common.TIMEOUT) -> tuple[float, float, str]:
    """Place text -> (lat, lon, label). Photon biased to the user, Nominatim as fallback."""
    q = (query or "").strip()
    if not q:
        raise WorldError("I need a place to look up.")
    try:
        ulat, ulon = common.location()
    except WorldError:
        ulat = ulon = None
    key = f"geo|{q.lower()}"
    hit = common.cache_get(key, GEO_TTL)
    if hit:
        return hit
    res: tuple[float, float, str] | None = None
    try:
        params: dict[str, Any] = {"q": q, "limit": 1}
        if ulat is not None:
            params.update(lat=round(ulat, 3), lon=round(ulon, 3))
        data = common.fetch("GET", PHOTON_URL, params=params, ttl=GEO_TTL, timeout=timeout)
        feats = data.get("features") or []
        if feats:
            lon, lat = feats[0]["geometry"]["coordinates"][:2]
            pr = feats[0].get("properties") or {}
            res = (float(lat), float(lon), ", ".join(x for x in (pr.get("name"), pr.get("city")) if x) or q)
    except (WorldError, KeyError, TypeError, ValueError, AttributeError):
        res = None
    if res is None:
        common.throttle("nominatim", 1.0)
        try:
            data = common.fetch("GET", NOMINATIM_URL, params={"q": q, "format": "jsonv2", "limit": 1}, ttl=GEO_TTL, timeout=timeout)
            if data:
                res = (float(data[0]["lat"]), float(data[0]["lon"]), str(data[0].get("display_name") or q).split(",")[0])
        except (WorldError, KeyError, TypeError, ValueError, IndexError):
            res = None
    if res is None:
        raise WorldError(f"I couldn't find a place called {q}.")
    common.cache_put(key, res)
    return res


def geocode_area(query: str, timeout: float = common.TIMEOUT) -> tuple[float, float, str, Any]:
    """Like geocode() but also returns Photon's place type (country/state/city/district/...; None when unknown),
    or a float radius in km when Photon's extent says the place is large (country, island).

    Photon is not location-biased here (an area name like a country must not be pulled toward the user).
    Falls back to geocode() (kind None) when Photon has nothing. Raises WorldError when nothing is found.
    """
    q = (query or "").strip()
    if not q:
        raise WorldError("I need a place to look up.")
    key = f"geoarea|{q.lower()}"
    hit = common.cache_get(key, GEO_TTL)
    if hit:
        return hit
    try:
        data = common.fetch("GET", PHOTON_URL, params={"q": q, "limit": 1}, ttl=GEO_TTL, timeout=timeout)
        feat = (data.get("features") or [])[0]
        lon, lat = feat["geometry"]["coordinates"][:2]
        pr = feat.get("properties") or {}
        kind: Any = pr.get("type") or pr.get("osm_value") or None
        ext = pr.get("extent")  # [min_lon, max_lat, max_lon, min_lat]; a big box (country, island) beats the type
        if isinstance(ext, list) and len(ext) == 4:
            dlat = abs(float(ext[1]) - float(ext[3])) * 111.0
            dlon = abs(float(ext[2]) - float(ext[0])) * 111.0 * max(0.2, math.cos(math.radians(float(lat))))
            half = max(dlat, dlon) / 2
            if half >= 100:
                kind = round(min(half * 1.1, 600.0), 0)
        res = (float(lat), float(lon), str(pr.get("name") or q), kind)
    except (WorldError, KeyError, TypeError, ValueError, AttributeError, IndexError):
        lat, lon, label = geocode(q, timeout)
        res = (lat, lon, label, None)
    common.cache_put(key, res)
    return res


def home_point() -> tuple[float, float, str] | None:
    """The configured home (geocoded once and saved), or None when unset."""
    w = common.world_settings()
    home = (w.get("home") or "").strip()
    if not home:
        return None
    if w.get("home_lat") is not None and w.get("home_lon") is not None:
        return float(w["home_lat"]), float(w["home_lon"]), home
    lat, lon, _ = geocode(home)
    try:
        settings.save_settings({"world": {"home_lat": lat, "home_lon": lon}})
    except settings.SettingsError:
        pass
    return lat, lon, home


# ---------- routing ----------


def route(origin: tuple[float, float], dest: tuple[float, float], mode: str, timeout: float = common.TIMEOUT) -> dict[str, float]:
    server, profile, _ = MODES[mode]
    coords = f"{origin[1]:.5f},{origin[0]:.5f};{dest[1]:.5f},{dest[0]:.5f}"
    common.throttle("osrm", 1.0)
    data = common.fetch("GET", OSRM_URL.format(server=server, profile=profile, coords=coords),
                        params={"overview": "false"}, ttl=300, timeout=timeout)
    try:
        r = data["routes"][0]
        return {"seconds": float(r["duration"]), "km": float(r["distance"]) / 1000}
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise WorldError("I couldn't work out a route there.") from exc


def round_minutes(seconds: float) -> int:
    m = seconds / 60
    return max(1, round(m)) if m < 10 else int(round(m / 5) * 5)


def duration_text(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    h, m = divmod(minutes, 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minutes" if m else "")


def travel(destination: str, mode: str | None = None, from_place: str | None = None, timeout: float = common.TIMEOUT) -> dict[str, Any]:
    mode = norm_mode(mode)
    dest = geocode(destination, timeout)
    fp = (from_place or "").strip().lower()
    here = (*common.location(), "here")
    if fp in ("here", "me", "my location", "current location"):
        o, origin_label = here[:2], "here"
    elif fp in ("", "home"):
        try:
            h = home_point()
        except WorldError:
            h = None
        o, origin_label = (h[:2], "home") if h else (here[:2], "here")
    else:
        g = geocode(from_place or "", timeout)
        o, origin_label = g[:2], g[2]
    r = route((o[0], o[1]), (dest[0], dest[1]), mode, timeout)
    minutes = round_minutes(r["seconds"])
    return {"status": "ok", "mode": mode, "minutes": minutes, "seconds": r["seconds"], "km": round(r["km"], 1),
            "destination": destination.strip(), "place": dest[2], "from": origin_label, "attribution": ATTRIBUTION}


def travel_spoken(t: dict[str, Any]) -> str:
    return (f"About {duration_text(t['minutes'])} {MODES[t['mode']][2]} to {t['destination']}, "
            f"{t['km']:g} km from {t['from']}. {ATTRIBUTION}.")


# ---------- leave-by for the Today dashboard ----------


def leave_by_for(start: datetime, minutes: int) -> datetime:
    return start - timedelta(minutes=minutes) - BUFFER


def _next_event(items: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    for it in sorted(items, key=lambda i: i.get("start") or ""):
        if it.get("all_day") or not (it.get("location") or "").strip():
            continue
        try:
            if datetime.fromisoformat(it["start"]) > now:
                return it
        except (KeyError, ValueError):
            continue
    return None


def annotate_events(ev: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Add leave_by + travel_min to the next located event of today's list (cached 15 min). Never raises."""
    try:
        if not common.feature_on("commute") or ev.get("status") != "ok":
            return ev
        now = now or datetime.now().astimezone()
        it = _next_event(ev.get("items") or [], now)
        if it is None:
            return ev
        key = f"leave|{it['title']}|{it['start']}|{it['location']}|{common.world_settings()['commute_mode']}"
        res = common.cache_get(key, LEAVE_TTL)
        if res is None:
            try:
                t = travel(it["location"], timeout=4)
                res = {"travel_min": t["minutes"], "mode": t["mode"]}
            except WorldError:
                res = {}  # negative-cache so a bad address doesn't re-hit the network on every refresh
            common.cache_put(key, res)
        if res:
            it["travel_min"] = res["travel_min"]
            it["leave_by"] = leave_by_for(datetime.fromisoformat(it["start"]), res["travel_min"]).isoformat()
            it["travel_mode"] = res["mode"]
    except Exception:  # noqa: BLE001
        log.info("leave-by failed", exc_info=True)
    return ev


def leave_by_line(ev: dict[str, Any]) -> str | None:
    for it in ev.get("items") or []:
        if it.get("leave_by"):
            lb = datetime.fromisoformat(it["leave_by"])
            return (f"Leave by {common.hhmm(lb)} for {it['title']} — about {duration_text(it['travel_min'])} "
                    f"{MODES.get(it.get('travel_mode', 'driving'), MODES['driving'])[2]}.")
    return None
