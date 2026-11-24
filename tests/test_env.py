from core.env import env


def test_cynox_wins_over_friday(monkeypatch):
    monkeypatch.setenv("FRIDAY_VOICE", "Leda")
    monkeypatch.setenv("CYNOX_VOICE", "Kore")
    assert env("VOICE") == "Kore"


def test_friday_fallback_and_default(monkeypatch):
    monkeypatch.delenv("CYNOX_VOICE", raising=False)
    monkeypatch.setenv("FRIDAY_VOICE", "Leda")
    assert env("VOICE") == "Leda"
    monkeypatch.delenv("FRIDAY_VOICE")
    assert env("VOICE") is None and env("VOICE", "Kore") == "Kore"


def test_empty_cynox_falls_through(monkeypatch):
    monkeypatch.setenv("CYNOX_VOICE", "")
    monkeypatch.setenv("FRIDAY_VOICE", "Aoede")
    assert env("VOICE") == "Aoede"
