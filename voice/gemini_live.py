"""Gemini Live native-audio provider."""
from __future__ import annotations

import asyncio
import time
import logging
import os
import re
from collections.abc import AsyncIterator
from typing import Any

from google import genai
from google.genai import types

from core import protocol
from core.env import env
from core import settings as settings_mod
from core.persona import system_prompt
from core.stats import stats
from core.tools import load_tools, registry
from voice.base import Out, VoiceProvider

log = logging.getLogger("session")

# Gemini Live is served under v1beta. google-genai 3.x defaults to v1, where the Live
# websocket URL does not exist and the server answers HTTP 404.
LIVE_API_VERSION = "v1beta"

# Live models are not returned by models.list() for AI Studio keys, so CYNOX keeps a short
# ordered list of known ones and moves to the next if one is gone (404) or out of quota.
# Order matters: Cyno measured gemini-3.1-flash-live-preview speaking 6/6 answers fully, while the 2.5
# native-audio model and 3.8-live dropped the audio on about half. Known models go first, in this order.
KNOWN_LIVE_MODELS = [
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-preview-09-2025",
]
FALLBACK_MODEL = KNOWN_LIVE_MODELS[0]


def make_client(api_key: str) -> genai.Client:
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version=LIVE_API_VERSION))


def classify_error(exc: BaseException, connected: bool = False) -> str:
    """'not_found', 'quota', 'auth', 'unusable', 'dropped' or 'other', from a Live connect/receive failure.

    `connected` is True when the failure arrived after the session was established (inside the receive loop).
    A 1008 / "entity not found" at that point is a transient drop, not proof the model is gone.
    """
    text = f"{type(exc).__name__} {exc}".lower()
    if is_language_code_error(exc):
        return "other"  # handled by the language_code retry in _run
    if "1007" in text or "must be specified" in text or "invalid argument" in text:
        return "unusable"  # the model rejects CYNOX's setup (e.g. extended-thinking models need a thinking level)
    if connected and ("1008" in text or "not found" in text or "http 404" in text):
        return "dropped"
    if "http 404" in text or "not found" in text or "is not supported" in text:
        return "not_found"
    if "quota" in text or "resource_exhausted" in text or "rate limit" in text or "http 429" in text:
        return "quota"
    if "api key not valid" in text or "api_key_invalid" in text or "http 401" in text or "http 403" in text or "permission" in text:
        return "auth"
    return "other"


def friendly_error(kind: str, model: str, exc: BaseException) -> str:
    return {
        "not_found": f"Gemini doesn't offer the model {model} any more. Pick another under CYNOX Control → Voice → Model.",
        "unusable": f"The model {model} needs settings Cynox doesn't support. Pick another under CYNOX Control → Voice → Model.",
        "quota": "Gemini's free-tier limit for this key is used up for now. It resets later, or use a key from a different Google project.",
        "auth": "Gemini didn't accept the API key. Check it under CYNOX Control → Voice.",
        "dropped": "The connection to Gemini keeps dropping. Still trying to reconnect.",
    }.get(kind, f"Gemini connection problem: {exc}")
REPLAY_MAX_AGE_S = 60.0  # an unanswered typed question is re-sent after a reconnect only if it is this fresh
LOST_VOICE_MSG = "Sorry, I lost the connection for a second — could you say that again?"
THINK_DELAY = 0.9  # seconds of silence after user transcription before showing "thinking"


def _model_sort_key(name: str) -> tuple[float, int, int, int]:
    """Newest-first ordering: version (2.5), then date suffix (MM-YYYY), 'latest' alias last."""
    v = re.search(r"(\d+)\.(\d+)", name)
    version = float(f"{v.group(1)}.{v.group(2)}") if v else 0.0
    d = re.search(r"-(\d{2})-(\d{4})(?:\D|$)", name)
    month, year = (int(d.group(1)), int(d.group(2))) if d else (0, 0)
    return (version, year, month, 0 if "latest" in name else 1)


def pick_native_audio_model(names: list[str]) -> str | None:
    cands = [n.removeprefix("models/") for n in names if "native-audio" in n or "-live" in n]
    return max(cands, key=_model_sort_key) if cands else None


# Remembered for the life of the server so each new conversation starts on a model that works:
# the last model that connected, models that are gone (404) and models out of quota (for a while).
_good_model: str | None = None
_bad_until: dict[str, float] = {}
_listed: tuple[float, list[str]] | None = None
QUOTA_BACKOFF_S = 15 * 60


def mark_model(model: str, kind: str) -> None:
    global _good_model
    if kind == "ok":
        _good_model = model
        _bad_until.pop(model, None)
    elif kind in ("not_found", "unusable"):
        _bad_until[model] = float("inf")
    elif kind == "quota":
        _bad_until[model] = time.monotonic() + QUOTA_BACKOFF_S
    if kind != "ok" and _good_model == model:
        _good_model = None


def model_usable(model: str) -> bool:
    return _bad_until.get(model, 0.0) <= time.monotonic()


def auto_candidates(listed: list[str]) -> list[str]:
    """Known-good Live models first (in order), then other listed ones newest-first, skipping any marked bad."""
    found = sorted({n.removeprefix("models/") for n in listed
                    if ("native-audio" in n or "-live" in n) and "thinking" not in n},  # thinking variants need extra setup
                   key=_model_sort_key, reverse=True)
    return [m for m in dict.fromkeys([*KNOWN_LIVE_MODELS, *found]) if model_usable(m)] or [FALLBACK_MODEL]


async def resolve_model(client: genai.Client) -> str:
    global _listed
    env = os.environ.get("GEMINI_LIVE_MODEL", "").strip()
    if env:
        return env
    if _good_model and model_usable(_good_model):
        return _good_model
    if _listed and time.monotonic() - _listed[0] < 600:
        return auto_candidates(_listed[1])[0]
    try:
        names: list[str] = []
        async for m in await client.aio.models.list():
            actions = m.supported_actions or []
            if m.name and (not actions or "bidiGenerateContent" in actions):
                names.append(m.name)
        _listed = (time.monotonic(), names)
        return auto_candidates(names)[0]
    except Exception as exc:  # noqa: BLE001
        log.warning("model listing failed (%s); using fallback", exc)
    return auto_candidates([])[0]


def _adaptation_phrases(st: dict[str, Any]) -> list[str]:
    """Words the speech recogniser should expect (verified accepted by the Live API on AI Studio keys)."""
    out = ["Cynox", "Hey Cynox", "Sainox", "Cyno", "SDGP"]
    for k in ("name", "nickname"):
        v = (st.get(k) or "").strip()
        if v:
            out.append(v)
    return list(dict.fromkeys(out))


def is_language_code_error(exc: BaseException) -> bool:
    t = str(exc).lower()
    return "language" in t and ("not supported" in t or "invalid" in t or "unsupported" in t)


class GeminiLiveProvider(VoiceProvider):
    name = "gemini"

    def __init__(self, api_key: str, voice: str | None = None, model: str | None = None) -> None:
        st = settings_mod.load_settings()
        self.voice = voice or st.get("voice") or env("VOICE") or "Kore"
        if model is None and st.get("model") not in (None, "", "auto"):
            model = st["model"]
        self.model = model
        self._pinned = model is not None  # chosen by the user: report problems instead of switching models
        self._tried: set[str] = set()
        self._no_speech_lang = False  # set after the API rejects speech_config.language_code
        self._pending_texts: list[str] = []
        # Last typed turn the model hasn't started answering: {"text", "ts", "conn", "replayed"}.
        self._unanswered: dict[str, Any] | None = None
        self._conn_id = 0
        self._voice_pending = False  # user finished speaking (transcription seen) and no answer has started
        self._apology_due = False
        self._drops = 0  # consecutive mid-session drops on the current model
        self.client = make_client(api_key)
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
        speech = types.SpeechConfig(
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))
        )
        if st.get("english_only", True) and not self._no_speech_lang:
            speech.language_code = "en-US"
        return types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            speech_config=speech,
            system_instruction=system_prompt(st),
            input_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=list(st.get("languages") or ["en-US"]),
                adaptation_phrases=_adaptation_phrases(st),
            ),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    silence_duration_ms=int(st.get("end_silence_ms", 700))
                )
            ),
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

    def _answer_started(self) -> None:
        self._unanswered = None
        self._voice_pending = False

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

    async def _flush_pending(self) -> None:
        pending, self._pending_texts = self._pending_texts, []
        for text in pending:  # already shown to the user when it was queued
            try:
                await self._session.send_realtime_input(text=text)
                if self._unanswered and self._unanswered["text"] == text:
                    self._unanswered["conn"] = self._conn_id
            except Exception as exc:  # noqa: BLE001
                self._emit(protocol.error(f"send failed: {exc}"))

    async def _replay_unanswered(self) -> None:
        """Re-send the last typed question once if a previous session dropped before the model answered it."""
        u = self._unanswered
        if not u or u["replayed"] or u["conn"] is None or u["conn"] == self._conn_id:
            return
        u["replayed"] = True
        if time.monotonic() - u["ts"] > REPLAY_MAX_AGE_S:
            self._unanswered = None
            return
        log.info("replaying unanswered text turn after reconnect")
        try:
            await self._session.send_realtime_input(text=u["text"])
            self._set_state("thinking")
        except Exception as exc:  # noqa: BLE001
            log.debug("replay failed: %s", exc)

    async def send_text(self, text: str) -> None:
        s = self._session
        self._voice_pending = False
        self._unanswered = {"text": text, "ts": time.monotonic(), "conn": None, "replayed": False}
        if s is None:
            # Still connecting (or switching model): hold it and send as soon as the session is up.
            if len(self._pending_texts) < 5:
                self._pending_texts.append(text)
            self._emit(protocol.transcript("user", text, True))
            self._set_state("thinking")
            return
        self._dropping = False
        self._user_text = ""
        self._emit(protocol.transcript("user", text, True))
        stats.user_speech()
        self._set_state("thinking")
        try:
            await s.send_realtime_input(text=text)
            self._unanswered["conn"] = self._conn_id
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
            connected = False
            try:
                async with self.client.aio.live.connect(model=self.model, config=self.build_config()) as session:
                    log.info("connected (resume=%s)", bool(self._handle))
                    connected = True
                    self._conn_id += 1
                    self._session = session
                    await self._flush_pending()
                    await self._replay_unanswered()
                    if self._apology_due:
                        self._apology_due = False
                        self._emit(protocol.error(LOST_VOICE_MSG))
                    while not self._closed:
                        n = 0
                        async for msg in session.receive():
                            n += 1
                            if not got_message:
                                mark_model(self.model, "ok")
                            got_message = True
                            failures = 0
                            self._drops = 0
                            if await self._handle_message(session, msg):
                                raise _Reconnect
                        if n == 0:
                            break  # stream closed
            except asyncio.CancelledError:
                raise
            except _Reconnect:
                log.info("GoAway received: reconnecting with resumption handle")
                # A resumed session keeps the conversation, including a question still being answered,
                # so replaying it would get a second answer.
                if self._unanswered:
                    self._unanswered["replayed"] = True
            except Exception as exc:  # noqa: BLE001
                if self._closed:
                    break
                failures += 1
                kind = classify_error(exc, connected=connected)
                if not self._no_speech_lang and not got_message and is_language_code_error(exc):
                    log.warning("speech language_code rejected by %s (%s); retrying without it", self.model, exc)
                    self._no_speech_lang = True
                    failures = 0
                    continue
                log.warning("live session error (%s) on %s: %s", kind, self.model, exc)
                if kind in ("not_found", "quota", "unusable"):
                    mark_model(self.model, kind)
                if kind == "dropped":
                    # Never mark the model bad; only move off it (for this session) if it drops twice in a row.
                    self._drops += 1
                    if self._drops >= 2 and not self._pinned:
                        self._tried.add(self.model)
                        nxt = next((m for m in auto_candidates(_listed[1] if _listed else []) if m not in self._tried), None)
                        if nxt:
                            log.info("repeated drops on %s: switching to %s for this session", self.model, nxt)
                            self.model, self._handle, failures, self._drops = nxt, None, 0, 0
                            continue
                if kind in ("not_found", "quota", "unusable") and not self._pinned and not got_message:
                    self._tried.add(self.model)
                    nxt = next((m for m in auto_candidates(_listed[1] if _listed else []) if m not in self._tried), None)
                    if nxt:
                        log.info("switching model %s -> %s", self.model, nxt)
                        self.model, self._handle, failures = nxt, None, 0
                        continue
                if failures in ((5,) if kind == "dropped" else (1, 5)):
                    self._emit(protocol.error(friendly_error(kind, self.model, exc)))
            finally:
                self._session = None
                if self._voice_pending and not self._closed:
                    # Audio can't be replayed: apologise once the connection is back.
                    self._voice_pending = False
                    self._apology_due = True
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
            self._answer_started()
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
            self._voice_pending = True
            self._unanswered = None  # a newer (spoken) turn supersedes the typed one
            stats.user_speech()
            self._emit(protocol.transcript("user", self._user_text, False))
            self._set_state("listening")
            self._schedule_think()

        if sc.model_turn and sc.model_turn.parts:
            for part in sc.model_turn.parts:
                data = part.inline_data.data if part.inline_data else None
                if data:
                    self._answer_started()
                if data and not self._dropping:
                    self._cancel_think()
                    self._finalize_user()
                    self._set_state("speaking")
                    self._emit(data)

        if sc.output_transcription and sc.output_transcription.text:
            self._answer_started()
        if sc.output_transcription and sc.output_transcription.text and not self._dropping:
            self._cancel_think()
            self._finalize_user()
            self._friday_text += sc.output_transcription.text
            self._emit(protocol.transcript("friday", self._friday_text, False))

        if sc.turn_complete:
            self._answer_started()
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
