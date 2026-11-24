from core import settings
from voice.gemini_live import GeminiLiveProvider, pick_native_audio_model


def test_pick_newest_native_audio():
    names = [
        "models/gemini-2.5-flash",
        "models/gemini-2.5-flash-native-audio-preview-09-2025",
        "models/gemini-2.5-flash-native-audio-preview-12-2025",
        "models/gemini-3.0-flash-native-audio-preview-01-2026",
        "models/gemini-live-2.5-flash-preview",
    ]
    assert pick_native_audio_model(names) == "gemini-3.0-flash-native-audio-preview-01-2026"
    assert pick_native_audio_model(["models/gemini-2.5-flash"]) is None


def test_build_config(monkeypatch, tmp_path):
    monkeypatch.setenv("CYNOX_DATA_DIR", str(tmp_path))
    settings.save_settings({"voice": "Aoede"})
    p = GeminiLiveProvider(api_key="fake-key")
    cfg = p.build_config()
    assert p.voice == "Aoede"
    assert cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == "Aoede"
    assert cfg.input_audio_transcription is not None and cfg.output_audio_transcription is not None
    assert cfg.context_window_compression.sliding_window is not None
    assert cfg.session_resumption is not None
    assert any(t.google_search for t in cfg.tools)
    names = {d.name for t in cfg.tools if t.function_declarations for d in t.function_declarations}
    assert {"open_app", "confirm_action"} <= names
    assert "CYNOX" in cfg.system_instruction
    assert 'SAI-nox' in cfg.system_instruction and "I'm Cynox" in cfg.system_instruction
    assert "Sign ox" in cfg.system_instruction


def test_live_client_uses_v1beta():
    # google-genai 3.x defaults to v1, where the Live websocket 404s.
    from voice.gemini_live import make_client

    c = make_client("x" * 39)
    assert c._api_client._http_options.api_version == "v1beta"


def test_error_classification_and_messages():
    from voice.gemini_live import classify_error, friendly_error

    assert classify_error(Exception("server rejected WebSocket connection: HTTP 404")) == "not_found"
    assert classify_error(Exception("1011 None. You exceeded your current quota")) == "quota"
    assert classify_error(Exception("API key not valid. Please pass a valid API key.")) == "auth"
    assert classify_error(Exception("connection reset")) == "other"
    assert "free-tier limit" in friendly_error("quota", "m", Exception())
    assert "Voice → Model" in friendly_error("not_found", "old-model", Exception())


def test_auto_model_falls_back_on_404_and_quota(monkeypatch, tmp_path):
    import asyncio
    from voice import gemini_live as g

    p = g.GeminiLiveProvider("x" * 39)
    p.model = g.KNOWN_LIVE_MODELS[0]
    tried = []

    class FailingConnect:
        def __init__(self, model, config):
            tried.append(model)
            self.model = model

        async def __aenter__(self):
            if len(tried) >= 2:
                p._closed = True  # stop after the second attempt
            raise Exception("server rejected WebSocket connection: HTTP 404")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(p.client.aio.live, "connect", lambda model, config: FailingConnect(model, config))
    monkeypatch.setattr(p, "build_config", lambda: None)
    asyncio.run(asyncio.wait_for(p._run(), 5))
    assert tried == g.KNOWN_LIVE_MODELS[:2]


def test_model_memory_skips_bad_models(monkeypatch):
    from voice import gemini_live as g

    monkeypatch.setattr(g, "_good_model", None)
    monkeypatch.setattr(g, "_bad_until", {})
    listed = ["models/gemini-3.8-live", "models/gemini-2.5-flash"]
    assert g.auto_candidates(listed) == [*g.KNOWN_LIVE_MODELS, "gemini-3.8-live"]
    g.mark_model(g.KNOWN_LIVE_MODELS[0], "quota")
    assert g.auto_candidates(listed)[0] == g.KNOWN_LIVE_MODELS[1]
    g.mark_model("gemini-3.8-live", "quota")
    g.mark_model(g.KNOWN_LIVE_MODELS[1], "quota")
    assert g.auto_candidates(listed) == [g.FALLBACK_MODEL]
    g._bad_until.clear()
    g.mark_model(g.KNOWN_LIVE_MODELS[0], "ok")
    assert g._good_model == g.KNOWN_LIVE_MODELS[0]


def test_text_before_connect_is_queued_not_dropped():
    import asyncio
    from voice import gemini_live as g

    p = g.GeminiLiveProvider("x" * 39)
    asyncio.run(p.send_text("What's the time?"))
    assert p._pending_texts == ["What's the time?"]
    sent = []

    class S:
        async def send_realtime_input(self, text):
            sent.append(text)

    p._session = S()
    asyncio.run(p._flush_pending())
    assert sent == ["What's the time?"] and p._pending_texts == []


def test_build_config_language_and_silence(monkeypatch, tmp_path):
    from core import settings as sm
    from voice import gemini_live as g

    monkeypatch.setenv("CYNOX_DATA_DIR", str(tmp_path))
    cfg = g.GeminiLiveProvider("x" * 39).build_config()
    assert cfg.input_audio_transcription.language_codes == ["en-US"]
    phrases = cfg.input_audio_transcription.adaptation_phrases
    assert "Cynox" in phrases and "Hey Cynox" in phrases and "Sainox" in phrases and "Cyno" in phrases
    assert "Friday" not in phrases
    assert cfg.speech_config.language_code == "en-US"
    assert cfg.realtime_input_config.automatic_activity_detection.silence_duration_ms == 700
    sm.save_settings({"english_only": False, "languages": ["en-US", "si-LK"], "end_silence_ms": 1200})
    cfg = g.GeminiLiveProvider("x" * 39).build_config()
    assert cfg.speech_config.language_code is None
    assert cfg.input_audio_transcription.language_codes == ["en-US", "si-LK"]
    assert cfg.realtime_input_config.automatic_activity_detection.silence_duration_ms == 1200


def test_persona_english_line(monkeypatch, tmp_path):
    from core.persona import system_prompt
    from core.settings import DEFAULTS

    assert "Always reply in English" in system_prompt({**DEFAULTS, "english_only": True})
    assert "Always reply in English" not in system_prompt({**DEFAULTS, "english_only": False})


def test_settings_validation_languages_and_silence(monkeypatch, tmp_path):
    import pytest
    from core import settings as sm

    monkeypatch.setenv("CYNOX_DATA_DIR", str(tmp_path))
    assert sm.save_settings({"languages": ["en-GB"], "end_silence_ms": 900})["languages"] == ["en-GB"]
    for bad in ({"languages": []}, {"languages": ["english"]}, {"languages": ["en-US"] * 5}, {"languages": "en-US"},
                {"end_silence_ms": 100}, {"end_silence_ms": 5000}, {"end_silence_ms": True}, {"english_only": "yes"}):
        with pytest.raises(sm.SettingsError):
            sm.save_settings(bad)


def test_language_code_rejection_retries_once_without_it(monkeypatch, tmp_path):
    import asyncio
    from voice import gemini_live as g

    monkeypatch.setenv("CYNOX_DATA_DIR", str(tmp_path))
    p = g.GeminiLiveProvider("x" * 39, model=g.KNOWN_LIVE_MODELS[0])
    seen = []

    class Boom:
        async def __aenter__(self):
            if len(seen) >= 2:
                p._closed = True
            raise Exception("1007 Unsupported language code for this model")

        async def __aexit__(self, *a):
            return False

    def connect(model, config):
        seen.append(config.speech_config.language_code)
        return Boom()

    monkeypatch.setattr(p.client.aio.live, "connect", connect)
    asyncio.run(asyncio.wait_for(p._run(), 5))
    assert seen[0] == "en-US" and seen[1] is None


def test_models_that_reject_setup_are_skipped(monkeypatch):
    from voice import gemini_live as g

    monkeypatch.setattr(g, "_good_model", None)
    monkeypatch.setattr(g, "_bad_until", {})
    err = Exception("1007 None. Thinking level must be specified for this model.")
    assert g.classify_error(err) == "unusable"
    listed = ["models/gemini-3.8-live-extended-thinking", "models/gemini-3.8-live"]
    assert "gemini-3.8-live-extended-thinking" not in g.auto_candidates(listed)
    g.mark_model("gemini-3.8-live", "unusable")
    assert "gemini-3.8-live" not in g.auto_candidates(listed)


# ---- drop / replay handling -------------------------------------------------
def _msg(**kw):
    from google.genai import types
    return types.LiveServerMessage(**kw)


def _audio_msg():
    from google.genai import types
    return _msg(server_content=types.LiveServerContent(model_turn=types.Content(
        parts=[types.Part(inline_data=types.Blob(data=b"\x00\x01", mime_type="audio/pcm"))])))


def _input_tr_msg(text="hello"):
    from google.genai import types
    return _msg(server_content=types.LiveServerContent(input_transcription=types.Transcription(text=text)))


class _Sess:
    """Fake live session: records sent text, then plays a script of messages / exceptions."""

    def __init__(self, script, sent, on_connect=None):
        self.script, self.sent = script, sent

    async def send_realtime_input(self, **kw):
        if "text" in kw:
            self.sent.append(kw["text"])

    async def receive(self):
        for item in self.script:
            if isinstance(item, BaseException):
                raise item
            yield item


def _install(p, monkeypatch, scripts, sent, after=None):
    """Each connect() uses the next script; after the last one connects, close the provider."""
    seen_models = []

    class Ctx:
        def __init__(self, model):
            self.i = len(seen_models)
            seen_models.append(model)

        async def __aenter__(self):
            item = scripts[self.i]
            if self.i >= len(scripts) - 1:  # last connection: close the provider once it has played out
                item = (list(item) if not isinstance(item, BaseException) else []) + [_Close(p)]
            if isinstance(item, BaseException):
                raise item
            return _Sess(item, sent)

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(p.client.aio.live, "connect", lambda model, config: Ctx(model))
    monkeypatch.setattr(p, "build_config", lambda: None)
    monkeypatch.setattr(_aio, "sleep", _fast_sleep)
    return seen_models


import asyncio as _aio

_real_sleep = _aio.sleep


async def _fast_sleep(*_a, **_k):
    await _real_sleep(0)


class _Close(Exception):
    def __init__(self, p):
        super().__init__("close")
        p._closed = True


def _drain(p):
    out = []
    while not p._q.empty():
        out.append(p._q.get_nowait())
    return out


def _errors(evs):
    return [e for e in evs if isinstance(e, dict) and e.get("type") == "error"]


def _provider(monkeypatch):
    from voice import gemini_live as g
    monkeypatch.setattr(g, "_good_model", None)
    monkeypatch.setattr(g, "_bad_until", {})
    monkeypatch.setattr(g, "_listed", None)
    return g.GeminiLiveProvider("x" * 39)


def test_classify_mid_session_1008_is_dropped_but_connect_404_is_not_found():
    from voice.gemini_live import classify_error, friendly_error

    e = Exception("1008 None. Requested entity was not found.")
    assert classify_error(e, connected=True) == "dropped"
    assert classify_error(e) == "not_found"
    assert classify_error(Exception("server rejected WebSocket connection: HTTP 404")) == "not_found"
    assert "model" not in friendly_error("dropped", "m-x", e).lower() or "gone" not in friendly_error("dropped", "m-x", e)
    assert "m-x" not in friendly_error("dropped", "m-x", e)


def test_text_replayed_once_after_real_drop(monkeypatch):
    import asyncio
    p = _provider(monkeypatch)
    p.model = "gemini-3.1-flash-live-preview"
    sent: list[str] = []
    d = Exception("1008 None. Requested entity was not found.")
    _install(p, monkeypatch, [[d], []], sent)

    async def go():
        await p.send_text("What's the weather?")  # queued; flushed on the first connect
        await asyncio.wait_for(p._run(), 5)

    asyncio.run(go())
    assert sent == ["What's the weather?", "What's the weather?"]  # original + exactly one replay


def test_replay_exactly_once(monkeypatch):
    import asyncio
    p = _provider(monkeypatch)
    p.model = "gemini-3.1-flash-live-preview"
    sent: list[str] = []
    s1, s2, s3 = _Sess([], sent), _Sess([], sent), _Sess([], sent)
    p._conn_id = 0

    async def go():
        p._session = s1
        p._conn_id = 1
        await p.send_text("Hi")  # sent on conn 1, unanswered
        assert sent == ["Hi"]
        p._session, p._conn_id = s2, 2  # reconnect
        await p._flush_pending()
        await p._replay_unanswered()
        assert sent == ["Hi", "Hi"]
        p._session, p._conn_id = s3, 3  # another drop before any answer: do not replay twice
        await p._replay_unanswered()
        assert sent == ["Hi", "Hi"]

    asyncio.run(go())
    # no user transcript re-emitted by the replay
    users = [e for e in _drain(p) if isinstance(e, dict) and e.get("type") == "transcript" and e.get("role") == "user"]
    assert len(users) == 1


def test_no_replay_after_answer_started(monkeypatch):
    import asyncio
    p = _provider(monkeypatch)
    sent: list[str] = []

    async def go():
        p._session, p._conn_id = _Sess([], sent), 1
        await p.send_text("Hi")
        await p._handle_message(p._session, _audio_msg())
        assert p._unanswered is None
        p._session, p._conn_id = _Sess([], sent), 2
        await p._replay_unanswered()

    asyncio.run(go())
    assert sent == ["Hi"]


def test_replay_dropped_if_older_than_60s(monkeypatch):
    import asyncio
    p = _provider(monkeypatch)
    sent: list[str] = []

    async def go():
        p._session, p._conn_id = _Sess([], sent), 1
        await p.send_text("Hi")
        p._unanswered["ts"] -= 61
        p._session, p._conn_id = _Sess([], sent), 2
        await p._replay_unanswered()

    asyncio.run(go())
    assert sent == ["Hi"] and p._unanswered is None


def test_queued_text_not_replayed_on_same_connect(monkeypatch):
    import asyncio
    p = _provider(monkeypatch)
    sent: list[str] = []

    async def go():
        await p.send_text("Queued")  # no session yet
        p._session, p._conn_id = _Sess([], sent), 1
        await p._flush_pending()
        await p._replay_unanswered()

    asyncio.run(go())
    assert sent == ["Queued"]


def test_voice_turn_drop_apologises_and_does_not_replay(monkeypatch):
    import asyncio
    p = _provider(monkeypatch)
    p.model = "gemini-3.1-flash-live-preview"
    sent: list[str] = []
    _install(p, monkeypatch, [[_input_tr_msg("what time is it"), Exception("1008 None. Requested entity was not found.")], []], sent)
    asyncio.run(asyncio.wait_for(p._run(), 5))
    errs = _errors(_drain(p))
    assert any("say that again" in str(e) for e in errs)
    assert sent == []


def test_mid_session_1008_does_not_mark_model_bad_and_retries_same_model(monkeypatch):
    import asyncio
    from voice import gemini_live as g
    p = _provider(monkeypatch)
    m = g.KNOWN_LIVE_MODELS[1]
    p.model = m
    sent: list[str] = []
    seen = _install(p, monkeypatch, [[Exception("1008 None. Requested entity was not found.")], []], sent)
    asyncio.run(asyncio.wait_for(p._run(), 5))
    assert seen == [m, m]
    assert g.model_usable(m)
    assert not _errors(_drain(p))  # a single recovered drop shows no error


def test_two_consecutive_mid_session_drops_switch_model_for_this_session_only(monkeypatch):
    import asyncio
    from voice import gemini_live as g
    p = _provider(monkeypatch)
    a, b = g.KNOWN_LIVE_MODELS
    p.model = a
    d = Exception("1008 None. Requested entity was not found.")
    seen = _install(p, monkeypatch, [[d], [d], []], [])
    asyncio.run(asyncio.wait_for(p._run(), 5))
    assert seen == [a, a, b]
    assert g.model_usable(a) and g.model_usable(b)


def test_connect_time_404_still_marks_model_gone(monkeypatch):
    import asyncio
    from voice import gemini_live as g
    p = _provider(monkeypatch)
    a = g.KNOWN_LIVE_MODELS[0]
    p.model = a
    seen = _install(p, monkeypatch, [Exception("server rejected WebSocket connection: HTTP 404"), []], [])
    asyncio.run(asyncio.wait_for(p._run(), 5))
    assert not g.model_usable(a)
    assert seen[1] == g.KNOWN_LIVE_MODELS[1]


def test_goaway_resume_does_not_replay(monkeypatch):
    """A GoAway reconnect resumes the same conversation, so the question must not be sent twice."""
    import asyncio
    from google.genai import types
    p = _provider(monkeypatch)
    p.model = "gemini-3.1-flash-live-preview"
    sent: list[str] = []
    goaway = _msg(go_away=types.LiveServerGoAway(time_left="1s"))
    _install(p, monkeypatch, [[goaway], []], sent)

    async def go():
        await p.send_text("What's the weather?")
        await asyncio.wait_for(p._run(), 5)

    asyncio.run(go())
    assert sent == ["What's the weather?"]
