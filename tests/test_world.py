"""World live-data features: all network access is mocked; skyfield runs on a fixed TLE and fixed time."""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from core import server, settings, today as today_mod
from core.hub import hub
from core.tools import WORLD_SWITCHED_OFF, load_tools
from mcp_servers.dashboard import activity, calendar, mac, weather
from mcp_servers.scheduler import engine, store
from mcp_servers.world import commute, common, planes, radar, safety, sky
from mcp_servers.world.common import WorldError

LAT, LON = 6.935, 79.849  # Colombo
ISS_TLE = (
    "ISS (ZARYA)",
    "1 25544U 98067A   26327.91294508  .00005691  00000+0  10921-3 0  9994",
    "2 25544  51.6322 229.6520 0007379  58.6021 301.5689 15.49568558596519",
)
TZ = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc).astimezone(TZ)


@pytest.fixture(autouse=True)
def world_env(monkeypatch):
    common.clear_cache()
    safety._last.update({"status": "pending", "events": [], "checked": None})
    sky._last_launches = None
    settings.save_settings({"latitude": LAT, "longitude": LON, "timezone": "Asia/Colombo"})

    def no_net(*a, **k):
        raise AssertionError("network used in a test without a mock")

    monkeypatch.setattr(common.httpx, "request", no_net)
    yield


def enable(**flags):
    settings.save_settings({"world": {"enabled": True, **flags}})


def mock_fetch(monkeypatch, routes):
    """routes: {url_substring: payload | Exception | callable(url, params, json_body)}; records calls."""
    calls = []

    def fake(method, url, *, params=None, json_body=None, ttl=0.0, timeout=8.0, as_text=False, empty_ok=False):
        calls.append((method, url, params, json_body))
        for sub, val in routes.items():
            if sub in url:
                if callable(val):
                    val = val(url, params, json_body)
                if isinstance(val, Exception):
                    raise val
                return val
        raise WorldError("unmocked " + url)

    monkeypatch.setattr(common, "fetch", fake)
    return calls


# ---------- settings ----------


def test_world_defaults_and_validation():
    w = settings.load_settings()["world"]
    assert w["enabled"] is False and w["alert_radius_km"] == 600 and w["commute_mode"] == "driving"
    assert w["planes"] and w["sky"] and w["safety"] and w["commute"] and w["radar"]
    assert not w["globe"] and not w["iss_reminders"] and w["home"] == "" and w["home_lat"] is None
    s = settings.save_settings({"world": {"enabled": True, "alert_radius_km": 1200, "commute_mode": "cycling"}})
    assert s["world"]["enabled"] and s["world"]["alert_radius_km"] == 1200 and s["world"]["planes"] is True
    for bad in ({"alert_radius_km": 10}, {"alert_radius_km": 3001}, {"alert_radius_km": "far"}, {"commute_mode": "teleport"},
                {"enabled": "yes"}, {"home_lat": 95}):
        with pytest.raises(settings.SettingsError):
            settings.save_settings({"world": bad})
    assert settings.load_settings()["world"]["alert_radius_km"] == 1200


def test_home_change_resets_geocode_and_public_hides_it():
    settings.save_settings({"world": {"home": "Dehiwala", "home_lat": 6.85, "home_lon": 79.86}})
    assert settings.load_settings()["world"]["home_lat"] == 6.85
    settings.save_settings({"world": {"home": "Dehiwala", "enabled": True}})
    assert settings.load_settings()["world"]["home_lat"] == 6.85  # unchanged home keeps its position
    settings.save_settings({"world": {"home": "Kandy"}})
    w = settings.load_settings()["world"]
    assert w["home_lat"] is None and w["home_lon"] is None
    pub = settings.public(settings.load_settings())["world"]
    assert "home_lat" not in pub and pub["home"] == "Kandy"
    c = TestClient(server.app)
    r = c.put("/api/settings", json={"world": {"home": "X", "home_lat": 1.0}})
    assert r.status_code == 200 and settings.load_settings()["world"]["home_lat"] is None  # not editable over HTTP


def test_corrupt_world_block_falls_back(data_dir=None):
    settings.save_settings({})
    p = settings._path()
    d = json.loads(p.read_text())
    d["world"] = {"enabled": True, "alert_radius_km": 5, "commute_mode": "x", "planes": "no"}
    p.write_text(json.dumps(d))
    w = settings.load_settings()["world"]
    assert w["enabled"] is True and w["alert_radius_km"] == 600 and w["commute_mode"] == "driving" and w["planes"] is True


# ---------- gating ----------


def test_disabled_features_excluded_and_refused():
    reg = load_tools()
    names = lambda: {d.name for d in reg.declarations()}  # noqa: E731
    world_tools = {"what_is_flying_over", "next_passes", "launches_today", "safety_check", "travel_time"}
    assert not world_tools & names()  # master switch off
    ok, msg = asyncio.run(reg.dispatch_ex("what_is_flying_over", {}))
    assert (ok, msg) == (False, WORLD_SWITCHED_OFF) and "CYNOX Control" in msg and "World" in msg
    enable(planes=False, sky=True, safety=False)
    n = names()
    assert {"next_passes", "launches_today", "travel_time"} <= n and not {"what_is_flying_over", "safety_check"} & n
    assert asyncio.run(reg.dispatch_ex("safety_check", {})) == (False, WORLD_SWITCHED_OFF)
    assert asyncio.run(reg.dispatch_ex("open_app", {"name": ""}))[1] != WORLD_SWITCHED_OFF


# ---------- planes ----------

AC = {"ac": [
    {"hex": "1", "flight": "UAL972  ", "r": "N14016", "t": "B78X", "alt_baro": 38000, "gs": 500.0, "track": 97.8, "lat": 7.2, "lon": 80.2},
    {"hex": "2", "flight": "SIA1", "alt_baro": "ground", "gs": 5, "lat": 6.94, "lon": 79.85},
    {"hex": "3", "flight": "ULD225", "t": "A333", "alt_baro": 11000, "gs": 300, "track": 180, "lat": 6.995, "lon": 79.849},
    {"hex": "4", "flight": "NOPOS"},
]}


def test_planes_parse_distance_bearing():
    got = planes.parse_aircraft(AC, LAT, LON)
    assert [p["callsign"] for p in got] == ["ULD225", "UAL972"]  # ground + no-position dropped, nearest first
    n = got[0]
    assert n["direction"] == "north" and 6.0 < n["distance_km"] < 7.5
    assert n["altitude_ft"] == 11000 and n["altitude_m"] == 3353 and n["speed_kmh"] == round(300 * 1.852)
    far = got[1]
    assert far["direction"] == "north-east" and far["registration"] == "N14016" and far["type"] == "B78X"
    assert common.compass(0) == "north" and common.compass(225) == "south-west" and common.compass(359) == "north"


def test_what_is_flying_over_tool(monkeypatch):
    enable()
    calls = mock_fetch(monkeypatch, {
        "/v2/point/": AC,
        "vrs-standing-data": lambda url, p, j: ({"callsign": "ULD225", "_airports": [{"location": "Colombo", "iata": "CMB"}, {"location": "Male", "iata": "MLE"}]}
                                                if "ULD225" in url else WorldError("404")),
    })
    out = asyncio.run(load_tools().dispatch("what_is_flying_over", {"radius_km": 500}))
    assert "ULD225" in out and "11,000 feet (3,353 metres)" in out and "Colombo to Male" in out
    assert "Aircraft data: adsb.lol (ODbL)" in out
    point = next(c for c in calls if "/v2/point/" in c[1])
    assert point[1].endswith("/50")  # radius capped at 50 nm
    assert planes.overhead(radius_km=1)["radius_km"] == 2


def test_planes_survive_route_and_source_failure(monkeypatch):
    enable()
    mock_fetch(monkeypatch, {"/v2/point/": AC, "vrs-standing-data": WorldError("x")})
    out = asyncio.run(load_tools().dispatch("what_is_flying_over", {}))
    assert "ULD225" in out and "Colombo to" not in out
    mock_fetch(monkeypatch, {"/v2/point/": WorldError("That data source isn't answering right now.")})
    assert "isn't answering" in asyncio.run(load_tools().dispatch("what_is_flying_over", {}))


# ---------- sky ----------


def test_sun_and_shadow_maths():
    sun = (149597870.7, 0.0, 0.0)
    assert sky.sun_altitude_deg((6371, 0, 0), sun) == pytest.approx(90)
    assert sky.sun_altitude_deg((-6371, 0, 0), sun) == pytest.approx(-90)
    assert sky.sunlit((7000, 0, 0), sun) is True            # sunward side
    assert sky.sunlit((-7000, 0, 0), sun) is False          # directly behind Earth
    assert sky.sunlit((-7000, 8000, 0), sun) is True        # behind but outside the shadow cylinder


def test_compute_passes_sane_and_visibility_consistent():
    ps = sky.compute_passes(ISS_TLE, LAT, LON, T0, 3, tz=TZ)
    assert len(ps) >= 5
    for p in ps:
        assert p["rise"] < p["peak"] < p["set"]
        assert 10 <= p["max_el"] <= 90 and (p["set"] - p["rise"]) < timedelta(minutes=15)
        if p["sun_alt"] >= -6.0:
            assert not p["visible"]
    # a daytime pass (sun high) can never be visible; a night pass in sunlight can
    assert any(p["sun_alt"] > 20 and not p["visible"] for p in ps)
    assert all(a["rise"] < b["rise"] for a, b in zip(ps, ps[1:]))


def test_visibility_requires_sunlit_satellite(monkeypatch):
    monkeypatch.setattr(sky, "sunlit", lambda *_: True)
    lit = sky.compute_passes(ISS_TLE, LAT, LON, T0, 3, tz=TZ)
    monkeypatch.setattr(sky, "sunlit", lambda *_: False)
    dark = sky.compute_passes(ISS_TLE, LAT, LON, T0, 3, tz=TZ)
    assert any(p["visible"] for p in lit) and not any(p["visible"] for p in dark)
    assert [p["visible"] for p in lit] == [p["sun_alt"] < -6.0 for p in lit]


def test_next_passes_tool_and_tle_disk_cache(monkeypatch):
    enable()
    text = "\n".join(ISS_TLE) + "\n"
    calls = mock_fetch(monkeypatch, {"celestrak": text})
    monkeypatch.setattr(sky, "compute_passes", lambda *a, **k: [dict(
        rise=T0, peak=T0 + timedelta(minutes=3), set=T0 + timedelta(minutes=6), rise_dir="north-west", peak_dir="south-west",
        set_dir="south-east", max_el=54, sun_alt=-20.0, visible=True, name="ISS (ZARYA)")])
    out = asyncio.run(load_tools().dispatch("next_passes", {}))
    assert "1 visible ISS pass" in out and "peaks at 54 degrees" in out and "north-west" in out
    assert (common.cache_dir() / "celestrak-stations.tle").exists()
    asyncio.run(load_tools().dispatch("next_passes", {"name": "ISS"}))
    assert sum("celestrak" in c[1] for c in calls) == 1  # second call served from the 12 h disk cache
    assert "couldn't find" in asyncio.run(load_tools().dispatch("next_passes", {"name": "Nonexistent-Sat"})).lower()


def test_unknown_satellite_and_stale_tle(monkeypatch):
    text = "\n".join(ISS_TLE) + "\n"
    mock_fetch(monkeypatch, {"celestrak": text})
    with pytest.raises(WorldError):
        sky.find_tle("zzz-nothing")
    p = common.cache_dir() / "celestrak-stations.tle"
    old = time.time() - 30 * 3600
    import os
    os.utime(p, (old, old))
    mock_fetch(monkeypatch, {"celestrak": WorldError("down")})
    assert sky.find_tle("iss")[0] == "ISS (ZARYA)"  # stale cache beats failing


LL = {"results": [
    {"name": "Falcon 9 | Starlink", "net": "2026-11-24T10:17:00Z", "status": {"name": "Go for Launch", "abbrev": "Go"},
     "launch_service_provider": {"name": "SpaceX"}, "pad": {"name": "SLC-40", "location": {"name": "Cape Canaveral, FL, USA"}}},
    {"name": "Later rocket", "net": "2026-11-27T01:00:00Z", "status": {"abbrev": "TBC", "name": "To Be Confirmed"},
     "launch_service_provider": {"name": "ISRO"}, "pad": {"name": "Pad 2"}},
    {"name": "Broken", "net": "garbage"},
]}


def test_launches_parse_window_and_fallback(monkeypatch):
    enable()
    calls = mock_fetch(monkeypatch, {"2.3.0": WorldError("404"), "2.2.0": LL})
    now = datetime(2026, 11, 24, 8, 0, tzinfo=TZ)
    res = sky.launches_in_window(1, now=now)
    assert [x["name"] for x in res["launches"]] == ["Falcon 9 | Starlink"] and res["next"]["name"] == "Later rocket"
    assert any("2.3.0" in c[1] for c in calls) and any("2.2.0" in c[1] for c in calls)
    first = res["launches"][0]
    assert first["provider"] == "SpaceX" and first["pad"] == "SLC-40, Cape Canaveral, FL, USA" and first["net"].startswith("2026-11-24T15:47")
    text = sky.launches_spoken(res)
    assert "Falcon 9 | Starlink by SpaceX, 3:47 pm your time" in text and "Go for Launch" in text
    mock_fetch(monkeypatch, {"launches": WorldError("429")})
    assert sky.upcoming_launches()  # last good list served when rate limited


def test_launches_none_today(monkeypatch):
    enable()
    mock_fetch(monkeypatch, {"2.3.0": {"results": []}})
    out = asyncio.run(load_tools().dispatch("launches_today", {}))
    assert out.startswith("No launches scheduled today.")


def test_iss_reminders_scheduled_once(monkeypatch):
    enable(iss_reminders=True)
    settings.save_settings({"world": {"iss_reminders": True}})
    monkeypatch.setattr(sky, "find_tle", lambda n: ISS_TLE)
    now = datetime.now(TZ)
    rise = now + timedelta(hours=5)
    fake = [
        dict(rise=rise, peak=rise + timedelta(minutes=3), set=rise + timedelta(minutes=6), rise_dir="north-west", peak_dir="east",
             set_dir="south", max_el=54, sun_alt=-20.0, visible=True),
        dict(rise=rise + timedelta(hours=2), peak=rise, set=rise, rise_dir="north", peak_dir="n", set_dir="n", max_el=30, sun_alt=40, visible=False),
        dict(rise=now + timedelta(minutes=5), peak=now, set=now, rise_dir="north", peak_dir="n", set_dir="n", max_el=30, sun_alt=-30, visible=True),
    ]
    monkeypatch.setattr(sky, "compute_passes", lambda *a, **k: fake)
    assert sky.schedule_iss_reminders(now) == 1  # invisible and too-soon passes skipped
    assert sky.schedule_iss_reminders(now) == 0  # dedupe by pass time
    r = store.load()["reminders"]
    assert len(r) == 1 and r[0]["text"] == "The ISS passes over in 10 minutes — look towards the north-west, it'll peak at 54°."
    assert datetime.fromisoformat(r[0]["fires_at"]) == (rise - timedelta(minutes=10)).replace(microsecond=0)
    settings.save_settings({"world": {"iss_reminders": False}})
    store.save({**store.load(), "reminders": []})
    asyncio.run(sky.iss_reminder_job())
    assert store.load()["reminders"] == []  # flag off -> job does nothing


# ---------- safety ----------

USGS = {"features": [
    {"id": "us1", "properties": {"mag": 5.1, "place": "120 km SE of Hambantota, Sri Lanka", "time": int((time.time() - 1800) * 1000), "url": "u"},
     "geometry": {"coordinates": [81.5, 5.8, 10]}},
    {"id": "us2", "properties": {"mag": 6.0, "place": "Panama", "time": int(time.time() * 1000)}, "geometry": {"coordinates": [-80.0, 7.5, 10]}},
]}


def gd(et, eid, level, lon, lat, bbox=None, name="X", todate=None, ago_h=5):
    now = datetime.now(timezone.utc)
    return {"bbox": bbox or [lon, lat, lon, lat], "geometry": {"coordinates": [lon, lat]}, "properties": {
        "eventtype": et, "eventid": eid, "alertlevel": level, "name": name, "country": "Sri Lanka", "iscurrent": "true",
        "fromdate": (now - timedelta(hours=ago_h)).strftime("%Y-%m-%dT%H:%M:%S"),
        "todate": todate or now.strftime("%Y-%m-%dT%H:%M:%S"),
        "severitydata": {"severitytext": "Max wind 120 km/h"}, "url": {"report": "r"}}}


GDACS = {"features": [
    gd("TC", 1001, "Orange", 90.0, 14.0, bbox=[84.0, 6.0, 95.0, 14.0], name="Tropical Cyclone ALPHA"),  # centre far, track box near
    gd("TC", 1002, "Orange", 140.0, 20.0, name="Tropical Cyclone FAR"),
    gd("FL", 1003, "Green", 79.9, 6.9, name="green flood"),
    gd("EQ", 1004, "Orange", 81.5, 5.8, name="dup of usgs quake", ago_h=0.5),
]}


def test_parse_quakes_radius():
    q = safety.parse_quakes(USGS, LAT, LON, 600)
    assert [e["id"] for e in q] == ["usgs:us1"] and 100 < q[0]["distance_km"] < 300 and q[0]["direction"] == "south-east"
    assert safety.parse_quakes(USGS, LAT, LON, 50) == []


def test_parse_gdacs_radius_levels_and_cyclone_track():
    ev = safety.parse_gdacs(GDACS, LAT, LON, 600)
    ids = {e["id"] for e in ev}
    assert "gdacs:TC1001" in ids          # centre ~1000 km away but the track box reaches ~ within 600 km
    assert "gdacs:TC1002" not in ids      # too far
    assert "gdacs:FL1003" not in ids      # Green alerts ignored
    assert safety.parse_gdacs(GDACS, LAT, LON, 100) == []
    tc = next(e for e in ev if e["id"] == "gdacs:TC1001")
    assert tc["kind"] == "tropical cyclone" and "Orange" in safety.describe(tc)


def test_safety_check_tool_and_duplicate_eq(monkeypatch):
    enable()
    mock_fetch(monkeypatch, {"usgs.gov": USGS, "gdacs.org": GDACS})
    out = asyncio.run(load_tools().dispatch("safety_check", {}))
    assert "magnitude 5.1" in out and "ALPHA" in out and "dup of usgs" not in out
    mock_fetch(monkeypatch, {"usgs.gov": {"features": []}, "gdacs.org": None})
    assert asyncio.run(load_tools().dispatch("safety_check", {})) == "All quiet near you."
    mock_fetch(monkeypatch, {"usgs.gov": WorldError("x"), "gdacs.org": WorldError("x")})
    assert "couldn't reach" in asyncio.run(load_tools().dispatch("safety_check", {}))


def test_watcher_alerts_once_and_dedupes(monkeypatch):
    enable()
    mock_fetch(monkeypatch, {"usgs.gov": USGS, "gdacs.org": GDACS})
    fire = AsyncMock()
    monkeypatch.setattr(engine.scheduler, "fire", fire)
    first = asyncio.run(safety.watch_once())
    assert {e["id"] for e in first} == {"usgs:us1", "gdacs:TC1001"}
    assert fire.await_count == 2 and fire.await_args_list[0].args[0] == "safety"
    item = fire.await_args_list[0].args[1]
    assert item["id"] and ("earthquake" in item["text"] or "GDACS" in item["text"])
    assert set(json.loads((settings.data_dir() / "world_seen.json").read_text())) == {"usgs:us1", "gdacs:TC1001"}
    assert asyncio.run(safety.watch_once()) == [] and fire.await_count == 2  # nothing new -> no repeat alert
    settings.save_settings({"world": {"safety": False}})
    (settings.data_dir() / "world_seen.json").unlink()
    assert asyncio.run(safety.watch_once()) == [] and fire.await_count == 2  # feature off -> silent


def test_safety_fire_broadcasts_alert_notifies_and_speaks(monkeypatch):
    ws, prov = MagicMock(), MagicMock()
    ws.send_text, prov.send_text = AsyncMock(), AsyncMock()
    hub.add(ws, prov)
    notes = []
    monkeypatch.setattr(engine, "notify", lambda t, x: notes.append((t, x)))
    try:
        asyncio.run(engine.Scheduler().fire("safety", {"id": "usgs:us1", "text": "A magnitude 5.1 earthquake struck."}))
    finally:
        hub.remove(ws)
    assert json.loads(ws.send_text.call_args[0][0]) == {"type": "alert", "kind": "safety", "id": "usgs:us1", "text": "A magnitude 5.1 earthquake struck."}
    assert notes == [("CYNOX", "A magnitude 5.1 earthquake struck.")]
    assert prov.send_text.await_args.args[0].startswith("[Safety alert near the user]")


def test_periodic_jobs_register_and_run_without_overlap():
    async def go():
        sched = engine.Scheduler()
        ran = []
        gate = asyncio.Event()

        async def job():
            ran.append(1)
            await gate.wait()

        sched.register_periodic("j", 10, job, first_delay=0)
        assert sched.tick_periodic(now=time.monotonic() + 1) == ["j"]
        await asyncio.sleep(0)
        assert sched.tick_periodic(now=time.monotonic() + 100) == []  # still running: never overlaps
        gate.set()
        await asyncio.sleep(0.01)
        assert sched.tick_periodic(now=time.monotonic() + 100) == ["j"] and len(ran) == 1
        await sched.stop()

    asyncio.run(go())
    assert {"world.safety", "world.iss"} <= set(engine.scheduler._periodic)  # registered by core.server


# ---------- commute ----------

PHOTON = {"features": [{"geometry": {"coordinates": [79.9, 6.8]}, "properties": {"name": "SDGP Lab", "city": "Colombo"}}]}
OSRM = {"routes": [{"duration": 2090.0, "distance": 18437.8}]}


def test_travel_time_parse_and_wording(monkeypatch):
    enable()
    calls = mock_fetch(monkeypatch, {"photon": PHOTON, "routed-car": OSRM})
    monkeypatch.setattr(common, "throttle", lambda *a, **k: None)
    out = asyncio.run(load_tools().dispatch("travel_time", {"destination": "SDGP Lab"}))
    assert out.startswith("About 35 minutes by car to SDGP Lab, 18.4 km from here.") and "OSRM / © OpenStreetMap contributors" in out
    osrm = next(c for c in calls if "routed-car" in c[1])
    assert "/route/v1/driving/79.84900,6.93500;79.90000,6.80000" in osrm[1] and osrm[2] == {"overview": "false"}
    photon = next(c for c in calls if "photon" in c[1])
    assert photon[2]["lat"] == pytest.approx(6.935) and photon[2]["q"] == "SDGP Lab"
    mock_fetch(monkeypatch, {"photon": PHOTON, "routed-foot": OSRM})
    assert " on foot " in asyncio.run(load_tools().dispatch("travel_time", {"destination": "SDGP Lab", "mode": "walk"}))


def test_geocode_falls_back_to_nominatim_and_errors(monkeypatch):
    monkeypatch.setattr(common, "throttle", lambda *a, **k: None)
    mock_fetch(monkeypatch, {"photon": {"features": []}, "nominatim": [{"lat": "6.9", "lon": "79.9", "display_name": "Fort, Colombo, Sri Lanka"}]})
    assert commute.geocode("Fort")[:2] == (6.9, 79.9)
    mock_fetch(monkeypatch, {"photon": {"features": []}, "nominatim": []})
    with pytest.raises(WorldError):
        commute.geocode("nowhere-at-all")
    enable()
    assert "couldn't find a place" in asyncio.run(load_tools().dispatch("travel_time", {"destination": "nowhere-at-all"}))


def test_home_geocoded_once_and_used_as_origin(monkeypatch):
    enable()
    settings.save_settings({"world": {"home": "Dehiwala", "commute_mode": "walking"}})
    monkeypatch.setattr(common, "throttle", lambda *a, **k: None)
    calls = mock_fetch(monkeypatch, {"photon": PHOTON, "routed-foot": OSRM})
    t = commute.travel("Fort")
    assert t["from"] == "home" and t["mode"] == "walking"
    w = settings.load_settings()["world"]
    assert (w["home_lat"], w["home_lon"]) == (6.8, 79.9)  # saved after the first lookup
    n = len([c for c in calls if "photon" in c[1]])
    commute.travel("Fort")
    assert len([c for c in calls if "photon" in c[1]]) == n  # home not geocoded again (destination cached)


def test_round_minutes_and_leave_by_math():
    assert [commute.round_minutes(s) for s in (30, 200, 2090, 3300, 5400)] == [1, 3, 35, 55, 90]
    assert commute.duration_text(90) == "1 hour 30 minutes" and commute.duration_text(60) == "1 hour"
    start = datetime(2026, 11, 24, 10, 0, tzinfo=TZ)
    assert commute.leave_by_for(start, 35) == datetime(2026, 11, 24, 9, 15, tzinfo=TZ)


def test_annotate_events_only_next_located_event(monkeypatch):
    enable()
    monkeypatch.setattr(common, "throttle", lambda *a, **k: None)
    calls = mock_fetch(monkeypatch, {"photon": PHOTON, "routed-car": OSRM})
    now = datetime(2026, 11, 24, 8, 0, tzinfo=TZ)
    ev = {"status": "ok", "items": [
        {"title": "Past", "start": "2026-11-24T07:00:00+05:30", "all_day": False, "location": "Old place"},
        {"title": "All day", "start": "2026-11-24T00:00:00+05:30", "all_day": True, "location": "Somewhere"},
        {"title": "No place", "start": "2026-11-24T08:30:00+05:30", "all_day": False, "location": None},
        {"title": "SDGP standup", "start": "2026-11-24T10:00:00+05:30", "all_day": False, "location": "SDGP Lab"},
        {"title": "Dinner", "start": "2026-11-24T19:00:00+05:30", "all_day": False, "location": "Fort"},
    ]}
    commute.annotate_events(ev, now)
    std = ev["items"][3]
    assert std["travel_min"] == 35 and datetime.fromisoformat(std["leave_by"]) == datetime(2026, 11, 24, 9, 15, tzinfo=TZ)
    assert all("leave_by" not in i for i in ev["items"] if i is not std)
    n = len(calls)
    commute.annotate_events(ev, now)
    assert len(calls) == n  # cached for 15 min
    assert commute.leave_by_line(ev) == "Leave by 9:15 am for SDGP standup — about 35 minutes by car."


def test_annotate_never_raises_and_negative_caches(monkeypatch):
    enable()
    calls = mock_fetch(monkeypatch, {"photon": WorldError("down"), "nominatim": WorldError("down")})
    monkeypatch.setattr(common, "throttle", lambda *a, **k: None)
    ev = {"status": "ok", "items": [{"title": "T", "start": "2026-11-24T10:00:00+05:30", "all_day": False, "location": "Fort"}]}
    now = datetime(2026, 11, 24, 8, 0, tzinfo=TZ)
    assert "leave_by" not in commute.annotate_events(ev, now)["items"][0]
    n = len(calls)
    commute.annotate_events(ev, now)
    assert len(calls) == n
    settings.save_settings({"world": {"commute": False}})
    assert commute.annotate_events({"status": "ok", "items": []}) == {"status": "ok", "items": []}


def _stub_today(monkeypatch, events):
    monkeypatch.setattr(weather, "get_weather", lambda: {"status": "hidden"})
    monkeypatch.setattr(calendar, "get_events", lambda offset=0: events)
    monkeypatch.setattr(calendar, "get_reminders", lambda: {"status": "ok", "open": [], "done_today": []})
    monkeypatch.setattr(today_mod.mac, "get_mac", lambda: {"status": "hidden"})


def test_today_adds_leave_by_and_overview_lines_only_when_relevant(monkeypatch):
    start = (datetime.now().astimezone() + timedelta(hours=3)).replace(second=0, microsecond=0)
    events = {"status": "ok", "items": [{"title": "SDGP standup", "start": start.isoformat(), "end": start.isoformat(),
                                         "all_day": False, "location": "SDGP Lab", "calendar": "x"}]}
    _stub_today(monkeypatch, events)
    monkeypatch.setattr(common, "throttle", lambda *a, **k: None)
    mock_fetch(monkeypatch, {"photon": PHOTON, "routed-car": OSRM, "usgs.gov": {"features": []}, "gdacs.org": None})
    overview = asyncio.run(load_tools().dispatch("get_today_overview", {}))
    assert "Leave by" not in overview and "Heads up" not in overview  # world off: nothing added
    d = TestClient(server.app).get("/api/today").json()
    assert "leave_by" not in d["events"]["items"][0]

    enable()
    events["items"][0].pop("leave_by", None)
    d = TestClient(server.app).get("/api/today").json()
    item = d["events"]["items"][0]
    assert item["travel_min"] == 35 and datetime.fromisoformat(item["leave_by"]) == start - timedelta(minutes=45)
    overview = asyncio.run(load_tools().dispatch("get_today_overview", {}))
    assert "for SDGP standup — about 35 minutes by car." in overview and "Heads up" not in overview  # quiet -> no safety line
    mock_fetch(monkeypatch, {"photon": PHOTON, "routed-car": OSRM, "usgs.gov": USGS, "gdacs.org": None})
    common.clear_cache()
    assert "Heads up: A magnitude 5.1 earthquake" in asyncio.run(load_tools().dispatch("get_today_overview", {}))


# ---------- radar + HTTP ----------

RAIN = {"version": "2.0", "host": "https://tilecache.rainviewer.com", "radar": {"past": [
    {"time": 1000 + i * 600, "path": f"/v2/radar/p{i}"} for i in range(9)], "nowcast": []}}


def test_radar_payload_and_hidden(monkeypatch):
    assert radar.get_radar() == {"status": "hidden"}
    enable(radar=False)
    assert radar.get_radar() == {"status": "hidden"}
    enable(radar=True)
    mock_fetch(monkeypatch, {"rainviewer": RAIN})
    r = radar.get_radar()
    assert r["status"] == "ok" and r["host"] == "https://tilecache.rainviewer.com" and r["zoom"] == 7
    assert len(r["frames"]) == 6 and r["frames"][-1]["path"] == "/v2/radar/p8" and r["frames"][0]["path"] == "/v2/radar/p3"
    assert r["frames"][0]["tile"] == "https://tilecache.rainviewer.com/v2/radar/p3/256/{z}/{x}/{y}/2/1_1.png"
    assert r["tile_template"].endswith("{path}/256/{z}/{x}/{y}/2/1_1.png")
    assert (r["lat"], r["lon"]) == (LAT, LON) and r["attribution"] == "Radar: RainViewer"
    mock_fetch(monkeypatch, {"rainviewer": WorldError("x")})
    common.clear_cache()
    assert radar.get_radar() == {"status": "error"}


def test_http_endpoints(monkeypatch):
    c = TestClient(server.app)
    w = c.get("/api/world").json()
    assert w["enabled"] is False and w["attributions"] == [] and w["features"]["planes"] is False
    for path in ("/api/world/overhead", "/api/world/passes", "/api/world/safety", "/api/radar"):
        assert c.get(path).json() == {"status": "hidden"}
    enable()
    mock_fetch(monkeypatch, {"/v2/point/": AC, "usgs.gov": USGS, "gdacs.org": GDACS, "celestrak": "\n".join(ISS_TLE) + "\n", "rainviewer": RAIN})
    w = c.get("/api/world").json()
    assert w["enabled"] and w["features"]["planes"] and "Aircraft data: adsb.lol (ODbL)" in w["attributions"]
    assert "Radar: RainViewer" in w["attributions"] and "Routes: OSRM / © OpenStreetMap contributors" in w["attributions"]
    o = c.get("/api/world/overhead").json()
    assert o["status"] == "ok" and o["aircraft"][0]["callsign"] == "ULD225"
    p = c.get("/api/world/passes").json()
    assert p["status"] == "ok" and all(isinstance(x["rise"], str) for x in p["passes"])
    s = c.get("/api/world/safety").json()
    assert s["status"] == "ok" and {e["id"] for e in s["events"]} == {"usgs:us1", "gdacs:TC1001"}
    assert c.get("/api/radar").json()["status"] == "ok"
    mock_fetch(monkeypatch, {"/v2/point/": WorldError("That data source isn't answering right now.")})
    common.clear_cache()
    assert c.get("/api/world/overhead").json()["status"] == "error"


def test_activity_labels():
    for tool, args, label in [
        ("what_is_flying_over", {}, "Checked planes overhead"), ("next_passes", {"name": "ISS"}, "ISS passes"),
        ("next_passes", {}, "ISS passes"), ("launches_today", {}, "Launches today"), ("safety_check", {}, "Safety check"),
        ("travel_time", {"destination": "SDGP Lab"}, "Travel time to SDGP Lab"), ("travel_time", {}, "Travel time"),
    ]:
        assert activity.label_for(tool, args) == label
