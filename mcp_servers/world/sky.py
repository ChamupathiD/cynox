"""Satellite passes (skyfield + CelesTrak TLEs) and upcoming launches (Launch Library 2)."""
from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from mcp_servers.world import common
from mcp_servers.world.common import WorldError

log = logging.getLogger("world.sky")

TLE_URL = "https://celestrak.org/NORAD/elements/gp.php"
TLE_TTL = 12 * 3600
TLE_GROUPS = ("stations", "visual")
LAUNCH_URLS = (
    "https://ll.thespacedevs.com/2.3.0/launches/upcoming/?limit=10",
    "https://ll.thespacedevs.com/2.2.0/launch/upcoming/?limit=10",
)
LAUNCH_TTL = 30 * 60
ALIASES = {"iss": "ISS (ZARYA)", "space station": "ISS (ZARYA)", "tiangong": "CSS (TIANHE)",
           "css": "CSS (TIANHE)", "chinese space station": "CSS (TIANHE)"}
EARTH_R_KM = 6371.0
MIN_ELEVATION = 10.0
ATTRIBUTION = "Satellite data: CelesTrak"
LAUNCH_ATTRIBUTION = "Launches: Launch Library 2 (The Space Devs)"
_last_launches: list[dict[str, Any]] | None = None


# ---------- TLE data ----------


def parse_tle(text: str) -> list[tuple[str, str, str]]:
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    out = []
    for i in range(len(lines) - 2):
        if lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            out.append((lines[i].strip(), lines[i + 1], lines[i + 2]))
    return out


def load_group(group: str) -> list[tuple[str, str, str]]:
    """TLEs for a CelesTrak group, cached 12 h on disk; falls back to a stale file if the fetch fails."""
    path = common.cache_dir() / f"celestrak-{group}.tle"
    if path.exists() and time.time() - path.stat().st_mtime < TLE_TTL:
        got = parse_tle(path.read_text())
        if got:
            return got
    try:
        text = common.fetch("GET", TLE_URL, params={"GROUP": group, "FORMAT": "tle"}, as_text=True, timeout=15)
        got = parse_tle(text)
        if not got:
            raise WorldError("empty TLE data")
        path.write_text(text)
        return got
    except WorldError:
        if path.exists():
            got = parse_tle(path.read_text())
            if got:
                return got
        raise


def find_tle(name: str) -> tuple[str, str, str]:
    q = (name or "ISS").strip().lower()
    q = ALIASES.get(q, q).lower()
    last: Exception | None = None
    for group in TLE_GROUPS:
        try:
            rows = load_group(group)
        except WorldError as exc:
            last = exc
            continue
        exact = [r for r in rows if r[0].lower() == q]
        part = exact or [r for r in rows if q in r[0].lower()]
        if part:
            return part[0]
    if last:
        raise last
    raise WorldError(f"I couldn't find a satellite called {name}.")


# ---------- astronomy ----------


def sun_vector_km(t) -> tuple[float, float, float]:
    """Low-precision geocentric sun position (km, equatorial frame); good to ~0.01 degrees."""
    n = t.tt - 2451545.0
    g = math.radians((357.528 + 0.9856003 * n) % 360)
    lam = math.radians((280.460 + 0.9856474 * n + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g)) % 360)
    eps = math.radians(23.439 - 0.0000004 * n)
    r = (1.00014 - 0.01671 * math.cos(g) - 0.00014 * math.cos(2 * g)) * 149597870.7
    return r * math.cos(lam), r * math.cos(eps) * math.sin(lam), r * math.sin(eps) * math.sin(lam)


def _unit(v) -> tuple[float, float, float]:
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return v[0] / n, v[1] / n, v[2] / n


def sun_altitude_deg(observer_km, sun_km) -> float:
    o, s = _unit(observer_km), _unit(sun_km)
    return math.degrees(math.asin(max(-1.0, min(1.0, sum(a * b for a, b in zip(o, s))))))


def sunlit(sat_km, sun_km) -> bool:
    """True if the satellite is outside Earth's (cylindrical) shadow."""
    s = _unit(sun_km)
    proj = sum(a * b for a, b in zip(sat_km, s))
    if proj > 0:
        return True
    perp = [a - proj * b for a, b in zip(sat_km, s)]
    return math.sqrt(sum(c * c for c in perp)) > EARTH_R_KM


def compute_passes(tle: tuple[str, str, str], lat: float, lon: float, start: datetime, days: float,
                   tz=None, min_el: float = MIN_ELEVATION) -> list[dict[str, Any]]:
    """Passes above min_el between start and start+days; `visible` = sunlit satellite + sun below -6 degrees."""
    from skyfield.api import EarthSatellite, load, wgs84

    ts = load.timescale()
    sat = EarthSatellite(tle[1], tle[2], tle[0], ts)
    obs = wgs84.latlon(lat, lon)
    start = start if start.tzinfo else start.astimezone()
    t0 = ts.from_datetime(start.astimezone(timezone.utc))
    t1 = ts.from_datetime((start + timedelta(days=days)).astimezone(timezone.utc))
    times, events = sat.find_events(obs, t0, t1, altitude_degrees=min_el)
    tz = tz or start.tzinfo
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    diff = sat - obs
    for t, ev in zip(times, events):
        dt = t.utc_datetime().astimezone(tz)
        if ev == 0:
            cur = {"rise": dt, "rise_dir": None}
            alt, az, _ = diff.at(t).altaz()
            cur["rise_dir"] = common.compass(az.degrees)
        elif ev == 1 and cur:
            alt, az, _ = diff.at(t).altaz()
            sun = sun_vector_km(t)
            sat_km = sat.at(t).position.km
            obs_km = obs.at(t).position.km
            sun_alt = sun_altitude_deg(obs_km, sun)
            cur.update(peak=dt, max_el=round(alt.degrees), peak_dir=common.compass(az.degrees),
                       sun_alt=round(sun_alt, 1), visible=bool(sun_alt < -6.0 and sunlit(sat_km, sun)))
        elif ev == 2 and cur and "peak" in cur:
            alt, az, _ = diff.at(t).altaz()
            cur.update({"set": dt, "set_dir": common.compass(az.degrees), "name": tle[0]})
            out.append(cur)
            cur = {}
        elif ev == 2:
            cur = {}
    return out


def pass_text(p: dict[str, Any], base: datetime | None = None) -> str:
    base = base or datetime.now(p["rise"].tzinfo)
    d = p["rise"].date()
    day = "Today" if d == base.date() else "Tomorrow" if d == (base + timedelta(days=1)).date() else p["rise"].strftime("%A")
    return (f"{day} at {common.hhmm(p['rise'])}: rises in the {p['rise_dir']}, peaks at {p['max_el']} degrees in the "
            f"{p['peak_dir']} at {common.hhmm(p['peak'])}, sets in the {p['set_dir']} at {common.hhmm(p['set'])}"
            f"{' - visible to the naked eye' if p['visible'] else ' - not visible (daylight or in Earth shadow)'}.")


def next_passes(name: str = "ISS", days: float = 3, visible_only: bool = True, now: datetime | None = None) -> dict[str, Any]:
    try:
        days = max(1.0, min(10.0, float(days)))
    except (TypeError, ValueError):
        days = 3.0
    lat, lon = common.location()
    tle = find_tle(name)
    now = now or datetime.now(common.local_tz())
    allp = compute_passes(tle, lat, lon, now, days, tz=common.local_tz())
    shown = [p for p in allp if p["visible"]] if visible_only else allp
    return {"status": "ok", "satellite": tle[0], "days": days, "visible_only": visible_only,
            "total_passes": len(allp), "passes": shown[:6], "attribution": ATTRIBUTION}


def passes_json(res: dict[str, Any]) -> dict[str, Any]:
    def one(p):
        return {**{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in p.items()}}
    return {**res, "passes": [one(p) for p in res["passes"]]}


def passes_spoken(res: dict[str, Any], label: str) -> str:
    if not res["passes"]:
        if res["visible_only"] and res["total_passes"]:
            return (f"No visible {label} passes in the next {res['days']:g} days "
                    f"({res['total_passes']} pass{'es' if res['total_passes'] != 1 else ''} happen in daylight). {ATTRIBUTION}.")
        return f"No {label} passes in the next {res['days']:g} days. {ATTRIBUTION}."
    head = f"{len(res['passes'])} {'visible ' if res['visible_only'] else ''}{label} pass{'es' if len(res['passes']) != 1 else ''}. "
    return head + " ".join(pass_text(p) for p in res["passes"]) + f" {ATTRIBUTION}."


# ---------- launches ----------


def parse_launches(raw: dict[str, Any], tz=None) -> list[dict[str, Any]]:
    out = []
    for r in (raw or {}).get("results") or []:
        try:
            net = datetime.fromisoformat(str(r["net"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        pad = r.get("pad") or {}
        loc = (pad.get("location") or {}).get("name")
        prov = r.get("launch_service_provider") or {}
        status = r.get("status") or {}
        out.append({
            "name": r.get("name") or "Unknown launch",
            "provider": prov.get("name") or None,
            "pad": ", ".join(x for x in (pad.get("name"), loc) if x) or None,
            "net": net.astimezone(tz).isoformat() if tz else net.isoformat(),
            "status": status.get("abbrev") or status.get("name") or None,
            "status_name": status.get("name") or None,
        })
    out.sort(key=lambda x: x["net"])
    return out


def upcoming_launches() -> list[dict[str, Any]]:
    global _last_launches
    tz = common.local_tz()
    last: Exception | None = None
    for url in LAUNCH_URLS:
        try:
            _last_launches = parse_launches(common.fetch("GET", url, ttl=LAUNCH_TTL), tz)
            return _last_launches
        except WorldError as exc:
            last = exc
    if _last_launches is not None:  # rate limited or offline: serve the last good list
        return _last_launches
    raise last or WorldError("Launch data isn't available.")


def launches_in_window(days: int = 1, now: datetime | None = None) -> dict[str, Any]:
    try:
        days = max(1, min(14, int(days)))
    except (TypeError, ValueError):
        days = 1
    tz = common.local_tz()
    now = now or datetime.now(tz)
    end = datetime.combine(now.date() + timedelta(days=days - 1), datetime.max.time(), tzinfo=tz)
    allp = upcoming_launches()
    within = [x for x in allp if now - timedelta(hours=2) <= datetime.fromisoformat(x["net"]) <= end]
    nxt = next((x for x in allp if datetime.fromisoformat(x["net"]) > end), None)
    return {"status": "ok", "days": days, "launches": within, "next": nxt, "attribution": LAUNCH_ATTRIBUTION}


def launches_spoken(res: dict[str, Any]) -> str:
    def line(x, with_day=False):
        t = datetime.fromisoformat(x["net"])
        day = f"{t.strftime('%A %d %B')} " if with_day or t.date() != datetime.now(t.tzinfo).date() else ""
        s = f"{x['name']}"
        if x["provider"]:
            s += f" by {x['provider']}"
        s += f", {day}{common.hhmm(t)} your time"
        if x["pad"]:
            s += f", from {x['pad']}"
        if x["status"]:
            s += f" ({x['status_name'] or x['status']})"
        return s + "."

    span = "today" if res["days"] == 1 else f"in the next {res['days']} days"
    if not res["launches"]:
        tail = f" The next one is {line(res['next'], True)}" if res.get("next") else ""
        return f"No launches scheduled {span}.{tail} {LAUNCH_ATTRIBUTION}."
    n = len(res["launches"])
    return f"{n} launch{'es' if n != 1 else ''} {span}. " + " ".join(line(x) for x in res["launches"]) + f" {LAUNCH_ATTRIBUTION}."


# ---------- ISS reminders (periodic job) ----------

REMINDER_LEAD = timedelta(minutes=10)


def reminder_text(p: dict[str, Any], name: str = "ISS") -> str:
    return (f"The {name} passes over in 10 minutes — look towards the {p['rise_dir']}, "
            f"it'll peak at {p['max_el']}°.")


def schedule_iss_reminders(now: datetime | None = None) -> int:
    """Add a reminder 10 min before each visible ISS pass in the next 48 h; returns how many were added."""
    from mcp_servers.scheduler import store

    now = now or datetime.now(common.local_tz())
    lat, lon = common.location()
    passes = compute_passes(find_tle("ISS"), lat, lon, now, 2, tz=common.local_tz())
    added = 0
    for p in passes:
        fires = p["rise"] - REMINDER_LEAD
        if not p["visible"] or fires <= now:
            continue
        rid = f"iss{int(p['rise'].timestamp())}"
        with store.LOCK:
            data = store.load()
            if any(r.get("id") == rid for r in data["reminders"]):
                continue  # dedupe by pass time
            data["reminders"].append({"id": rid, "text": reminder_text(p), "fires_at": fires.isoformat(timespec="seconds")})
            store.save(data)
        added += 1
    return added


async def iss_reminder_job() -> None:
    import asyncio

    w = common.world_settings()
    if not (common.feature_on("sky") and w.get("iss_reminders")):
        return
    try:
        n = await asyncio.to_thread(schedule_iss_reminders)
        if n:
            log.info("scheduled %d ISS pass reminders", n)
    except Exception:  # noqa: BLE001
        log.info("ISS reminder job failed", exc_info=True)
