"""CYNOX local server: browser (mic/speaker) <-> voice provider."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from core.env import env
from datetime import datetime

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from starlette.types import Scope

from core import protocol, settings
from core.hub import hub
from core.stats import stats
from voice.base import VoiceProvider

ROOT = Path(__file__).resolve().parent.parent
UI_DIR = ROOT / "ui"
HOST, PORT = "127.0.0.1", 8765

load_dotenv(ROOT / ".env")
log = logging.getLogger("friday")
slog = logging.getLogger("session")
LOG_FORMAT = "%(asctime)s  %(levelname)s  %(name)s  %(message)s"


def setup_logging() -> None:
    import sys

    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt="%H:%M:%S", stream=sys.stdout, force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def make_provider() -> VoiceProvider:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    voice = settings.load_settings().get("voice") or (env("VOICE") or "").strip() or "Kore"
    if key:
        from voice.gemini_live import GeminiLiveProvider

        return GeminiLiveProvider(api_key=key, voice=voice)
    from voice.mock import MockProvider

    return MockProvider(voice=voice)


class NoCacheStatic(StaticFiles):
    async def get_response(self, path: str, scope: Scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-store"
        return resp


app = FastAPI(title="CYNOX")


@app.get("/api/today")
async def api_today() -> dict:
    from core.today import today

    return await today()


@app.post("/api/permissions/{kind}")
async def api_permission(kind: str) -> dict:
    if kind not in ("events", "reminders"):
        raise HTTPException(404, "unknown permission kind")
    from mcp_servers.dashboard import calendar

    return {"status": await asyncio.to_thread(calendar.request_access, kind)}


@app.get("/api/settings")
async def api_get_settings() -> dict:
    return settings.public(settings.load_settings())


@app.put("/api/settings")
async def api_put_settings(body: dict = Body(...)) -> dict:
    # location and briefing bookkeeping are not editable through this endpoint
    body = {k: v for k, v in body.items() if k not in settings.PRIVATE_KEYS}
    if isinstance(body.get("world"), dict):  # the geocoded home position is derived, not editable
        body["world"] = {k: v for k, v in body["world"].items() if k not in ("home_lat", "home_lon")}
    try:
        return settings.public(settings.save_settings(body))
    except settings.SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/stats")
async def api_stats() -> dict:
    return stats.snapshot()


def _now() -> datetime:
    return datetime.now().astimezone()


def briefing_due(s: dict, now: datetime) -> bool:
    if not s.get("briefing_autoplay"):
        return False
    if now.strftime("%H:%M") < s.get("briefing_earliest", "06:30"):
        return False
    return s.get("last_briefing_date") != now.date().isoformat()


@app.get("/api/briefing")
async def api_briefing() -> dict:
    return {"should_play": briefing_due(settings.load_settings(), _now())}


@app.post("/api/briefing/played")
async def api_briefing_played() -> dict:
    settings.save_settings({"last_briefing_date": _now().date().isoformat()})
    return {"ok": True}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    provider = make_provider()
    stats.session_started()
    slog.info("client connected (provider=%s voice=%s)", provider.name, provider.voice)
    pump: asyncio.Task | None = None

    async def pump_events() -> None:
        async for ev in provider.events():
            if isinstance(ev, (bytes, bytearray)):
                stats.first_audio()
                await ws.send_bytes(bytes(ev))
            else:
                if ev.get("type") == "transcript" and ev.get("final"):
                    (stats.user_final if ev.get("role") == "user" else stats.friday_final)(ev.get("text", ""))
                elif ev.get("type") == "interrupted":
                    stats.interrupted()
                await ws.send_text(json.dumps(ev))

    try:
        await provider.start()
        hub.add(ws, provider)
        await ws.send_text(json.dumps(protocol.ready(provider.name, provider.voice, settings.load_settings()["name"])))
        pump = asyncio.create_task(pump_events())
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                await provider.send_audio(msg["bytes"])
            elif msg.get("text") is not None:
                try:
                    data = json.loads(msg["text"])
                except json.JSONDecodeError:
                    continue
                kind = data.get("type")
                if kind == "text" and str(data.get("text", "")).strip():
                    await provider.send_text(str(data["text"]))
                elif kind == "interrupt":
                    await provider.interrupt()
                elif kind == "mic":
                    await provider.set_mic(bool(data.get("on")))
            if pump.done() and pump.exception():
                break
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.exception("ws error")
        with contextlib.suppress(Exception):
            await ws.send_text(json.dumps(protocol.error(str(exc))))
    finally:
        hub.remove(ws)
        slog.info("client disconnected")
        await provider.close()
        if pump:
            pump.cancel()
            with contextlib.suppress(BaseException):
                await pump


# memory + scheduler routes and the scheduler task (before the static mount, which catches everything)
from mcp_servers.memory.api import router as memory_router  # noqa: E402
from mcp_servers.scheduler.api import router as schedule_router  # noqa: E402
from mcp_servers.scheduler.engine import scheduler  # noqa: E402

app.include_router(memory_router)
app.include_router(schedule_router)

from mcp_servers.world.api import register_jobs as register_world_jobs  # noqa: E402
from mcp_servers.world.api import router as world_router  # noqa: E402

app.include_router(world_router)
register_world_jobs(scheduler)

_prev_lifespan = app.router.lifespan_context


@contextlib.asynccontextmanager
async def _scheduler_lifespan(a: FastAPI):
    scheduler.start()
    try:
        async with _prev_lifespan(a):
            yield
    finally:
        await scheduler.stop()


app.router.lifespan_context = _scheduler_lifespan

# MCP plug-in hub: /api/plugins routes + launch/stop of configured MCP servers
from core.plugins_api import install as install_plugins  # noqa: E402

install_plugins(app)

UI_DIR.mkdir(exist_ok=True)
app.mount("/", NoCacheStatic(directory=str(UI_DIR), html=True), name="ui")


def main() -> None:
    import uvicorn

    setup_logging()
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", access_log=False)  # polling would flood the Activity log


if __name__ == "__main__":
    main()
