import json
import plistlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from control import app, envfile


@pytest.fixture
def env(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    monkeypatch.setattr(envfile, "ENV", p)
    monkeypatch.setattr(envfile, "EXAMPLE", tmp_path / "none")
    monkeypatch.setenv("CYNOX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: None)
    return p


KEY = "AIza" + "x" * 31 + "7Qk2"


def test_envfile_preserves_comments(env):
    env.write_text("# header\nFOO=1\n\nGEMINI_API_KEY=\nOTHER=a b\n")
    envfile.write({"GEMINI_API_KEY": "abc", "NEW": "z"})
    assert env.read_text() == "# header\nFOO=1\n\nGEMINI_API_KEY=abc\nOTHER=a b\nNEW=z\n"
    assert envfile.read()["GEMINI_API_KEY"] == "abc"
    envfile.write({"FOO": None})
    assert "# FOO=" in env.read_text() and "FOO" not in envfile.read()


def test_key_validation_and_masking(env, monkeypatch):
    monkeypatch.setattr(envfile, "check_key", lambda k, timeout=6.0: "ok")
    api = app.Api()
    assert api.key_status() == {"set": False, "masked": ""}
    bad = api.set_key("nope")
    assert bad["ok"] is False and "API key" in bad["error"]
    assert api.set_key("has space " + "x" * 30)["ok"] is False
    r = api.set_key(KEY)
    assert r["set"] and r["masked"] == "•••• 7Qk2" and r["restart_needed"] is False and r["verified"] is True
    assert KEY not in json.dumps(api.key_status())


def test_new_style_keys_accepted_and_google_rejection(env, monkeypatch):
    api = app.Api()
    new_style = "AQ.Ab8RN6" + "y" * 40 + "45kA"  # AI Studio keys don't all start with AIza any more
    monkeypatch.setattr(envfile, "check_key", lambda k, timeout=6.0: "ok")
    assert api.set_key(new_style)["ok"] is True
    monkeypatch.setattr(envfile, "check_key", lambda k, timeout=6.0: "invalid")
    r = api.set_key("z" * 39)
    assert r["ok"] is False and "isn't valid" in r["error"]
    assert api.key_status()["masked"] == "•••• 45kA"  # the bad key didn't overwrite the good one
    monkeypatch.setattr(envfile, "check_key", lambda k, timeout=6.0: "unknown")
    assert api.set_key("w" * 39)["verified"] is False  # offline: saved, just not verified


def test_settings_merge_and_city_clears_coords(env):
    d = app.data_dir()
    (d / "settings.json").write_text(json.dumps(
        {"name": "A", "city": "Colombo", "latitude": 6.9, "longitude": 79.8, "mystery": 1, "tiles": {"mac": False}}))
    api = app.Api()
    s = api.save_settings({"tiles": {"inbox": False}, "humour": "plenty"})["settings"]
    assert s["tiles"]["mac"] is False and s["tiles"]["inbox"] is False and s["tiles"]["weather"] is True
    assert json.loads((d / "settings.json").read_text())["mystery"] == 1
    assert s["latitude"] == 6.9
    r = api.save_settings({"city": "Kandy"})
    assert r["settings"]["latitude"] is None and r["settings"]["longitude"] is None


def test_restart_needed_when_running(env, monkeypatch):
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: {"pid": 1})
    api = app.Api()
    assert api.save_settings({"voice": "Leda"})["restart_needed"] is True
    assert api.save_settings({"humour": "off"})["restart_needed"] is False


def test_launch_agent(tmp_path, monkeypatch):
    plist = tmp_path / "LaunchAgents" / "com.cynox.server.plist"
    monkeypatch.setattr(app, "launch_agent_path", lambda: plist)
    monkeypatch.setattr(app.shutil, "which", lambda n: "/opt/bin/uv")
    run = MagicMock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(app.subprocess, "run", run)
    monkeypatch.setattr(app, "ROOT", tmp_path / "proj")
    app.set_login_item(True)
    d = plistlib.loads(plist.read_bytes())
    assert d["Label"] == "com.cynox.server" and d["RunAtLoad"] is True
    assert d["ProgramArguments"] == ["/opt/bin/uv", "run", "--project", str(tmp_path / "proj"), "cynox"]
    assert d["StandardOutPath"].endswith("data/friday-login.log")
    assert any("bootstrap" in c.args[0] for c in run.call_args_list)
    app.set_login_item(False)
    assert not plist.exists()
    assert any("bootout" in c.args[0] for c in run.call_args_list)


def test_launch_agent_migrates_old_friday_plist(tmp_path, monkeypatch):
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    old = agents / "com.friday.server.plist"
    old.write_bytes(b"old")
    new = agents / "com.cynox.server.plist"
    monkeypatch.setattr(app, "launch_agent_path", lambda: new)
    monkeypatch.setattr(app, "old_launch_agent_path", lambda: old)
    monkeypatch.setattr(app.shutil, "which", lambda n: "/opt/bin/uv")
    run = MagicMock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(app.subprocess, "run", run)
    monkeypatch.setattr(app, "ROOT", tmp_path / "proj")
    app.set_login_item(True)
    assert not old.exists() and new.exists()
    assert any(str(old) in c.args[0] for c in run.call_args_list)  # old agent booted out
    old.write_bytes(b"old")
    app.set_login_item(False)
    assert not old.exists() and not new.exists()


def test_login_toggle_triggers_install(env, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "set_login_item", lambda e: calls.append(e))
    api = app.Api()
    api.save_settings({"start_at_login": True})
    api.save_settings({"start_at_login": True})
    api.save_settings({"start_at_login": False})
    assert calls == [True, False]


def test_activity_labels(env):
    assert app.label_for({"tool": "set_volume", "args": {"level": 30}}) == "Set volume to 30%"
    assert app.label_for({"tool": "open_app", "args": {"name": "Spotify"}}) == "Opened Spotify"
    assert app.label_for({"tool": "add_note", "args": {"title": "X"}}) == 'Note "X"'
    assert app.label_for({"tool": "get_datetime"}) == "Get datetime"
    d = app.data_dir()
    (d / "activity.jsonl").write_text(
        "\n".join(json.dumps({"ts": f"t{i}", "tool": "get_datetime", "ok": True}) for i in range(15)) + "\nbad\n")
    rows = app.read_activity(10)
    assert len(rows) == 10 and rows[0]["ts"] == "t14"


def test_status_adoption(env, monkeypatch):
    api = app.Api()
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: {"pid": 4242, "uptime_s": 90, "provider": "mock"})
    s = api.status()
    assert s["running"] and s["pid"] == 4242 and s["uptime_s"] == 90 and s["provider"] == "mock"
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: None)
    s = api.status()
    assert s["running"] is False and s["pid"] is None and s["port"] == 8765


def test_fetch_stats_via_httpx_mock(monkeypatch):
    resp = MagicMock()
    resp.json.return_value = {"pid": 7, "provider": "gemini"}
    monkeypatch.setattr(app.httpx, "get", lambda *a, **k: resp)
    assert app.Api()._fetch_stats() == {"pid": 7, "provider": "gemini"}

    def boom(*a, **k):
        raise OSError("down")

    monkeypatch.setattr(app.httpx, "get", boom)
    assert app.Api().status()["running"] is False


def test_stats_offline_has_recent_actions(env):
    (app.data_dir() / "activity.jsonl").write_text(json.dumps({"ts": "t", "tool": "set_volume", "ok": True}) + "\n")
    out = app.Api().stats()
    assert out["server"] is None and out["recent_actions"] == ["Set volume"]
    assert "cpu_percent" in out["system"]


def test_explain_failure():
    assert "uv sync" in app.explain_failure(1, ["ModuleNotFoundError: No module named 'fastapi'"])
    assert "port 8765" in app.explain_failure(1, ["OSError: [Errno 48] Address already in use"])
    assert app.explain_failure(3, []) == "Cynox stopped unexpectedly (exit code 3)."
    assert "Boom" in app.explain_failure(1, ["x", "RuntimeError: Boom"])


def test_never_raises(env, monkeypatch):
    api = app.Api()
    monkeypatch.setattr(api, "_read_raw_settings", lambda: (_ for _ in ()).throw(RuntimeError("bad disk")))
    r = api.get_settings()
    assert r["ok"] is False and r["error"].endswith(".")
    assert api.open_path("nope")["ok"] is False


def test_logs_ring(env):
    api = app.Api()
    for i in range(3):
        api._log(f"l{i}")
    r = api.logs(0)
    assert r["lines"] == ["l0", "l1", "l2"] and r["next"] == 3
    assert api.logs(3) == {"lines": [], "next": 3}
