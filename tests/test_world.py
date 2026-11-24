"""World globe (God's Eye View) manager: no network, no real git/npm/node."""
import io
import os
import signal
from types import SimpleNamespace

import pytest

from control import app, world_app
from core import mcp_config, mcp_presets


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("CYNOX_WORLD_DIR", str(tmp_path / "gev"))
    monkeypatch.setenv("CYNOX_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(world_app.WorldApp, "healthy", lambda self, timeout=0.8: False)
    monkeypatch.setattr(world_app.WorldApp, "node_version", lambda self: "26.10.0")
    monkeypatch.setattr(world_app.shutil, "which", lambda name, path=None: "/usr/bin/" + name)
    return world_app.WorldApp()


class FakeProc:
    def __init__(self, lines=(), code=0, pid=4242):
        self.stdout = io.StringIO("".join(line + "\n" for line in lines))
        self.code, self.pid, self.returncode = code, pid, None

    def wait(self):
        self.returncode = self.code
        return self.code

    def poll(self):
        return self.returncode


def _installed(w):
    d = w.directory()
    (d / "node_modules").mkdir(parents=True)
    (d / "server" / "mcp").mkdir(parents=True)
    (d / "server" / "mcp" / "stdio.js").write_text("")
    (d / world_app.MARKER).write_text(w.pinned_sha())


def test_node_check_matrix():
    def chk(s):
        return world_app.node_check(world_app.parse_node_version(s))

    assert chk("v24.14.0")[0]
    assert chk("v24.22.1") == (True, "")
    assert chk("v26.12.1") == (True, "")
    ok, note = chk("v26.10.0")
    assert ok and "security" in note  # allowed, with a warning
    ok, note = chk("v25.1.0")
    assert not ok and "end-of-life" in note
    assert not chk("v24.13.0")[0] and not chk("v22.0.0")[0] and not chk("")[0]


def test_install_sequence_uses_pin_and_npm_ci(world, monkeypatch):
    cmds = []

    def popen(cmd, **kw):
        cmds.append(cmd)
        return FakeProc([f"ran {cmd[0]}"])

    monkeypatch.setattr(world_app.subprocess, "Popen", popen)
    world._worker(world.pinned_sha(), False)
    flat = [" ".join(c) for c in cmds]
    assert flat[0] == "git init -q"
    assert flat[1] == f"git remote add origin {world_app.REPO_URL}"
    assert flat[2] == f"git fetch --depth 1 origin {world_app.PINNED_SHA}"
    assert flat[3].startswith("git checkout") and "FETCH_HEAD" in flat[3]
    assert flat[4].startswith("npm ci") and not any("npm install" in c for c in flat)
    assert flat[5] == "npm run build:panel"
    assert world._error is None
    assert (world.directory() / world_app.MARKER).read_text().strip() == world_app.PINNED_SHA
    assert any("npm ci" in line for line in world.logs()["lines"])


def test_install_failure_is_one_sentence(world, monkeypatch):
    def popen(cmd, **kw):
        return FakeProc(["npm ERR! network"], code=1) if cmd[:2] == ["npm", "ci"] else FakeProc()

    monkeypatch.setattr(world_app.subprocess, "Popen", popen)
    world._worker(world.pinned_sha(), False)
    assert world._error.startswith("npm ci failed:") and world._error.endswith(".")
    assert world.status()["status"] == "error" and not world.installed()


def test_install_blocked_by_old_node_and_not_reentrant(world, monkeypatch):
    monkeypatch.setattr(world_app.WorldApp, "node_version", lambda self: "25.2.0")
    calls = []
    monkeypatch.setattr(world_app.subprocess, "Popen", lambda *a, **k: calls.append(a) or FakeProc())
    world._worker(world.pinned_sha(), False)
    assert "Node 25" in world._error and not calls
    st = world.status()
    assert st["node_ok"] is False and st["status"] == "error"
    world._installing = True
    assert world.install()["status"] == "installing"


def test_install_idempotent_when_installed(world, monkeypatch):
    _installed(world)
    monkeypatch.setattr(world, "_begin", lambda *a: pytest.fail("should not reinstall"))
    st = world.install()
    assert st["installed"] and st["status"] == "installed" and st["pinned_sha"] == world_app.PINNED_SHA


def test_start_uses_own_process_group_and_localhost(world, monkeypatch):
    _installed(world)
    seen = {}

    def popen(cmd, **kw):
        seen.update(cmd=cmd, kw=kw)
        return FakeProc(["ready"])

    monkeypatch.setattr(world_app.subprocess, "Popen", popen)
    world.start()
    assert seen["cmd"][:3] == ["npm", "run", "dev"] and "127.0.0.1" in seen["cmd"] and "4173" in seen["cmd"]
    assert seen["kw"]["start_new_session"] is True and seen["kw"]["cwd"] == str(world.directory())


def test_start_requires_install(world):
    with pytest.raises(world_app.WorldError):
        world.start()


def test_stop_sigterm_then_sigkill(world, monkeypatch):
    sent = []
    world._proc = FakeProc()
    monkeypatch.setattr(world_app.os, "getpgid", lambda pid: 999)
    monkeypatch.setattr(world_app.os, "killpg", lambda pg, sig: sent.append((pg, sig)))
    t = [0.0]
    monkeypatch.setattr(world_app.time, "time", lambda: t[0])
    monkeypatch.setattr(world_app.time, "sleep", lambda s: t.__setitem__(0, t[0] + s + 1))
    world.stop()  # process ignores SIGTERM
    assert sent == [(999, signal.SIGTERM), (999, signal.SIGKILL)]

    sent.clear()
    proc2 = FakeProc()
    world._proc = proc2

    def killpg(pg, sig):
        sent.append((pg, sig))
        proc2.returncode = 0

    monkeypatch.setattr(world_app.os, "killpg", killpg)
    world.stop()
    assert sent == [(999, signal.SIGTERM)]


def test_stop_refuses_foreign_process(world, monkeypatch):
    monkeypatch.setattr(world_app.WorldApp, "healthy", lambda self, timeout=0.8: True)
    with pytest.raises(world_app.WorldError, match="outside CYNOX"):
        world.stop()


def test_health_check(monkeypatch):
    w = world_app.WorldApp()
    monkeypatch.setattr(world_app.httpx, "get", lambda url, timeout: SimpleNamespace(status_code=200))
    assert w.healthy() is True
    monkeypatch.setattr(world_app.httpx, "get", lambda url, timeout: SimpleNamespace(status_code=502))
    assert w.healthy() is False

    def boom(url, timeout):
        raise OSError("refused")

    monkeypatch.setattr(world_app.httpx, "get", boom)
    assert w.healthy() is False


def test_update_moves_pin_only_via_update(world, monkeypatch):
    _installed(world)
    new = "a" * 40
    began = []
    monkeypatch.setattr(world, "latest_upstream", lambda: new)
    monkeypatch.setattr(world, "_begin", lambda sha, pin: began.append((sha, pin)) or True)
    assert world.pinned_sha() == world_app.PINNED_SHA
    world.update()
    assert began == [(new, True)]


def test_preset_uses_absolute_path_and_no_confirm(world):
    p = mcp_presets.make_presets()["world"]
    assert p["command"] == "node" and p["enabled"] is False and p["preset"] == "world"
    script, flag, base = p["args"]
    assert os.path.isabs(script) and script.endswith("server/mcp/stdio.js")
    assert script.startswith(str(world.directory()))
    assert flag == "--api-base" and base == "http://localhost:4173"
    assert 0 < len(p["include"]) <= 16 and p["confirm"] == []


def test_plugin_enabled_only_when_settings_and_installed(world, monkeypatch):
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: None)
    api = app.Api()
    settings = app.data_dir() / "settings.json"

    def enabled():
        return mcp_config.load_config()["mcpServers"]["world"]["enabled"]

    api._world_sync()
    assert enabled() is False
    settings.write_text('{"world": {"enabled": true, "globe": true}}')
    api._world_sync()
    assert enabled() is False  # not installed yet
    _installed(api._world)
    api._world_sync()
    assert enabled() is True
    settings.write_text('{"world": {"enabled": true, "globe": false}}')
    api._world_sync()
    assert enabled() is False
    settings.write_text('{"world": {"enabled": false, "globe": true}}')
    api._world_sync()
    assert enabled() is False


def test_server_start_stop_drives_globe(world, monkeypatch):
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: None)
    monkeypatch.setattr(app.Api, "_spawn", lambda self: FakeProc())
    monkeypatch.setattr(app.threading, "Thread", lambda *a, **k: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(app.time, "sleep", lambda s: None)
    api = app.Api()
    _installed(api._world)
    (app.data_dir() / "settings.json").write_text('{"world": {"enabled": true, "globe": true}}')
    calls = []
    monkeypatch.setattr(api._world, "start", lambda: calls.append("start"))
    monkeypatch.setattr(api._world, "shutdown", lambda: calls.append("stop"))
    api.start()
    assert calls == ["start"]
    api.stop()
    assert "stop" in calls
    calls.clear()
    (app.data_dir() / "settings.json").write_text('{"world": {"enabled": true, "globe": false}}')
    api._proc = None
    api.start()
    assert calls == []


def test_api_error_shapes(world, monkeypatch):
    monkeypatch.setattr(app.Api, "_fetch_stats", lambda self, t=1.5: None)
    api = app.Api()
    st = api.world_status()
    for k in ("installed", "status", "running", "url", "node_version", "node_ok", "pinned_sha", "error", "log_tail"):
        assert k in st
    assert st["status"] == "not_installed" and st["url"] == "http://localhost:4173" and st["installed"] is False
    r = api.world_start()
    assert r["ok"] is False and r["error"].endswith(".")

    def boom():
        raise world_app.WorldError("Couldn't reach GitHub to check for a newer version.")

    monkeypatch.setattr(api._world, "latest_upstream", boom)
    assert api.world_update() == {"ok": False, "error": "Couldn't reach GitHub to check for a newer version."}
    assert api.world_logs(0)["next"] == 0
