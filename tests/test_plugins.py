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
        if name == "world":  # local globe pinned by git SHA; read-only queries, nothing leaves the machine
            assert len(s["include"]) <= 12 and s["confirm"] == []
            assert not {"next_satellite_pass", "satellites_overhead", "get_earthquakes", "get_active_fires",
                        "get_cyclones", "get_recent_launches"} & set(s["include"])
            continue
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


# ---------- flattening, preset migration, persona ----------

from core.schema import flatten_schema, unflatten_args  # noqa: E402

_AREA = {"type": "object", "description": "Where to look.", "properties": {
    "place": {"type": "string", "description": "A place name."},
    "lat": {"type": "number"}, "lon": {"type": "number"}, "radius_km": {"type": "number", "description": "Radius."},
    "bbox": {"type": "array", "items": {"type": "number"}}}}


def test_flatten_situation_brief_roundtrip():
    schema = to_gemini_schema({"type": "object", "properties": {"area": _AREA, "hours": {"type": "integer"}},
                               "required": ["area"]})
    flat, mapping = flatten_schema(schema)
    assert set(flat["properties"]) == {"area_place", "area_lat", "area_lon", "area_radius_km", "area_bbox", "hours"}
    assert "required" not in flat  # parent was required: no child is
    assert flat["properties"]["area_place"]["description"].startswith("Where to look")
    assert flat["properties"]["area_radius_km"]["description"] == "Radius."
    args, err = unflatten_args({"area_place": "Sri Lanka", "area_lat": None, "area_lon": "", "hours": 2}, mapping)
    assert err is None and args == {"area": {"place": "Sri Lanka"}, "hours": 2}
    args, err = unflatten_args({"area_lat": 6.9, "area_lon": 79.8, "area_radius_km": 200}, mapping)
    assert args == {"area": {"lat": 6.9, "lon": 79.8, "radius_km": 200}}
    assert unflatten_args({"hours": 1}, mapping)[1] == "Say where: a place name, or lat and lon."


def test_flatten_optional_parent_deeper_nesting_and_collision():
    loc = {"type": "object", "properties": {"place": {"type": "string"}, "lat": {"type": "number"},
                                            "extra": {"type": "object", "properties": {"x": {"type": "string"}}}}}
    schema = to_gemini_schema({"type": "object", "properties": {
        "satellite": {"type": "string"}, "location": loc, "location_place": {"type": "string"}}, "required": ["satellite"]})
    flat, mapping = flatten_schema(schema)
    assert flat["required"] == ["satellite"]
    assert "location_place_2" in flat["properties"] and "location_place" in flat["properties"]
    assert flat["properties"]["location_extra"]["type"] == "object"  # deeper nesting untouched
    args, err = unflatten_args({"satellite": "ISS", "location_place_2": "Bangalore", "location_place": "keep"}, mapping)
    assert err is None and args == {"satellite": "ISS", "location_place": "keep", "location": {"place": "Bangalore"}}
    args, err = unflatten_args({"satellite": "ISS"}, mapping)  # optional parent, nothing given
    assert err is None and args == {"satellite": "ISS"}


def test_flatten_leaves_flat_schema_alone():
    schema = to_gemini_schema({"type": "object", "properties": {"destination": {"type": "string"}}, "required": ["destination"]})
    flat, mapping = flatten_schema(schema)
    assert flat == schema and mapping == {}


def test_world_preset_migration_only_for_untouched_defaults():
    from core.mcp_presets import OLD_DEFAULT_INCLUDES, WORLD_INCLUDE

    cfg = mcp_config.load_config()
    cfg["mcpServers"]["world"]["include"] = sorted(OLD_DEFAULT_INCLUDES["world"][0])
    mcp_config.save_config(cfg)
    assert mcp_config.load_config()["mcpServers"]["world"]["include"] == WORLD_INCLUDE
    assert json.loads(mcp_config.config_path().read_text())["mcpServers"]["world"]["include"] == WORLD_INCLUDE
    custom = ["situation_brief", "satellites_overhead"]
    mcp_config.update_plugin("world", {"include": custom})
    assert mcp_config.load_config()["mcpServers"]["world"]["include"] == custom


def test_hub_flattened_call_rebuilds_nested(tmp_path, monkeypatch):
    script = tmp_path / "nested_server.py"
    script.write_text(textwrap.dedent('''
        from typing import Optional
        from pydantic import BaseModel
        from mcp.server.mcpserver import MCPServer
        mcp = MCPServer("n")
        class Area(BaseModel):
            place: Optional[str] = None
            lat: Optional[float] = None
            lon: Optional[float] = None
        @mcp.tool()
        def brief(area: Area) -> str:
            """Brief."""
            return "got:" + ",".join(f"{k}={v}" for k, v in sorted(area.model_dump(exclude_none=True).items()))
        mcp.run()
    '''))
    cfg = mcp_config.load_config()
    cfg["mcpServers"]["nest"] = {"command": sys.executable, "args": [str(script)], "env": {}, "enabled": True,
                                 "include": None, "confirm": [], "description": "t", "preset": None}
    mcp_config.save_config(cfg)

    import core.mcp_hub as _hub

    def _no_geo(place: str):
        raise RuntimeError("offline")
    monkeypatch.setattr(_hub, "_geocode_area", _no_geo)  # place passes through unchanged when geocoding fails

    async def go():
        reg = ToolRegistry()
        hub = Hub(reg, init_timeout=30, ping_every=5)
        try:
            await hub.start()
            assert hub.info("nest")[0] == "ok", hub.info("nest")
            spec = reg.get("nest__brief")
            assert "area_place" in spec.params_schema["properties"] and "area" not in spec.params_schema["properties"]
            ok, res = await reg.dispatch_ex("nest__brief", {"area_place": "Colombo", "area_lat": None})
            assert ok and res == "got:place=Colombo"
            ok, res = await reg.dispatch_ex("nest__brief", {})
            assert ok and res == "Say where: a place name, or lat and lon."
        finally:
            await hub.stop()

    asyncio.run(go())


def test_persona_world_guidance(monkeypatch):
    from core import persona

    base = {"world": {"enabled": True, "planes": True, "sky": True, "safety": False, "commute": True},
            "humour": "off", "tools": {}}
    monkeypatch.setattr(mcp_config, "is_enabled", lambda n: n == "world")
    text = persona.system_prompt(base)
    assert "what_is_flying_over" in text and "next_passes" in text and "travel_time" in text
    assert "safety_check" not in text and "world__" in text and "area_place" in text
    assert "world__" not in persona.system_prompt({**base, "world": {**base["world"], "enabled": False}})


# ---------- place -> lat/lon resolution ----------

from core.schema import resolve_places  # noqa: E402


def _area_mapping(maximum: float | None = None):
    rad: dict = {"type": "number"}
    if maximum:
        rad["maximum"] = maximum
    area = {**_AREA, "properties": {**_AREA["properties"], "radius_km": rad}}
    return flatten_schema(to_gemini_schema({"type": "object", "properties": {"area": area}}))[1]


def test_resolve_place_to_latlon_radius():
    m = _area_mapping()
    got = resolve_places({"area": {"place": "Sri Lanka"}}, m, lambda p: (7.0, 80.7, "Sri Lanka", "country"))
    assert got == {"area": {"lat": 7.0, "lon": 80.7, "radius_km": 400.0}}
    got = resolve_places({"area": {"place": "Colombo"}}, m, lambda p: (6.9, 79.8, "Colombo", "city"))
    assert got["area"]["radius_km"] == 60.0
    got = resolve_places({"area": {"place": "x"}}, m, lambda p: (1, 2, "x", 330.0))
    assert got["area"]["radius_km"] == 330.0
    got = resolve_places({"area": {"place": "x"}}, m, lambda p: (1, 2, "x", None))
    assert got["area"]["radius_km"] == 25.0
    got = resolve_places({"area": {"place": "x", "radius_km": 5}}, m, lambda p: (1, 2, "x", "country"))
    assert got["area"] == {"lat": 1.0, "lon": 2.0, "radius_km": 5}
    got = resolve_places({"area": {"place": "x"}}, _area_mapping(300), lambda p: (1, 2, "x", "country"))
    assert got["area"]["radius_km"] == 300.0


def test_resolve_leaves_explicit_coords_failures_and_other_schemas():
    m = _area_mapping()
    boom = lambda p: (_ for _ in ()).throw(RuntimeError("down"))  # noqa: E731
    explicit = {"area": {"lat": 1, "lon": 2, "place": "x"}}
    assert resolve_places(explicit, m, boom) == explicit
    assert resolve_places({"area": {"place": "Kandy"}}, m, boom) == {"area": {"place": "Kandy"}}
    loc = {"type": "object", "properties": {"place": {"type": "string"}, "country": {"type": "string"}}}
    m2 = flatten_schema(to_gemini_schema({"type": "object", "properties": {"location": loc}}))[1]
    a = {"location": {"place": "Kandy"}}
    assert resolve_places(a, m2, lambda p: (1, 2, "x", "city")) == a
