"""Tool registry: decorator, Gemini FunctionDeclarations, dispatch."""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

SideEffect = Literal["none", "local", "external"]

log = logging.getLogger("tool")

TOOL_GROUPS: dict[str, str] = {
    "open_app": "apps",
    "quit_app": "apps",
    "set_volume": "volume",
    "get_volume": "volume",
    "create_note": "notes",
    "get_reminders": "reminders",
    "add_reminder": "reminders",
    "set_timer": "reminders",
    "remind_me": "reminders",
    "list_schedule": "reminders",
    "cancel": "reminders",
    "create_routine": "reminders",
    "list_routines": "reminders",
    "delete_routine": "reminders",
    "remember": "memory",
    "recall": "memory",
    "forget": "memory",
    "media_control": "media",
    "now_playing": "media",
    "play_music": "media",
    "play_youtube": "media",
    "play_radio": "media",
    "stop_radio": "media",
    "what_is_flying_over": "world:planes",
    "next_passes": "world:sky",
    "launches_today": "world:sky",
    "safety_check": "world:safety",
    "travel_time": "world:commute",
}
PLUGIN_GROUP_PREFIX = "plugin:"
WORLD_GROUP_PREFIX = "world:"
SWITCHED_OFF = "That ability is switched off in CYNOX Control."
WORLD_SWITCHED_OFF = "That's switched off in CYNOX Control \u2192 World."


def off_message(name: str) -> str:
    return WORLD_SWITCHED_OFF if (TOOL_GROUPS.get(name) or "").startswith(WORLD_GROUP_PREFIX) else SWITCHED_OFF


def tool_enabled(name: str, settings: dict[str, Any] | None = None, spec: "ToolSpec | None" = None) -> bool:
    group = TOOL_GROUPS.get(name)
    if group is None:
        spec = spec or registry.tools.get(name)
        if spec is not None and spec.group and spec.group.startswith(PLUGIN_GROUP_PREFIX):
            from core.mcp_config import is_enabled

            return is_enabled(spec.group[len(PLUGIN_GROUP_PREFIX):])  # plug-in tools follow their server's switch
        return True
    if settings is None:
        from core.settings import load_settings

        settings = load_settings()
    if group.startswith(WORLD_GROUP_PREFIX):  # live-data features: master switch AND the feature's own flag
        w = settings.get("world") or {}
        return bool(w.get("enabled")) and bool(w.get(group[len(WORLD_GROUP_PREFIX):]))
    return bool((settings.get("tools") or {}).get(group, True))


@dataclass
class ToolSpec:
    name: str
    description: str
    params_schema: dict[str, Any]
    side_effect: SideEffect
    fn: Callable[..., Any]
    group: str | None = None  # e.g. "plugin:gmail" for hub tools; native tools use TOOL_GROUPS instead


@dataclass
class ToolRegistry:
    tools: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if spec.side_effect not in ("none", "local", "external"):
            raise ValueError(f"bad side_effect {spec.side_effect!r}")
        self.tools[spec.name] = spec

    def unregister(self, name: str) -> None:
        self.tools.pop(name, None)

    def unregister_group(self, group: str) -> list[str]:
        gone = [n for n, t in self.tools.items() if t.group == group]
        for n in gone:
            del self.tools[n]
        return gone

    def get(self, name: str) -> ToolSpec | None:
        return self.tools.get(name)

    def declarations(self, settings: dict[str, Any] | None = None) -> list[Any]:
        from google.genai import types

        if settings is None:
            from core.settings import load_settings

            settings = load_settings()
        out = []
        for spec in list(self.tools.values()):
            if not tool_enabled(spec.name, settings, spec):
                continue
            kwargs: dict[str, Any] = {"name": spec.name, "description": spec.description}
            if spec.params_schema.get("properties"):
                kwargs["parameters_json_schema"] = spec.params_schema
            out.append(types.FunctionDeclaration(**kwargs))
        return out

    async def _call(self, spec: ToolSpec, args: dict[str, Any]) -> Any:
        if inspect.iscoroutinefunction(spec.fn):
            return await spec.fn(**args)
        return await asyncio.to_thread(spec.fn, **args)

    async def dispatch_ex(self, name: str, args: dict[str, Any] | None) -> tuple[bool, Any]:
        """Run a tool; returns (ok, result). External tools go through the confirm gate. Never raises."""
        from core.confirm import gate

        args = dict(args or {})
        spec = self.get(name)
        if spec is None:
            return False, f"Unknown tool: {name}"
        if not tool_enabled(name, None, spec):
            log.info("%s %s refused (switched off)", name, json.dumps(args, default=str)[:300])
            return False, off_message(name)
        try:
            if spec.side_effect == "external":
                result: tuple[bool, Any] = (True, gate.request(spec, args))
            else:
                result = (True, await self._call(spec, args))
        except Exception as exc:  # noqa: BLE001 - tool errors become text for the model
            result = (False, f"Tool {name} failed: {exc}")
        shown = result[1] if isinstance(result[1], str) else str(result[1])
        log.info(
            "%s %s %s%s",
            name,
            json.dumps(args, default=str, ensure_ascii=False)[:300],
            "ok" if result[0] else "error",
            "" if result[0] else f": {shown[:200]}",
        )
        if name != "confirm_action":
            from mcp_servers.dashboard.activity import log_call

            log_call(name, result[0], args)
        return result

    async def dispatch(self, name: str, args: dict[str, Any] | None) -> Any:
        return (await self.dispatch_ex(name, args))[1]


registry = ToolRegistry()


def tool(
    name: str,
    description: str,
    params_schema: dict[str, Any] | None = None,
    side_effect: SideEffect = "none",
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    schema = params_schema or {"type": "object", "properties": {}}

    def deco(fn: Callable[..., Any]) -> Callable[..., Any]:
        registry.register(ToolSpec(name, description, schema, side_effect, fn))
        return fn

    return deco


def load_tools() -> ToolRegistry:
    """Import every tool module so it registers itself."""
    import core.confirm  # noqa: F401
    import mcp_servers.dashboard.tools  # noqa: F401
    import mcp_servers.mac_ctl.tools  # noqa: F401
    import mcp_servers.media.tools  # noqa: F401
    import mcp_servers.memory.tools  # noqa: F401
    import mcp_servers.scheduler.tools  # noqa: F401
    import mcp_servers.world.tools  # noqa: F401

    return registry
