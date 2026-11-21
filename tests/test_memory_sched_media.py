import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import persona
from core.hub import hub
from mcp_servers.media import tools as media
from mcp_servers.memory import store as mem
from mcp_servers.memory import tools as memtools
from mcp_servers.memory.api import router as memory_router
from mcp_servers.scheduler import api as sched_api
from mcp_servers.scheduler import engine, store
from mcp_servers.scheduler import tools as sched_tools

TZ = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 11, 21, 14, 0, tzinfo=TZ)  # a Saturday


# ---------- memory ----------


def test_memory_dedupe_search_crud():
    a = mem.add("My favourite colour is green")
    b = mem.add("  my FAVOURITE colour  is green ")
    assert b["id"] == a["id"] and b["duplicate"] and len(mem.list_facts()) == 1
    c = mem.add("my favourite colour is green indeed")  # 6/6 overlap on the longer side? no: 5 vs 6 tokens
    assert len(mem.list_facts()) == 2 and not c["duplicate"]
    mem.add("I live in Colombo")
    assert [f["text"] for f in mem.search("colombo")] == ["I live in Colombo"]
    assert mem.search("zzz") == []
    mem.update(a["id"], "My favourite colour is blue")
    assert mem.search("blue")[0]["id"] == a["id"] and mem.search("green")[0]["id"] != a["id"]
    assert mem.delete(a["id"]) and not mem.delete(a["id"])


def test_top_for_prompt_pinned_first_and_trimmed():
    assert mem.top_for_prompt() == ""
    old = mem.add("old fact")
    mem.add("newer fact")
    mem.pin(old["id"], True)
    lines = mem.top_for_prompt().splitlines()
    assert lines[0] == "- old fact" and lines[1] == "- newer fact"
    for i in range(50):
        mem.add(f"filler fact number {i} " + "x" * 40)
    assert len(mem.top_for_prompt(max_chars=200)) <= 200


def test_remember_recall_forget_tools():
    assert memtools.remember("I have a dog named Rex") == "Got it, I'll remember that."
    mem.add("I have a cat named Tom")
    assert "Rex" in memtools.recall("dog")
    ask = memtools.forget("named")
    assert "Which one" in ask and len(mem.list_facts()) == 2
    assert memtools.forget("dog").startswith("Forgot")
    assert len(mem.list_facts()) == 1
    assert "couldn't find" in memtools.forget("unicorn")


def test_persona_includes_memory():
    s = {"humour": "off"}
    assert "What you know about the user" not in persona.system_prompt(s)
    mem.add("I like jasmine tea")
    p = persona.system_prompt(s)
    assert "What you know about the user" in p and "jasmine tea" in p and "never store passwords" in p.lower()


def test_memory_http_api():
    app = FastAPI()
    app.include_router(memory_router)
    c = TestClient(app)
    r = c.post("/api/memory", json={"text": "I run on Fridays"}).json()
    fid = r["id"]
    assert c.get("/api/memory").json()["items"][0]["text"] == "I run on Fridays"
    assert c.get("/api/memory", params={"q": "fridays"}).json()["items"][0]["id"] == fid
    assert c.put(f"/api/memory/{fid}", json={"pinned": True}).json()["pinned"] is True
    assert c.put(f"/api/memory/{fid}", json={"text": "I run on Sundays"}).json()["text"] == "I run on Sundays"
    assert c.post("/api/memory", json={"text": " "}).status_code == 422
    assert c.delete(f"/api/memory/{fid}").json() == {"ok": True}
    assert c.delete(f"/api/memory/{fid}").status_code == 404


# ---------- time parsing ----------


@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("in 20 minutes", NOW + timedelta(minutes=20)),
        ("at 5pm", NOW.replace(hour=17, minute=0)),
        ("at 9am", NOW.replace(hour=9, minute=0) + timedelta(days=1)),  # already past today
        ("tomorrow at 9", NOW.replace(hour=9, minute=0) + timedelta(days=1)),
        ("tonight at 8", NOW.replace(hour=20, minute=0)),
        ("2026-12-01T08:30:00+05:30", datetime(2026, 12, 1, 8, 30, tzinfo=TZ)),
    ],
)
def test_parse_when(phrase, expected):
    got = store.parse_when(phrase, NOW)
    assert got is not None and got.replace(second=0, microsecond=0) == expected.replace(second=0, microsecond=0)
    assert got.utcoffset() == TZ.utcoffset(None)


def test_parse_when_garbage():
    assert store.parse_when("blorp zonk", NOW) is None
    assert store.parse_when("", NOW) is None


# ---------- scheduler ----------


@pytest.fixture
def fired(monkeypatch):
    calls = {"notify": [], "open": []}
    monkeypatch.setattr(engine, "notify", lambda t, x: calls["notify"].append((t, x)))
    monkeypatch.setattr(engine, "open_url", lambda u: calls["open"].append(u))
    return calls


@pytest.fixture
def client_session():
    ws, prov = MagicMock(), MagicMock()
    ws.send_text = AsyncMock()
    prov.send_text = AsyncMock()
    hub.add(ws, prov)
    yield ws, prov
    hub.remove(ws)


def _sched(now):
    return engine.Scheduler(clock=lambda: now)


def test_reminder_fires_alert_notification_and_voice(fired, client_session):
    ws, prov = client_session
    with store.LOCK:
        d = store.load()
        d["reminders"].append({"id": "r1", "text": "call mum", "fires_at": (NOW - timedelta(seconds=1)).isoformat()})
        d["reminders"].append({"id": "r2", "text": "later", "fires_at": (NOW + timedelta(hours=1)).isoformat()})
        store.save(d)
    out = asyncio.run(_sched(NOW).tick())
    assert [(k, i["id"]) for k, i in out] == [("reminder", "r1")]
    assert fired["notify"] == [("FRIDAY", "call mum")]
    assert json.loads(ws.send_text.call_args[0][0]) == {"type": "alert", "kind": "reminder", "id": "r1", "text": "call mum"}
    prov.send_text.assert_awaited_once_with("[Reminder due] call mum. Tell the user briefly.")
    assert [r["id"] for r in store.load()["reminders"]] == ["r2"]
    assert asyncio.run(_sched(NOW).tick()) == []  # fires once


def test_timer_after_sleep_fires_once(fired, client_session):
    with store.LOCK:
        d = store.load()
        d["timers"].append({"id": "t1", "label": "pasta", "fires_at": (NOW - timedelta(hours=3)).isoformat()})
        store.save(d)
    out = asyncio.run(_sched(NOW).tick())
    assert len(out) == 1 and fired["notify"] == [("FRIDAY", "Your pasta timer is up.")]
    assert store.load()["timers"] == []


def _routine(**kw):
    r = {"id": "rt1", "name": "Stretch", "prompt": "Remind me to stretch.", "time": "13:50", "days": ["sat"], "enabled": True, "last_run": None}
    r.update(kw)
    with store.LOCK:
        d = store.load()
        d["routines"].append(r)
        store.save(d)


def test_routine_fires_with_client_injects_prompt(fired, client_session):
    ws, prov = client_session
    _routine()  # due 13:50, now 14:00: 10 min late, still fires
    asyncio.run(_sched(NOW).tick())
    ev = json.loads(ws.send_text.call_args[0][0])
    assert ev == {"type": "alert", "kind": "routine", "id": "rt1", "text": "Stretch", "prompt": "Remind me to stretch."}
    prov.send_text.assert_awaited_once_with("Remind me to stretch.")
    assert fired["open"] == []
    assert asyncio.run(_sched(NOW + timedelta(seconds=5)).tick()) == []  # not twice


def test_routine_no_client_opens_window(fired):
    _routine()
    asyncio.run(_sched(NOW).tick())
    assert fired["open"] == ["http://127.0.0.1:8765/?routine=rt1"]
    assert fired["notify"]


def test_routine_day_disabled_and_early(fired):
    _routine(id="a", days=["mon"])
    _routine(id="b", enabled=False)
    _routine(id="c", time="15:00")
    assert asyncio.run(_sched(NOW).tick()) == []


def test_routine_missed_on_wake_is_skipped(fired):
    _routine(time="09:00")  # woke at 14:00, 5 hours late
    assert asyncio.run(_sched(NOW).tick()) == []
    r = [x for x in store.load()["routines"] if x["id"] == "rt1"][0]
    assert r["last_status"] == "skipped" and fired["notify"] == []
    assert asyncio.run(_sched(NOW + timedelta(seconds=1)).tick()) == []


def test_default_routine_seeded_once():
    rs = store.load()["routines"]
    assert len(rs) == 1 and rs[0]["name"] == "Morning briefing" and rs[0]["enabled"] is False
    assert rs[0]["days"] == ["mon", "tue", "wed", "thu", "fri"]
    sched_api.delete_routine(rs[0]["id"])
    assert store.load()["routines"] == []


def test_scheduler_tools(monkeypatch):
    monkeypatch.setattr(store, "now", lambda: NOW)
    assert "Timer set for 5 minutes" in sched_tools.set_timer(5, "tea")
    assert "remind you" in sched_tools.remind_me("water plants", "tomorrow at 9")
    assert "couldn't understand" in sched_tools.remind_me("x", "blorp zonk")
    out = sched_tools.list_schedule()
    assert "tea" in out and "water plants" in out
    assert "more than one" in sched_tools.cancel("t")  # tea, water plants both contain t? 'tea','water plants'
    assert sched_tools.cancel("tea").startswith("Cancelled")
    assert sched_tools.cancel("nothing") .startswith("I couldn't")
    assert "created" in sched_tools.create_routine("Walk", "Time to walk", "07:30", ["mon", "wed"])
    assert "Time must be" in sched_tools.create_routine("Bad", "p", "7pm", ["mon"])
    assert "Walk" in sched_tools.list_routines()
    assert sched_tools.delete_routine("walk").startswith("Deleted")


def test_schedule_http_api():
    app = FastAPI()
    app.include_router(sched_api.router)
    c = TestClient(app)
    r = c.post("/api/routines", json={"name": "Gym", "prompt": "Go to the gym", "time": "06:00", "days": ["tue"]}).json()
    rid = r["id"]
    assert c.put(f"/api/routines/{rid}", json={"enabled": False}).json()["enabled"] is False
    assert c.post("/api/routines", json={"name": "x"}).status_code == 422
    run = c.get(f"/api/routines/{rid}/run").json()
    assert run["prompt"] == "Go to the gym"
    assert [x for x in c.get("/api/routines").json()["routines"] if x["id"] == rid][0]["last_run"]
    assert c.delete(f"/api/routines/{rid}").json() == {"ok": True}
    assert c.get("/api/routines/nope/run").status_code == 404
    sched_tools.set_timer(10)
    tid = c.get("/api/schedule").json()["timers"][0]["id"]
    assert c.delete(f"/api/schedule/{tid}").json() == {"ok": True}
    assert c.delete(f"/api/schedule/{tid}").status_code == 404


def test_control_api_methods():
    from control.app import Api

    api = Api()
    assert api.memory_add("I like tea")["item"]["text"] == "I like tea"
    items = api.memory()["items"]
    assert len(items) == 1
    assert api.memory_update(items[0]["id"], {"pinned": True})["item"]["pinned"] is True
    assert api.memory_delete(items[0]["id"]) == {"ok": True}
    assert api.save_routine({"name": "A", "prompt": "p", "time": "08:00"})["routine"]["days"] == store.DAYS
    assert api.save_routine({"name": "A"})["ok"] is False
    assert len(api.routines()["routines"]) == 2
    assert api.schedule() == {"timers": [], "reminders": []}


# ---------- media ----------


def test_media_keys(monkeypatch):
    sent = []
    monkeypatch.setattr(media, "_post_media_key", sent.append)
    assert media.media_control("next") == "Skipped to the next track."
    media.media_control("previous")
    media.media_control("pause")
    assert sent == [17, 18, 16]
    assert "can play" in media.media_control("explode")
    assert media.media_key_data1(16, True) == (16 << 16) | 0xA00
    assert media.media_key_data1(16, False) == (16 << 16) | 0xB00

    def boom(k):
        raise RuntimeError("no display")

    monkeypatch.setattr(media, "_post_media_key", boom)
    assert "Couldn't" in media.media_control("play")


def test_now_playing(monkeypatch):
    monkeypatch.setattr(media, "_osa", lambda s: (True, "Spotify|playing|Song|The Band"))
    assert media.now_playing() == "Song by The Band on Spotify (playing)."
    monkeypatch.setattr(media, "_osa", lambda s: (True, ""))
    assert "browser" in media.now_playing()


def test_play_youtube_and_music(monkeypatch):
    opened = []
    monkeypatch.setattr(media, "_search_youtube", lambda q: ("abc123", "Great Song"))
    monkeypatch.setattr(media, "_open_url", lambda u: (opened.append(u) or (True, "")))
    assert media.play_youtube("great song") == "Playing Great Song."
    assert opened == ["https://www.youtube.com/watch?v=abc123"]
    assert "YouTube Music" in media.play_music("great song", "youtube_music")
    assert opened[-1] == "https://music.youtube.com/watch?v=abc123"
    monkeypatch.setattr(media, "_search_youtube", lambda q: None)
    assert "couldn't find" in media.play_youtube("zzz").lower()


def test_search_youtube_handles_extractor(monkeypatch):
    import yt_dlp

    class Fake:
        def __init__(self, opts):
            assert opts["extract_flat"]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, q, download):
            assert q == "ytsearch1:hello" and download is False
            return {"entries": [None, {"id": "vid1", "title": "Hello"}]}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    assert media._search_youtube("hello") == ("vid1", "Hello")
    Fake.extract_info = lambda self, q, download: {"entries": []}
    assert media._search_youtube("hello") is None
    Fake.extract_info = lambda self, q, download: (_ for _ in ()).throw(RuntimeError("net"))
    assert media._search_youtube("hello") is None


def test_spotify_apple_and_auto(monkeypatch):
    osa, run = [], []
    monkeypatch.setattr(media, "_osa", lambda s: (osa.append(s) or (True, "true")))
    monkeypatch.setattr(media, "_run", lambda c: (run.append(c) or (True, "")))
    monkeypatch.setattr(media, "_open_url", lambda u: (run.append(u) or (True, "")))
    assert media._spotify_uri("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC?si=x") == "spotify:track:4uLU6hMCjMI75M1A2tKUQC"
    assert media._spotify_uri("some song") is None
    media.play_music("https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC", "spotify")
    assert 'play track "spotify:track:4uLU6hMCjMI75M1A2tKUQC"' in osa[-1]
    assert "press play" in media.play_music("some song", "spotify")
    assert run[-1] == ["open", "spotify:search:some%20song"]
    # auto with Spotify running -> spotify path
    assert "Spotify" in media.play_music("some song")
    # apple music hit
    monkeypatch.setattr(media, "_is_running", lambda a: False)
    monkeypatch.setattr(media, "_osa", lambda s: (True, "Track by Artist"))
    assert media.play_music("track").startswith("Playing Track by Artist")
    # apple miss -> youtube music
    monkeypatch.setattr(media, "_osa", lambda s: (True, ""))
    monkeypatch.setattr(media, "_search_youtube", lambda q: ("v9", "Found"))
    assert "YouTube Music" in media.play_music("track")
    assert "Apple Music search" in media.play_music("track", "apple_music")


def test_radio(monkeypatch):
    stations = [
        {"name": "Dead", "url_resolved": "http://d", "lastcheckok": 0, "votes": 999},
        {"name": "Low", "url_resolved": "http://l", "lastcheckok": 1, "votes": 5},
        {"name": "Top FM", "url_resolved": "http://t/stream", "lastcheckok": 1, "votes": 50},
        {"name": "NoUrl", "url_resolved": "", "lastcheckok": 1, "votes": 100},
    ]
    assert media.pick_station(stations)["name"] == "Top FM"
    assert media.pick_station([]) is None

    class Resp:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    seen = []

    def fake_get(url, params=None, **kw):
        seen.append((url, params))
        assert kw["timeout"]
        if "servers" in url:
            return Resp([{"name": "de1.api.radio-browser.info"}])
        return Resp(stations if "name" in params else [])

    monkeypatch.setattr(media.httpx, "get", fake_get)
    played = []
    monkeypatch.setattr(media, "_osa", lambda s: (played.append(s) or (True, "")))
    assert media.play_radio("jazz") == "Playing Top FM."
    assert 'open location "http://t/stream"' in played[0]
    assert seen[1][0].startswith("https://de1.api.radio-browser.info/json/stations/search")
    assert media.stop_radio() == "Radio stopped."
    assert media.stop_radio() == "No radio is playing."


def test_radio_network_failure(monkeypatch):
    def boom(*a, **k):
        raise media.httpx.ConnectError("down")

    monkeypatch.setattr(media.httpx, "get", boom)
    assert "couldn't find" in media.play_radio("jazz").lower()
