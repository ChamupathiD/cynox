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
    monkeypatch.setenv("FRIDAY_DATA_DIR", str(tmp_path))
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
    assert "FRIDAY" in cfg.system_instruction
