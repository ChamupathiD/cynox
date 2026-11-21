import asyncio
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from core import server, settings, today as today_mod
from core.tools import load_tools
from mcp_servers.dashboard import activity, cache, calendar, weather


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("FRIDAY_DATA_DIR", str(tmp_path))
    cache.clear()
    return tmp_path


def test_wmo_mapping():
    assert weather.wmo(0) == ("Clear sky", "clear")
    assert weather.wmo(2) == ("Partly cloudy", "partly")
    assert weather.wmo(3)[1] == "cloud"
    assert weather.wmo(45)[1] == "fog"
    assert weather.wmo(53)[1] == "drizzle"
    assert weather.wmo(63)[1] == "rain"
    assert weather.wmo(95)[1] == "storm"
    assert weather.wmo(73)[1] == "snow"
    icons = {"clear", "partly", "cloud", "fog", "drizzle", "rain", "storm", "snow"}
    assert {v[1] for v in weather._CODES.values()} <= icons


def test_rain_note():
    probs = [0] * 24
    probs[15] = 60
    assert weather.rain_note(probs, 9) == "Rain likely after 3 pm"
    assert weather.rain_note(probs, 15) == "Rain likely now"
    assert weather.rain_note(probs, 16) is None
    probs[0] = 90
    assert weather.rain_note(probs, 9) == "Rain likely after 3 pm"  # past hours ignored
    p2 = [0] * 24
    p2[0] = 70
    assert weather.rain_note(p2, 0) == "Rain likely now"
    p2[0], p2[12] = 0, 50
    assert weather.rain_note(p2, 3) == "Rain likely after 12 pm"


def test_parse_weather():
    payload = {
        "current": {"time": "2026-11-21T10:00", "temperature_2m": 28.6, "apparent_temperature": 33.2, "weather_code": 2},
        "daily": {"temperature_2m_max": [31.4], "temperature_2m_min": [24.6]},
        "hourly": {"precipitation_probability": [0] * 14 + [80] + [0] * 9},
    }
    w = weather.parse(payload, "Colombo")
    assert w == {
        "status": "ok", "city": "Colombo", "temp": 29, "feels": 33, "summary": "Partly cloudy",
        "icon": "partly", "high": 31, "low": 25, "rain_note": "Rain likely after 2 pm",
    }


@pytest.mark.parametrize(
    "hour,expected",
    [(4, "Hey"), (5, "Good morning"), (11, "Good morning"), (12, "Good afternoon"),
     (16, "Good afternoon"), (17, "Good evening"), (21, "Good evening"), (22, "Hey"), (0, "Hey")],
)
def test_greeting(hour, expected):
    assert today_mod.greeting(hour, "Sam") == f"{expected}, Sam"


def test_settings_defaults_and_city_change(data_dir):
    s = settings.load()
    assert s == settings.DEFAULTS
    assert (data_dir / "settings.json").exists()
    s["latitude"], s["longitude"], s["timezone"] = 1.0, 2.0, "X/Y"
    settings.save(s)
    assert settings.update(name="Ann")["latitude"] == 1.0
    changed = settings.update(city="Kandy")
    assert changed["city"] == "Kandy" and changed["latitude"] is None and changed["name"] == "Ann"


def test_activity_logging_and_count(data_dir):
    assert activity.actions_today() == {"status": "ok", "actions_today": 0}
    activity.log_call("a", True)
    activity.log_call("b", False)
    old = {"ts": "2020-01-01T10:00:00+00:00", "tool": "c", "ok": True}
    with (data_dir / "activity.jsonl").open("a") as f:
        f.write(json.dumps(old) + "\nnot json\n")
    assert activity.actions_today()["actions_today"] == 1


def test_dispatch_logs_tool_calls(data_dir):
    reg = load_tools()
    ok, _ = asyncio.run(reg.dispatch_ex("get_datetime", {}))
    assert ok
    asyncio.run(reg.dispatch_ex("nope", {}))  # unknown tool: not logged
    lines = [json.loads(x) for x in (data_dir / "activity.jsonl").read_text().splitlines()]
    assert [(r["tool"], r["ok"]) for r in lines] == [("get_datetime", True)]
    assert all(r["tool"] != "confirm_action" for r in lines)
    for name in ("get_today_overview", "get_weather", "get_events", "get_reminders", "add_reminder"):
        assert reg.get(name)


class FakeStore:
    status = 0

    @classmethod
    def authorizationStatusForEntityType_(cls, t):
        return cls.status


class FakeEK:
    EKEntityTypeEvent = 0
    EKEntityTypeReminder = 1
    EKEventStore = FakeStore


@pytest.mark.parametrize("raw,expected", [(0, "needs_permission"), (1, "denied"), (2, "denied"),
                                          (3, "ok"), (4, "denied"), (9, "error")])
def test_calendar_status_mapping(monkeypatch, raw, expected):
    monkeypatch.setattr(calendar, "_ek", lambda: FakeEK)
    FakeStore.status = raw
    assert calendar.auth_status("events") == expected
    assert calendar.get_events(0)["status"] == expected or expected == "ok"


def test_events_not_ok_returns_empty(monkeypatch):
    monkeypatch.setattr(calendar, "_ek", lambda: FakeEK)
    FakeStore.status = 2
    assert calendar.get_events(0) == {"status": "denied", "items": []}
    assert calendar.get_reminders() == {"status": "denied", "open": [], "done_today": []}


def test_guarded_never_raises():
    def boom():
        raise RuntimeError("x")

    assert cache.guarded("k", 1, 1, boom, {"status": "error"}) == {"status": "error"}


def test_api_today_shape(monkeypatch):
    monkeypatch.setattr(weather, "get_weather", lambda: {
        "status": "ok", "city": "Colombo", "temp": 29, "feels": 33, "summary": "Partly cloudy",
        "icon": "partly", "high": 31, "low": 25, "rain_note": None})
    monkeypatch.setattr(calendar, "get_events", lambda offset=0: {"status": "needs_permission", "items": []})
    monkeypatch.setattr(calendar, "get_reminders",
                        lambda: {"status": "needs_permission", "open": [], "done_today": []})
    monkeypatch.setattr(today_mod.mac, "get_mac", lambda: {
        "status": "ok", "battery": None, "memory_percent": 61, "disk_free_gb": 112.3,
        "disk_percent_used": 55, "cpu_percent": 12})
    r = TestClient(server.app).get("/api/today")
    assert r.status_code == 200
    d = r.json()
    assert set(d) == {"now", "name", "greeting", "weather", "events", "reminders", "mac", "activity", "inbox"}
    datetime.fromisoformat(d["now"])
    assert d["name"] == "Chamupathi" and d["greeting"].endswith(", Chamupathi")
    assert set(d["weather"]) == {"status", "city", "temp", "feels", "summary", "icon", "high", "low", "rain_note"}
    assert set(d["events"]) == {"status", "items"}
    assert set(d["reminders"]) == {"status", "open", "done_today"}
    assert set(d["mac"]) == {"status", "battery", "memory_percent", "disk_free_gb", "disk_percent_used", "cpu_percent"}
    assert d["activity"]["status"] == "ok" and isinstance(d["activity"]["actions_today"], int)
    assert d["inbox"] == {"status": "not_connected"}


def test_permissions_and_settings_endpoints(monkeypatch):
    c = TestClient(server.app)
    monkeypatch.setattr(calendar, "request_access", lambda kind: "ok")
    assert c.post("/api/permissions/events").json() == {"status": "ok"}
    assert c.post("/api/permissions/bogus").status_code == 404
    assert c.get("/api/settings").json()["city"] == "Colombo"
    assert c.put("/api/settings", json={"name": "Z", "city": "Galle"}).json()["city"] == "Galle"
