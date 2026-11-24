"""Plug-in hub: schema conversion, naming, confirm globs, mcp.json, /api/plugins, and a real stdio round trip."""
from __future__ import annotations

import asyncio
import json
import sys
import textwrap

import pytest
from fastapi.testclient import TestClient

from core import mcp_config
from core.mcp_hub import Hub, flatten_result, needs_confirm, sanitize_tool_name
from core.mcp_presets import DEFAULT_CONFIRM
from core.schema import to_gemini_schema
from core.tools import ToolRegistry, registry


# ---------- schema ----------


def test_schema_nested_and_cleanup():
    s = to_gemini_schema({
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "additionalProperties": False,
        "title": "X",
        "properties": {
            "to": {"type": "string", "description": "who", "default": "me", "format": "email"},
            "when": {"type": "string", "format": "date-time"},
            "mode": {"type": "string", "enum": ["a", "b"]},
            "opts": {"type": "object", "properties": {"n": {"type": "integer", "default": 1}}, "required": ["n", "ghost"]},
            "tags": {"type": "array"},
        },
        "required": ["to", "missing"],
    })
    assert s["required"] == ["to"]
    assert s["properties"]["to"] == {"type": "string", "description": "who"}
    assert s["properties"]["when"]["format"] == "date-time"
    assert s["properties"]["mode"]["enum"] == ["a", "b"]
    assert s["properties"]["opts"]["required"] == ["n"]
    assert s["properties"]["tags"]["items"] == {"type": "string"}
    assert "additionalProperties" not in s and "$schema" not in s and "title" not in s


def test_schema_anyof_takes_first_non_null_and_nullable():
    s = to_gemini_schema({"type": "object", "properties": {
        "a": {"anyOf": [{"type": "null"}, {"type": "integer"}], "description": "d"},
        "b": {"oneOf": [{"type": "string"}, {"type": "number"}]},
        "c": {"type": ["string", "null"]},
    }})
    p = s["properties"]
    assert p["a"] == {"type": "integer", "description": "d", "nullable": True}
    assert p["b"] == {"type": "string"}
    assert p["c"] == {"type": "string", "nullable": True}


def test_schema_refs_inline_or_degrade():
    s = to_gemini_schema({
        "type": "object",
        "properties": {
            "p": {"$ref": "#/$defs/Pt"},
            "rec": {"$ref": "#/$defs/Node"},
            "far": {"$ref": "https://example.com/x.json", "description": "remote"},
        },
        "$defs": {
            "Pt": {"type": "object", "properties": {"x": {"type": "number"}}},
            "Node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}}},
        },
    })
    assert s["properties"]["p"]["properties"]["x"] == {"type": "number"}
    assert s["properties"]["rec"]["properties"]["next"] == {"type": "string"}  # recursion degrades
    assert s["properties"]["far"] == {"type": "string", "description": "remote"}
    assert "$defs" not in s


def test_schema_missing_properties_and_garbage():
    assert to_gemini_schema({"type": "object"}) == {"type": "object", "properties": {}}
    assert to_gemini_schema(None) == {"type": "object", "properties": {}}
    assert to_gemini_schema({})["properties"] == {}
    s = to_gemini_schema({"type": "object", "properties": {"o": {"type": "object"}}})
    assert s["properties"]["o"] == {"type": "object", "properties": {}}


# ---------- naming, confirm, results ----------


def test_sanitize_tool_name():
    assert sanitize_tool_name("gmail", "message-search") == "gmail__message_search"
    n = sanitize_tool_name("srv", "x.y/z " + "a" * 100)
    assert len(n) == 64 and all(c.isalnum() or c == "_" for c in n)


def test_confirm_globs():
    pats = ["*send*", "browser_click", "*move*"]
    assert needs_confirm("telegram-send-message", pats)
    assert needs_confirm("message-move-to-trash", pats)
    assert needs_confirm("Browser_Click", pats)
    assert not needs_confirm("browser_snapshot", pats)
    assert not needs_confirm("anything", [])
    assert needs_confirm("delete_file", DEFAULT_CONFIRM) and not needs_confirm("list_directory", DEFAULT_CONFIRM)


def test_flatten_result():
    from mcp_types import ImageContent, TextContent

    out = flatten_result([TextContent(text="hello"), ImageContent(data="AAAA", mime_type="image/png")])
    assert out == "hello\n[image omitted]"
    long = flatten_result([TextContent(text="x" * 9000)])
    assert len(long) < 4100 and long.endswith("[truncated]")
    assert flatten_result([]) == "(no output)"


# ---------- mcp.json ----------


def test_default_config_created_with_pinned_disabled_presets():
    cfg = mcp_config.load_config()
    assert mcp_config.config_path().exists()
    assert set(cfg["mcpServers"]) == {"apple", "playwright", "filesystem", "telegram", "gmail", "world"}
    for name, s in cfg["mcpServers"].items():
        assert s["enabled"] is False and s["preset"] == name
        assert len(s["include"]) <= 12
        assert s["confirm"]
        assert "@latest" not in " ".join(s["args"])
        assert any("@" in a and a[-1].isdigit() for a in s["args"] if not a.startswith("/")), name  # pinned version
    fs = cfg["mcpServers"]["filesystem"]["args"]
    assert all(a.startswith("/") for a in fs[2:]) and len(fs) == 5  # expanded absolute paths
    assert json.loads(mcp_config.config_path().read_text()) == cfg


def test_corrupt_config_is_recreated():
    mcp_config.config_path().write_text("{nope")
    assert "gmail" in mcp_config.load_config()["mcpServers"]


def test_add_update_remove_rules(monkeypatch):
    monkeypatch.setattr(mcp_config, "store_secret", lambda n, v: "${" + n + "}")
    name, spec = mcp_config.add_plugin({"name": "mine", "command": "echo", "args": ["hi"], "enabled": True,
                                        "env": {"MY_TOKEN": "s3cret", "PLAIN": "v"}})
    assert name == "mine" and spec["enabled"] is False  # never auto-enabled
    assert spec["env"] == {"MY_TOKEN": "${MY_TOKEN}", "PLAIN": "v"}
    assert "s3cret" not in mcp_config.config_path().read_text()
    with pytest.raises(mcp_config.ConfigError):
        mcp_config.add_plugin({"name": "mine", "command": "x"})
    with pytest.raises(mcp_config.ConfigError):
        mcp_config.add_plugin({"name": "Bad Name", "command": "x"})
    assert mcp_config.update_plugin("mine", {"enabled": True, "include": ["a"]})["include"] == ["a"]
    with pytest.raises(mcp_config.ConfigError):
        mcp_config.update_plugin("mine", {"enabled": "yes"})
    # presets keep their pinned command; they can't be removed
    before = mcp_config.load_config()["mcpServers"]["gmail"]["args"]
    mcp_config.update_plugin("gmail", {"args": ["evil"], "command": "evil"})
    assert mcp_config.load_config()["mcpServers"]["gmail"]["args"] == before
    with pytest.raises(mcp_config.ConfigError):
        mcp_config.remove_plugin("gmail")
    mcp_config.remove_plugin("mine")
    assert "mine" not in mcp_config.load_config()["mcpServers"]


def test_env_masking():
    env = {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "abcdef", "GOOGLE_CLIENT_SECRET": "", "X_TOKEN": "t", "MY_KEY": "k"}
    pub = mcp_config.public_env(env)
    assert pub == {"TELEGRAM_API_ID": "123", "TELEGRAM_API_HASH": "••••", "GOOGLE_CLIENT_SECRET": "", "X_TOKEN": "••••", "MY_KEY": "••••"}
    assert mcp_config.resolve_env({"A": "", "B": "x"}) == {"B": "x"}


# ---------- /api/plugins ----------


@pytest.fixture
def client(monkeypatch):
    from core import plugins_api

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(plugins_api.plugin_hub, "restart_server", noop)
    monkeypatch.setattr(plugins_api.plugin_hub, "stop_server", noop)
    monkeypatch.setattr(mcp_config, "store_secret", lambda n, v: "${" + n + "}")
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(plugins_api.router)
    return TestClient(app)


def test_api_plugins_list_and_masking(client, monkeypatch):
    mcp_config.update_plugin("telegram", {"env": {"TELEGRAM_API_ID": "42", "TELEGRAM_API_HASH": "topsecret"}})
    monkeypatch.setenv("TELEGRAM_API_HASH", "topsecret")
    r = client.get("/api/plugins")
    assert r.status_code == 200
    items = {p["name"]: p for p in r.json()}
    assert set(items) == {"apple", "playwright", "filesystem", "telegram", "gmail", "world"}
    tg = items["telegram"]
    assert tg["env"] == {"TELEGRAM_API_ID": "42", "TELEGRAM_API_HASH": "••••"}
    assert "topsecret" not in r.text
    assert tg["status"] == "off" and tg["enabled"] is False and tg["tools"] == []
    for key in ("name", "description", "preset", "enabled", "status", "error", "tools", "command", "args"):
        assert key in tg


def test_api_plugins_crud(client):
    assert client.put("/api/plugins/nope", json={"enabled": True}).status_code == 404
    r = client.put("/api/plugins/apple", json={"enabled": True})
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert client.put("/api/plugins/apple", json={"enabled": "x"}).status_code == 422
    r = client.post("/api/plugins", json={"name": "mine", "command": "echo", "args": [], "env": {}, "description": "d"})
    assert r.status_code == 200 and r.json()["preset"] is None and r.json()["enabled"] is False
    assert client.post("/api/plugins", json={"name": "mine", "command": "echo"}).status_code == 422
    assert client.delete("/api/plugins/gmail").status_code == 422  # presets can't be deleted
    assert client.delete("/api/plugins/mine").json() == {"ok": True}
    assert client.delete("/api/plugins/mine").status_code == 404


def test_control_api_offline(monkeypatch):
    from control import app as capp

    api = capp.Api()
    monkeypatch.setattr(api, "_fetch_stats", lambda *a, **k: None)
    monkeypatch.setattr(mcp_config, "store_secret", lambda n, v: "${" + n + "}")
    assert {p["name"] for p in api.plugins()} >= {"apple", "gmail"}
    assert api.set_plugin("apple", {"enabled": True})["enabled"] is True
    assert api.set_plugin("zzz", {"enabled": True})["ok"] is False
    added = api.add_plugin({"name": "mine", "command": "echo"})
    assert added["name"] == "mine"
    assert api.remove_plugin("gmail")["ok"] is False
    assert api.remove_plugin("mine") == {"ok": True}


# ---------- integration: a real stdio MCP server ----------

SERVER = textwrap.dedent(
    """
    import os
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer("tiny")

    @mcp.tool()
    def echo(text: str) -> str:
        "Echo text back"
        return "echo:" + text

    @mcp.tool()
    def send_note(to: str) -> str:
        "Pretend to send a note"
        return "sent to " + to

    @mcp.tool()
    def boom() -> str:
        "Always fails"
        raise ValueError("kaput")

    @mcp.tool()
    def die() -> str:
        "Kill the server"
        os._exit(3)

    mcp.run()
    """
)


def _setup_server(tmp_path, **extra):
    script = tmp_path / "tiny_server.py"
    script.write_text(SERVER)
    cfg = mcp_config.load_config()
    cfg["mcpServers"]["tiny"] = {
        "command": sys.executable, "args": [str(script)], "env": {}, "enabled": True,
        "include": None, "confirm": ["send_*"], "description": "t", "preset": None, **extra,
    }
    mcp_config.save_config(cfg)


def test_hub_integration(tmp_path):
    _setup_server(tmp_path)
    asyncio.run(_integration())


async def _integration():
    reg = ToolRegistry()
    hub = Hub(reg, init_timeout=30, ping_every=0.3)
    try:
        await hub.start()
        status, err, tools = hub.info("tiny")
        assert status == "ok", err
        assert sorted(tools) == ["tiny__boom", "tiny__die", "tiny__echo", "tiny__send_note"]
        echo, send = reg.get("tiny__echo"), reg.get("tiny__send_note")
        assert echo.side_effect == "local" and send.side_effect == "external"
        assert echo.group == "plugin:tiny" and echo.description.startswith("[tiny] Echo")
        assert echo.params_schema["properties"]["text"]["type"] == "string"

        ok, res = await reg.dispatch_ex("tiny__echo", {"text": "hi"})
        assert ok and res == "echo:hi"
        ok, res = await reg.dispatch_ex("tiny__boom", {})
        assert not ok and "boom" in res

        # external tool is parked behind the confirm gate and only runs after approval
        from core.confirm import gate

        ok, res = await reg.dispatch_ex("tiny__send_note", {"to": "bob"})
        assert ok and res["status"] == "needs_confirmation"
        assert await gate.resolve(res["token"], True) == "sent to bob"

        # visible in Gemini declarations
        names = {d.name for d in reg.declarations({"tools": {}})}
        assert "tiny__echo" in names
        # the server's on/off switch hides them
        cfg = mcp_config.load_config()
        cfg["mcpServers"]["tiny"]["enabled"] = False
        mcp_config.save_config(cfg)
        assert "tiny__echo" not in {d.name for d in reg.declarations({"tools": {}})}
        cfg["mcpServers"]["tiny"]["enabled"] = True
        mcp_config.save_config(cfg)

        # crash: the call fails, status goes to error, tools disappear, CYNOX keeps running
        ok, res = await reg.dispatch_ex("tiny__die", {})
        assert not ok
        for _ in range(50):
            if hub.info("tiny")[0] == "error":
                break
            await asyncio.sleep(0.1)
        status, err, tools = hub.info("tiny")
        assert status == "error" and err and tools == []
        assert reg.get("tiny__echo") is None
        assert any(p["name"] == "tiny" and p["status"] == "error" for p in hub.plugins())

        # restart brings it back
        await hub.restart_server("tiny")
        assert hub.info("tiny")[0] == "ok" and reg.get("tiny__echo") is not None
    finally:
        await hub.stop()
    assert hub.info("tiny")[0] in ("off", "error") and reg.get("tiny__echo") is None


def test_hub_include_filter_and_bad_command(tmp_path):
    _setup_server(tmp_path, include=["echo"])
    cfg = mcp_config.load_config()
    cfg["mcpServers"]["broken"] = {**cfg["mcpServers"]["tiny"], "command": "/nonexistent/binary", "args": []}
    mcp_config.save_config(cfg)

    async def go():
        reg = ToolRegistry()
        hub = Hub(reg, init_timeout=30)
        try:
            await hub.start()
            assert hub.info("tiny")[2] == ["tiny__echo"]
            status, err, tools = hub.info("broken")
            assert status == "error" and err and tools == []
        finally:
            await hub.stop()

    asyncio.run(go())


def test_global_registry_untouched_by_plugins():
    assert not [n for n in registry.tools if "__" in n]
