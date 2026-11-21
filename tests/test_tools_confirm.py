import asyncio

import pytest

from core import confirm
from core.tools import ToolRegistry, ToolSpec, load_tools, registry, tool


def test_registry_declarations():
    load_tools()
    decls = {d.name: d for d in registry.declarations()}
    for name in ("open_app", "quit_app", "set_volume", "get_volume", "get_datetime", "create_note", "confirm_action"):
        assert name in decls
    assert decls["set_volume"].parameters_json_schema["required"] == ["level"]
    assert decls["get_datetime"].parameters_json_schema is None  # no params


def test_bad_side_effect():
    with pytest.raises(ValueError):
        ToolRegistry().register(ToolSpec("x", "d", {}, "bogus", lambda: 1))  # type: ignore[arg-type]


def test_dispatch_unknown_and_errors():
    asyncio.run(_test_dispatch_unknown_and_errors())


async def _test_dispatch_unknown_and_errors():
    ok, res = await registry.dispatch_ex("nope", {})
    assert not ok and "Unknown" in res

    @tool("_boom", "boom")
    def boom():
        raise RuntimeError("bang")

    ok, res = await registry.dispatch_ex("_boom", {})
    assert not ok and "bang" in res
    registry.tools.pop("_boom")


def test_confirm_gate_flow():
    asyncio.run(_test_confirm_gate_flow())


async def _test_confirm_gate_flow():
    load_tools()
    calls = []

    @tool("_send", "Send a thing", {"type": "object", "properties": {"to": {"type": "string"}}}, side_effect="external")
    def send(to: str):
        calls.append(to)
        return f"sent to {to}"

    try:
        res = await registry.dispatch("_send", {"to": "Amma"})
        assert res["status"] == "needs_confirmation" and res["token"] and "Amma" in res["summary"]
        assert calls == []  # not executed yet

        out = await registry.dispatch("confirm_action", {"token": res["token"], "approved": True})
        assert out == "sent to Amma" and calls == ["Amma"]
        # token is single-use
        again = await registry.dispatch("confirm_action", {"token": res["token"], "approved": True})
        assert "No pending" in again and calls == ["Amma"]

        res2 = await registry.dispatch("_send", {"to": "Bob"})
        out2 = await registry.dispatch("confirm_action", {"token": res2["token"], "approved": False})
        assert "Cancelled" in out2 and calls == ["Amma"]
        assert not confirm.gate.pending
    finally:
        registry.tools.pop("_send")


def test_confirm_unknown_token():
    asyncio.run(_test_confirm_unknown_token())


async def _test_confirm_unknown_token():
    load_tools()
    out = await registry.dispatch("confirm_action", {"token": "zzz", "approved": True})
    assert "No pending" in out
