"""Gemini Live native-audio provider."""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import AsyncIterator
from typing import Any

from google import genai
from google.genai import types

from core import protocol
from core import settings as settings_mod
from core.persona import system_prompt
from core.stats import stats
from core.tools import load_tools, registry
from voice.base import Out, VoiceProvider

log = logging.getLogger("session")

FALLBACK_MODEL = "gemini-2.5-flash-native-audio-preview-09-2025"
THINK_DELAY = 0.9  # seconds of silence after user transcription before showing "thinking"


def _model_sort_key(name: str) -> tuple[float, int, int, int]:
    """Newest-first ordering: version (2.5), then date suffix (MM-YYYY), 'latest' alias last."""
    v = re.search(r"(\d+)\.(\d+)", name)
    version = float(f"{v.group(1)}.{v.group(2)}") if v else 0.0
    d = re.search(r"-(\d{2})-(\d{4})(?:\D|$)", name)
    month, year = (int(d.group(1)), int(d.group(2))) if d else (0, 0)
    return (version, year, month, 0 if "latest" in name else 1)


def pick_native_audio_model(names: list[str]) -> str | None:
    cands = [n.removeprefix("models/") for n in names if "native-audio" in n]
    return max(cands, key=_model_sort_key) if cands else None


async def resolve_model(client: genai.Client) -> str:
    env = os.environ.get("GEMINI_LIVE_MODEL", "").strip()
    if env:
        return env
    try:
        names: list[str] = []
        async for m in await client.aio.models.list():
            actions = m.supported_actions or []
            if m.name and (not actions or "bidiGenerateContent" in actions):
                names.append(m.name)
        picked = pick_native_audio_model(names)
        if picked:
            return picked
    except Exception as exc:  # noqa: BLE001
        log.warning("model listing failed (%s); using fallback", exc)
    return FALLBACK_MODEL


class GeminiLiveProvider(VoiceProvider):
    name = "gemini"

    def __init__(self, api_key: str, voice: str | None = None, model: str | None = None) -> None:
        st = settings_mod.load_settings()
        self.voice = voice or st.get("voice") or os.environ.get("FRIDAY_VOICE") or "Kore"
        if model is None and st.get("model") not in (None, "", "auto"):
            model = st["model"]
        self.model = model
        self.client = genai.Client(api_key=api_key)
        self._q: asyncio.Queue[Out | None] = asyncio.Queue()
        self._session: Any = None
        self._handle: str | None = None
        self._runner: asyncio.Task | None = None
        self._closed = False
        self._user_text = ""
        self._friday_text = ""
        self._state = "idle"
        self._dropping = False  # after a local interrupt, drop audio until the server catches up
        self._think_handle: asyncio.TimerHandle | None = None
        self._tool_tasks: set[asyncio.Task] = set()

    # ---- config -------------------------------------------------------
    def build_config(self) -> types.LiveConnectConfig:
        load_tools()
        st = settings_mod.load_settings()
        tools = [types.Tool(function_declarations=registry.declarations(st))]
        if st["tools"].get("search", True):
            tools.append(types.Tool(google_search=types.GoogleSearch()))
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice)
                )
            ),
            system_instruction=system_prompt(st),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
            session_resumption=types.SessionResumptionConfig(handle=self._handle),
            tools=tools,
        )

    # ---- helpers ------------------------------------------------------
    def _emit(self, ev: Out) -> None:
        self._q.put_nowait(ev)

    def _set_state(self, st: str) -> None:
        if st != self._state:
            self._state = st
            self._emit(protocol.state(st))  # type: ignore[arg-type]

    def _cancel_think(self) -> None:
        if self._think_handle:
            self._think_handle.cancel()
            self._think_handle = None

    def _schedule_think(self) -> None:
        self._cancel_think()
        loop = asyncio.get_running_loop()
        self._think_handle = loop.call_later(THINK_DELAY, self._to_thinking)

    def _to_thinking(self) -> None:
        if self._state == "listening":
            self._finalize_user()
            self._set_state("thinking")

    def _finalize_user(self) -> None:
        if self._user_text:
            self._emit(protocol.transcript("user", self._user_text, True))
            self._user_text = ""

    def _finalize_friday(self) -> None:
        if self._friday_text:
            self._emit(protocol.transcript("friday", self._friday_text, True))
            self._friday_text = ""

    # ---- VoiceProvider ------------------------------------------------
    async def start(self) -> None:
        from core.mcp_hub import hub as plugin_hub

        await plugin_hub.wait_started()  # a session opened right at boot should still see plug-in tools
        if not self.model:
            self.model = await resolve_model(self.client)
        log.info("connecting: model=%s voice=%s", self.model, self.voice)
        self._runner = asyncio.create_task(self._run())

    async def send_audio(self, pcm16_16k: bytes) -> None:
        s = self._session
        if s is None:
            return
        try:
            await s.send_realtime_input(
                audio=types.Blob(data=pcm16_16k, mime_type=f"audio/pcm;rate={protocol.INPUT_SAMPLE_RATE}")
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("send_audio failed: %s", exc)

    async def send_text(self, text: str) -> None:
        s = self._session
        if s is None:
            self._emit(protocol.error("Not connected to Gemini yet."))
            return
        self._dropping = False
        self._user_text = ""
        self._emit(protocol.transcript("user", text, True))
        stats.user_speech()
        self._set_state("thinking")
        try:
            await s.send_realtime_input(text=text)
        except Exception as exc:  # noqa: BLE001
            self._emit(protocol.error(f"send failed: {exc}"))

    async def interrupt(self) -> None:
        # Live API has no cancel call; stop playback locally and drop stale audio.
        self._dropping = True
        self._cancel_think()
        self._friday_text = ""
        self._emit(protocol.interrupted())
        self._set_state("listening")

    async def events(self) -> AsyncIterator[Out]:
        while True:
            ev = await self._q.get()
            if ev is None:
                return
            yield ev

    async def close(self) -> None:
        self._closed = True
        log.info("session closed")
        self._cancel_think()
        for t in [self._runner, *self._tool_tasks]:
            if t and not t.done():
                t.cancel()
        self._q.put_nowait(None)

    # ---- session loop -------------------------------------------------
    async def _run(self) -> None:
        failures = 0
        while not self._closed:
            got_message = False
            try:
                async with self.client.aio.live.connect(model=self.model, config=self.build_config()) as session:
                    log.info("connected (resume=%s)", bool(self._handle))
                    self._session = session
                    while not self._closed:
                        n = 0
                        async for msg in session.receive():
                            n += 1
                            got_message = True
                            failures = 0
                            if await self._handle_message(session, msg):
                                raise _Reconnect
                        if n == 0:
                            break  # stream closed
            except asyncio.CancelledError:
                raise
            except _Reconnect:
                log.info("GoAway received: reconnecting with resumption handle")
            except Exception as exc:  # noqa: BLE001
                if self._closed:
                    break
                failures += 1
                log.warning("live session error: %s", exc)
                if failures in (1, 5):
                    self._emit(protocol.error(f"Gemini connection problem: {exc}"))
            finally:
                self._session = None
            if self._closed:
                break
            self._set_state("idle")
            if got_message:
                await asyncio.sleep(0.2)
            else:
                await asyncio.sleep(min(10.0, 0.5 * 2**failures))

    async def _handle_message(self, session: Any, msg: types.LiveServerMessage) -> bool:
        """Returns True if the session should be re-established (GoAway)."""
        upd = msg.session_resumption_update
        if upd and upd.resumable and upd.new_handle:
            self._handle = upd.new_handle
        if msg.go_away is not None:
            return True

        if msg.tool_call and msg.tool_call.function_calls:
            self._cancel_think()
            self._finalize_user()
            self._set_state("thinking")
            t = asyncio.create_task(self._run_tools(session, msg.tool_call.function_calls))
            self._tool_tasks.add(t)
            t.add_done_callback(self._tool_tasks.discard)

        sc = msg.server_content
        if sc is None:
            return False

        if sc.interrupted:
            self._dropping = False
            self._friday_text = ""
            self._emit(protocol.interrupted())
            self._set_state("listening")

        if sc.input_transcription and sc.input_transcription.text:
            if self._dropping:
                self._dropping = False
            self._user_text += sc.input_transcription.text
            stats.user_speech()
            self._emit(protocol.transcript("user", self._user_text, False))
            self._set_state("listening")
            self._schedule_think()

        if sc.model_turn and sc.model_turn.parts:
            for part in sc.model_turn.parts:
                data = part.inline_data.data if part.inline_data else None
                if data and not self._dropping:
                    self._cancel_think()
                    self._finalize_user()
                    self._set_state("speaking")
                    self._emit(data)

        if sc.output_transcription and sc.output_transcription.text and not self._dropping:
            self._cancel_think()
            self._finalize_user()
            self._friday_text += sc.output_transcription.text
            self._emit(protocol.transcript("friday", self._friday_text, False))

        if sc.turn_complete:
            self._cancel_think()
            self._dropping = False
            self._finalize_user()
            self._finalize_friday()
            self._set_state("idle")
        return False

    async def _run_tools(self, session: Any, calls: list[types.FunctionCall]) -> None:
        async def one(fc: types.FunctionCall) -> types.FunctionResponse:
            call_id = fc.id or fc.name or ""
            args = dict(fc.args or {})
            self._emit(protocol.tool(call_id, fc.name or "", args, "running"))
            ok, result = await registry.dispatch_ex(fc.name or "", args)
            text = result if isinstance(result, str) else str(result)
            self._emit(protocol.tool(call_id, fc.name or "", args, "done" if ok else "error", text))
            response = result if isinstance(result, dict) else {"result" if ok else "error": text}
            return types.FunctionResponse(id=fc.id, name=fc.name, response=response)

        responses = await asyncio.gather(*(one(fc) for fc in calls))
        try:
            await session.send_tool_response(function_responses=list(responses))
        except Exception as exc:  # noqa: BLE001
            self._emit(protocol.error(f"tool response failed: {exc}"))


class _Reconnect(Exception):
    pass
