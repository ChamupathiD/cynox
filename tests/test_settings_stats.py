import asyncio
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from core import persona, server, settings, today as today_mod
from core.stats import stats
from core.tools import SWITCHED_OFF, load_tools
from mcp_servers.dashboard import activity, cache, calendar, weather


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("FRIDAY_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    cache.clear()
    stats.reset()
    return tmp_path


NOW = datetime(2026, 11, 21, 9, 0).astimezone()


# ---- settings ----------------------------------------------------------
def test_settings_merge_missing_keys_keeps_values(data_dir):
    (data_dir / "settings.json").write_text(json.dumps({"name": "Ann", "tiles": {"mac": False}}))
    s = settings.load_settings()
    assert s["name"] == "Ann" and s["humour"] == "plenty"
    assert s["tiles"] == {"calendar": True, "reminders": True, "mac": False, "inbox": True, "weather": True}
    assert json.loads((data_dir / "settings.json").read_text())["theme"] == "night"  # written back


def test_save_settings_deep_merge_and_validation():
    s = settings.save_settings({"tools": {"apps": False}, "humour": "off", "idle_back_secs": 30})
    assert s["tools"]["apps"] is False and s["tools"]["volume"] is True
    assert settings.load_settings()["humour"] == "off"
    for bad in ({"call_me": "x"}, {"humour": "lots"}, {"reply_length": "x"}, {"theme": "red"},
                {"idle_back_secs": 4}, {"idle_back_secs": 301}, {"briefing_earliest": "6:30"},
                {"briefing_earliest": "25:00"}, {"nudges": "yes"}, {"tiles": {"mac": "no"}}):
        with pytest.raises(settings.SettingsError):
            settings.save_settings(bad)
    assert settings.load_settings()["humour"] == "off"  # unchanged by failures
    assert "bogus" not in settings.save_settings({"bogus": 1})


def test_settings_endpoints():
    c = TestClient(server.app)
    d = c.get("/api/settings").json()
    assert not {"latitude", "longitude", "last_briefing_date"} & set(d)
    assert d["tiles"]["mac"] is True
    r = c.put("/api/settings", json={"humour": "little", "latitude": 5})
    assert r.status_code == 200 and r.json()["humour"] == "little" and "latitude" not in r.json()
    assert settings.load_settings()["latitude"] is None
    assert c.put("/api/settings", json={"theme": "pink"}).status_code == 422


# ---- persona -----------------------------------------------------------
def prompt(**kw):
    return persona.system_prompt({**settings.DEFAULTS, **kw}, NOW)


def test_persona_variants():
    p = prompt()
    assert "Chamupathi" in p and "one or two short sentences" in p and "get_today_overview" in p
    assert "needs_confirmation" in p and "Never invent a tool result" in p
    assert 'as "boss"' in prompt(call_me="boss")
    assert '"Cham"' in prompt(call_me="nickname", nickname="Cham")
    assert "by their name" in prompt(call_me="nickname", nickname="")
    assert "Do not make jokes" in prompt(humour="off")
    assert "rare and light" in prompt(humour="little")
    assert "playful and quick" in prompt(humour="plenty")
    assert "nudge them kindly" in prompt(nudges=True)
    off = prompt(nudges=False)
    assert "nudge them kindly" not in off and "go easy on them" in off
    assert "up to four" in prompt(reply_length="normal")
    assert "fuller, more detailed" in prompt(reply_length="detailed")
    assert "The user's own instructions" not in p
    x = prompt(extra_instructions="  Call me Captain.  ")
    assert "The user's own instructions:\nCall me Captain." in x
    long = prompt(extra_instructions="a" * 5000)
    assert "a" * 2000 in long and "a" * 2001 not in long


# ---- tool groups -------------------------------------------------------
def test_tool_group_filtering_and_refusal(data_dir):
    reg = load_tools()
    names = lambda: {d.name for d in reg.declarations()}  # noqa: E731
    assert {"open_app", "quit_app", "set_volume", "create_note", "add_reminder", "get_reminders"} <= names()
    settings.save_settings({"tools": {"apps": False, "reminders": False}})
    n = names()
    assert not {"open_app", "quit_app", "add_reminder", "get_reminders"} & n
    assert {"set_volume", "get_datetime", "get_weather", "get_events", "get_today_overview", "confirm_action"} <= n
    ok, msg = asyncio.run(reg.dispatch_ex("open_app", {"name": "Spotify"}))
    assert (ok, msg) == (False, SWITCHED_OFF)
    assert "switched off in FRIDAY Control" in msg
    assert asyncio.run(reg.dispatch_ex("get_datetime", {}))[0]


def test_gemini_search_toggle():
    from voice.gemini_live import GeminiLiveProvider

    p = GeminiLiveProvider(api_key="k")
    assert any(t.google_search for t in p.build_config().tools)
    settings.save_settings({"tools": {"search": False}, "model": "my-model"})
    p2 = GeminiLiveProvider(api_key="k")
    assert not any(t.google_search for t in p2.build_config().tools) and p2.model == "my-model"


# ---- activity / stats --------------------------------------------------
def test_activity_labels_and_old_lines(data_dir):
    with (data_dir / "activity.jsonl").open("a") as f:
        f.write(json.dumps({"ts": "2026-01-01T10:00:00+00:00", "tool": "get_datetime", "ok": True}) + "\n")
    activity.log_call("open_app", True, {"name": "Spotify"})
    activity.log_call("set_volume", True, {"level": 30})
    activity.log_call("create_note", False, {"title": "SDGP standup", "body": "x"})
    rec = activity.recent_actions()
    assert [r["label"] for r in rec] == ['Note "SDGP standup"', "Set volume to 30%", "Opened Spotify", "Checked the time"]
    assert rec[0]["ok"] is False and set(rec[0]) == {"ts", "tool", "label", "ok"}


def test_stats_api_with_mock_turn(monkeypatch):
    monkeypatch.setenv("FRIDAY_MOCK_CHUNK_DELAY", "0")
    c = TestClient(server.app)
    s0 = c.get("/api/stats").json()
    assert s0["running"] is True and s0["provider"] == "mock" and s0["questions_today"] == 0
    assert s0["reply_delay_ms_avg"] is None and s0["last_user"] is None
    assert set(s0) == {"running", "pid", "uptime_s", "provider", "actions_today", "conversations_today",
                       "questions_today", "reply_delay_ms_avg", "last_user", "last_friday", "recent_actions"}
    with c.websocket_connect("/ws") as ws:
        ws.receive_json()
        for text in ("hello there", "and again"):
            ws.send_text(json.dumps({"type": "text", "text": text}))
            while True:
                msg = ws.receive()
                if msg.get("text") and json.loads(msg["text"]).get("state") == "idle":
                    break
    s1 = c.get("/api/stats").json()
    assert s1["questions_today"] == 2 and s1["conversations_today"] == 1
    assert s1["last_user"] == "and again" and "mock voice" in s1["last_friday"]
    assert isinstance(s1["reply_delay_ms_avg"], int) and s1["actions_today"] == 2
    assert s1["recent_actions"][0]["label"] == "Checked the time"
    stats.reset()  # simulated restart: counters persist, in-memory fields reset
    s2 = c.get("/api/stats").json()
    assert s2["questions_today"] == 2 and s2["last_user"] is None


# ---- briefing ----------------------------------------------------------
def test_briefing_should_play(monkeypatch):
    c = TestClient(server.app)
    at = lambda h, m: monkeypatch.setattr(server, "_now", lambda: datetime(2026, 11, 21, h, m).astimezone())  # noqa: E731
    at(6, 29)
    assert c.get("/api/briefing").json() == {"should_play": False}
    at(6, 30)
    assert c.get("/api/briefing").json() == {"should_play": True}
    assert c.post("/api/briefing/played").status_code == 200
    assert settings.load_settings()["last_briefing_date"] == "2026-11-21"
    assert c.get("/api/briefing").json() == {"should_play": False}
    at(7, 0)
    monkeypatch.setattr(server, "_now", lambda: datetime(2026, 11, 22, 7, 0).astimezone())
    assert c.get("/api/briefing").json() == {"should_play": True}
    settings.save_settings({"briefing_autoplay": False})
    assert c.get("/api/briefing").json() == {"should_play": False}


# ---- hidden tiles ------------------------------------------------------
def test_today_hidden_tiles(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("should not be fetched")

    monkeypatch.setattr(weather, "get_weather", boom)
    monkeypatch.setattr(calendar, "get_events", lambda offset=0: {"status": "ok", "items": []})
    monkeypatch.setattr(calendar, "get_reminders", lambda: {"status": "ok", "open": [], "done_today": []})
    monkeypatch.setattr(today_mod.mac, "get_mac", boom)
    settings.save_settings({"tiles": {"weather": False, "mac": False, "inbox": False}})
    d = TestClient(server.app).get("/api/today").json()
    for k in ("weather", "mac", "inbox"):
        assert d[k] == {"status": "hidden"}
    assert d["events"]["status"] == "ok" and d["reminders"]["status"] == "ok"
    overview = asyncio.run(load_tools().dispatch("get_today_overview", {}))
    assert "weather" not in overview.lower()
