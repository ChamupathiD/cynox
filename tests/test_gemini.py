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
