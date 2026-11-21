"""HTTP routes for the plug-in hub (/api/plugins) and its server lifecycle hook."""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastapi import APIRouter, Body, FastAPI, HTTPException

from core import mcp_config
from core.mcp_hub import hub as plugin_hub

router = APIRouter()


def _one(name: str) -> dict[str, Any]:
    return next(p for p in plugin_hub.plugins() if p["name"] == name)


def _bad(exc: mcp_config.ConfigError, missing: bool = False) -> HTTPException:
    return HTTPException(404 if missing else 422, str(exc))


@router.get("/api/plugins")
async def api_plugins() -> list[dict[str, Any]]:
    return plugin_hub.plugins()


@router.put("/api/plugins/{name}")
async def api_plugin_update(name: str, body: dict = Body(...)) -> dict[str, Any]:
    if name not in mcp_config.load_config()["mcpServers"]:
        raise HTTPException(404, f"There is no plug-in called {name}.")
    try:
        mcp_config.update_plugin(name, body)
    except mcp_config.ConfigError as exc:
        raise _bad(exc) from exc
    await plugin_hub.restart_server(name)
    return _one(name)


@router.post("/api/plugins")
async def api_plugin_add(body: dict = Body(...)) -> dict[str, Any]:
    try:
        name, _spec = mcp_config.add_plugin(body)
    except mcp_config.ConfigError as exc:
        raise _bad(exc) from exc
    return _one(name)


@router.delete("/api/plugins/{name}")
async def api_plugin_delete(name: str) -> dict[str, Any]:
    if name not in mcp_config.load_config()["mcpServers"]:
        raise HTTPException(404, f"There is no plug-in called {name}.")
    try:
        mcp_config.remove_plugin(name)
    except mcp_config.ConfigError as exc:
        raise _bad(exc) from exc
    await plugin_hub.stop_server(name)
    plugin_hub.states.pop(name, None)
    return {"ok": True}


def install(app: FastAPI) -> None:
    """Mount the routes and run the hub for the life of the server (start in the background, stop on shutdown)."""
    app.include_router(router)
    prev = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a: FastAPI):
        starter = asyncio.create_task(plugin_hub.start())
        try:
            async with prev(a):
                yield
        finally:
            starter.cancel()
            with contextlib.suppress(BaseException):
                await starter
            await plugin_hub.stop()

    app.router.lifespan_context = lifespan
