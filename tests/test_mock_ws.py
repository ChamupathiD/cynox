import json

import pytest
from fastapi.testclient import TestClient

from core import server


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("FRIDAY_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FRIDAY_MOCK_CHUNK_DELAY", "0")
    monkeypatch.setenv("FRIDAY_MOCK_PAUSE", "0.2")
    return TestClient(server.app)


def collect_turn(ws):
    events, audio = [], 0
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            audio += len(msg["bytes"])
            continue
        ev = json.loads(msg["text"])
        events.append(ev)
        if ev["type"] == "state" and ev["state"] == "idle":
            return events, audio


def check_full_turn(events, audio):
    states = [e["state"] for e in events if e["type"] == "state"]
    assert states[-3:] == ["thinking", "speaking", "idle"]
    finals = [e for e in events if e["type"] == "transcript" and e["final"]]
    assert [f["role"] for f in finals] == ["user", "friday"]
    assert any(e["type"] == "transcript" and not e["final"] and e["role"] == "friday" for e in events)
    tools = [e for e in events if e["type"] == "tool"]
    assert [t["status"] for t in tools] == ["running", "done"]
    assert tools[0]["name"] == "get_datetime" and "20" in tools[1]["result"]
    assert audio > 40000  # ~2s of 24 kHz PCM16 = 96000 bytes
    assert audio % 2 == 0


def test_text_turn(client):
    with client.websocket_connect("/ws") as ws:
        ready = ws.receive_json()
        assert ready == {"type": "ready", "provider": "mock", "voice": "Kore", "name": "Chamupathi"}
        ws.send_text(json.dumps({"type": "text", "text": "hello there"}))
        events, audio = collect_turn(ws)
        check_full_turn(events, audio)
        assert [e for e in events if e["type"] == "transcript" and e["final"]][0]["text"] == "hello there"


def test_audio_turn_with_mic_off(client):
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        chunk = b"\x01\x00" * 640  # 40 ms
        for _ in range(50):  # 2 s
            ws.send_bytes(chunk)
        ws.send_text(json.dumps({"type": "mic", "on": False}))
        events, audio = collect_turn(ws)
        assert events[0] == {"type": "state", "state": "listening"}
        check_full_turn(events, audio)


def test_static_ui_no_store(client, tmp_path):
    r = client.get("/dev.html")
    if r.status_code == 200:
        assert r.headers["cache-control"] == "no-store"
