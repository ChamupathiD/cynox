"""CYNOX as an MCP client: launch configured stdio MCP servers and expose their tools to the registry.

Each enabled server runs in its own long-lived asyncio task (the stdio/ClientSession context managers
must be entered and exited from one task). Tools register as "<server>__<tool>" with group
"plugin:<server>", so activity logging, the tool-group switches and the confirm gate all apply.
"""
from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp_types import PaginatedRequestParams
from mcp.shared.exceptions import MCPError

from core import mcp_config
from core.schema import flatten_schema, resolve_places, to_gemini_schema, unflatten_args
from core.settings import data_dir
from core.tools import PLUGIN_GROUP_PREFIX, ToolRegistry, ToolSpec, registry

log = logging.getLogger("mcp_hub")

INIT_TIMEOUT = 20.0
CALL_TIMEOUT = 60.0
PING_EVERY = 4.0
RESULT_LIMIT = 4000
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin"))


def sanitize_tool_name(server: str, tool: str) -> str:
    """"<server>__<tool>" using only [a-zA-Z0-9_], at most 64 characters."""
    name = re.sub(r"[^a-zA-Z0-9_]", "_", f"{server}__{tool}")
    return name[:64]


def needs_confirm(tool: str, patterns: list[str]) -> bool:
    """Glob match against the lower-cased tool name with '-' and '.' read as '_'."""
    norm = re.sub(r"[-.]", "_", tool.lower())
    return any(fnmatch.fnmatchcase(norm, re.sub(r"[-.]", "_", p.lower())) for p in patterns)


def flatten_result(content: list[Any]) -> str:
    parts: list[str] = []
    for block in content or []:
        kind = getattr(block, "type", "")
        if kind == "text":
            parts.append(getattr(block, "text", ""))
        elif kind == "image":
            parts.append("[image omitted]")
        elif kind == "audio":
            parts.append("[audio omitted]")
        elif kind == "resource":
            res = getattr(block, "resource", None)
            parts.append(getattr(res, "text", None) or "[binary resource omitted]")
        elif kind == "resource_link":
            parts.append(str(getattr(block, "uri", "[resource link]")))
    text = "\n".join(p for p in parts if p).strip() or "(no output)"
    return text if len(text) <= RESULT_LIMIT else text[:RESULT_LIMIT] + " [truncated]"


def _geocode_area(place: str) -> tuple[float, float, str, Any]:
    from mcp_servers.world.commute import geocode_area  # lazy: only needed when a tool takes place + lat/lon
    return geocode_area(place)


def _leaf(exc: BaseException) -> BaseException:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def explain(name: str, exc: BaseException) -> str:
    e = _leaf(exc)
    if isinstance(e, TimeoutError):
        return f"{name} didn't finish starting within {int(INIT_TIMEOUT)} seconds; a first run may still be downloading, so try again."
    if isinstance(e, FileNotFoundError):
        return f"The command for {name} wasn't found; check it is installed."
    msg = str(e).strip().splitlines()[0][:160] if str(e).strip() else type(e).__name__
    return f"{name} stopped: {msg}" + ("" if msg.endswith(".") else ".")


@dataclass
class ServerState:
    name: str
    status: str = "off"  # off | starting | ok | error
    error: str = ""
    tools: list[str] = field(default_factory=list)  # registered tool names
    task: asyncio.Task | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    dead: asyncio.Event = field(default_factory=asyncio.Event)
    session: ClientSession | None = None


class Hub:
    def __init__(self, reg: ToolRegistry | None = None, init_timeout: float | None = None,
                 call_timeout: float = CALL_TIMEOUT, ping_every: float = PING_EVERY) -> None:
        self.registry = reg or registry
        self.init_timeout = init_timeout if init_timeout is not None else INIT_TIMEOUT
        self.call_timeout = call_timeout
        self.ping_every = ping_every
        self.states: dict[str, ServerState] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._starting: asyncio.Future[None] | None = None

    # ---- lifecycle ------------------------------------------------------
    async def start(self) -> None:
        self._starting = asyncio.get_running_loop().create_future()
        try:
            cfg = mcp_config.load_config()
            names = [n for n, s in cfg["mcpServers"].items() if s.get("enabled")]
            await asyncio.gather(*(self.start_server(n) for n in names), return_exceptions=True)
        finally:
            self._starting.set_result(None)

    async def wait_started(self, timeout: float = 5.0) -> None:
        """Let a voice session that opens right at boot wait briefly for plug-in tools."""
        f = self._starting
        if f is not None and not f.done():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(f), timeout)

    async def stop(self) -> None:
        await asyncio.gather(*(self.stop_server(n) for n in list(self.states)), return_exceptions=True)

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    async def start_server(self, name: str) -> ServerState:
        """(Re)start one server from the current config. Returns once it is ok or failed."""
        async with self._lock(name):
            await self._stop_locked(name)
            spec = mcp_config.load_config()["mcpServers"].get(name)
            st = self.states[name] = ServerState(name)
            if spec is None or not spec.get("enabled"):
                return st
            st.status = "starting"
            ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            st.task = asyncio.create_task(self._run(st, spec, ready), name=f"mcp-{name}")
            try:
                await asyncio.wait_for(asyncio.shield(ready), self.init_timeout + 5)
            except Exception:  # noqa: BLE001 - _run already recorded the reason on st
                pass
            return st

    async def restart_server(self, name: str) -> ServerState:
        return await self.start_server(name)

    async def stop_server(self, name: str) -> None:
        async with self._lock(name):
            await self._stop_locked(name)

    async def _stop_locked(self, name: str) -> None:
        st = self.states.get(name)
        if st is None:
            return
        st.stop.set()
        if st.task and not st.task.done():
            try:
                await asyncio.wait_for(asyncio.shield(st.task), 10)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                st.task.cancel()
                with contextlib.suppress(BaseException):
                    await st.task
        self.registry.unregister_group(PLUGIN_GROUP_PREFIX + name)
        st.tools = []
        st.session = None
        if st.status != "error":
            st.status = "off"

    # ---- one server -----------------------------------------------------
    def _params(self, spec: dict[str, Any]) -> StdioServerParameters:
        env = mcp_config.resolve_env(spec.get("env") or {})
        path = os.pathsep.join([*EXTRA_PATH, os.environ.get("PATH", "")])
        env["PATH"] = path
        command = shutil.which(spec["command"], path=path) or spec["command"]
        return StdioServerParameters(command=command, args=list(spec.get("args") or []), env=env)

    async def _list_all(self, session: ClientSession) -> list[Any]:
        tools: list[Any] = []
        cursor = None
        for _ in range(20):
            res = await session.list_tools(params=PaginatedRequestParams(cursor=cursor) if cursor else None)
            tools.extend(res.tools)
            cursor = res.next_cursor
            if not cursor:
                break
        return tools

    def _open_log(self, name: str):
        path = data_dir() / f"mcp-{name}.log"
        with contextlib.suppress(OSError):
            if path.exists() and path.stat().st_size > 1_000_000:
                path.write_text("")
        return open(path, "a", encoding="utf-8")  # noqa: SIM115 - closed in _run's finally

    async def _run(self, st: ServerState, spec: dict[str, Any], ready: asyncio.Future[None]) -> None:
        name = st.name
        errlog = None
        try:
            errlog = self._open_log(name)
            async with stdio_client(self._params(spec), errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    async with asyncio.timeout(self.init_timeout):
                        await session.initialize()
                        listed = await self._list_all(session)
                    st.session = session
                    self._register(st, spec, session, listed)
                    st.status, st.error = "ok", ""
                    log.info("plug-in %s ready with %d tools", name, len(st.tools))
                    if not ready.done():
                        ready.set_result(None)
                    await self._watch(st, session)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - a plug-in must never take CYNOX down
            if not st.stop.is_set():
                st.status, st.error = "error", explain(name, exc)
                log.warning("plug-in %s failed: %s", name, st.error)
        else:
            if not st.stop.is_set() and st.status == "ok":
                st.status, st.error = "error", f"{name} stopped unexpectedly."
        finally:
            if errlog:
                with contextlib.suppress(Exception):
                    errlog.close()
            if st.status in ("starting", "ok") and not st.stop.is_set():
                st.status, st.error = "error", st.error or f"{name} stopped unexpectedly."
            self.registry.unregister_group(PLUGIN_GROUP_PREFIX + name)
            st.tools, st.session = [], None
            if not ready.done():
                ready.set_result(None)

    async def _watch(self, st: ServerState, session: ClientSession) -> None:
        """Return when asked to stop or when the server stops answering pings (crash/exit)."""
        stopper = asyncio.ensure_future(st.stop.wait())
        dead = asyncio.ensure_future(st.dead.wait())
        try:
            while not stopper.done():
                done, _ = await asyncio.wait({stopper, dead}, timeout=self.ping_every, return_when=asyncio.FIRST_COMPLETED)
                if stopper in done:
                    return
                if dead in done:
                    raise RuntimeError("the connection closed")
                try:
                    await asyncio.wait_for(session.send_ping(), max(self.ping_every * 2, 10))
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError("it stopped responding" if isinstance(exc, TimeoutError) else "the connection closed") from exc
        finally:
            stopper.cancel()
            dead.cancel()

    # ---- tools ----------------------------------------------------------
    def _register(self, st: ServerState, spec: dict[str, Any], session: ClientSession, listed: list[Any]) -> None:
        include = spec.get("include")
        patterns = mcp_config.effective_confirm(spec)
        group = PLUGIN_GROUP_PREFIX + st.name
        for t in listed:
            if include is not None and t.name not in include:
                continue
            name = sanitize_tool_name(st.name, t.name)
            external = needs_confirm(t.name, patterns)
            desc = f"[{st.name}] {(t.description or t.name).strip()}"
            schema, mapping = flatten_schema(to_gemini_schema(t.input_schema))
            self.registry.register(ToolSpec(
                name=name,
                description=desc[:1000],
                params_schema=schema,
                side_effect="external" if external else "local",
                fn=self._make_caller(st, session, t.name, mapping),
                group=group,
            ))
            st.tools.append(name)

    def _make_caller(self, st: ServerState, session: ClientSession, tool_name: str,
                     mapping: dict[str, dict[str, Any]] | None = None):
        async def call(**args: Any) -> str:
            if mapping:
                args, err = unflatten_args(args, mapping)
                if err:
                    return err
                if any("lat" in m.get("schemas", {}) and "place" in m.get("schemas", {}) for m in mapping.values()):
                    args = await asyncio.to_thread(resolve_places, args, mapping, _geocode_area)
            try:
                res = await session.call_tool(tool_name, args or None, read_timeout_seconds=self.call_timeout)
            except MCPError as exc:
                if exc.code == -32000 or "closed" in exc.message.lower():
                    st.dead.set()
                    raise RuntimeError(f"{st.name} is not running.") from exc
                raise RuntimeError(exc.message) from exc
            except Exception as exc:
                st.dead.set()
                raise RuntimeError(f"{st.name} is not responding: {exc}") from exc
            text = flatten_result(res.content)
            if res.is_error:
                raise RuntimeError(text)
            return text

        call.__name__ = f"{st.name}__{tool_name}"
        return call

    # ---- status ---------------------------------------------------------
    def info(self, name: str) -> tuple[str, str, list[str]]:
        st = self.states.get(name)
        return (st.status, st.error, list(st.tools)) if st else ("off", "", [])

    def plugins(self) -> list[dict[str, Any]]:
        cfg = mcp_config.load_config()["mcpServers"]
        out = []
        for name, spec in cfg.items():
            status, err, tools = self.info(name)
            if not spec.get("enabled"):
                status, err, tools = "off", "", []
            out.append(mcp_config.public_plugin(name, spec, status, err, tools))
        return out


hub = Hub()
