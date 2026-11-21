"""Read and update .env in place, keeping comments and unknown lines.

Never prints or logs values (GEMINI_API_KEY lives here).
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
EXAMPLE = ROOT / ".env.example"

_LINE = re.compile(r"^\s*(#\s*)?([A-Z][A-Z0-9_]*)=(.*)$")


def _ensure() -> None:
    if not ENV.exists():
        try:
            ENV.write_text(EXAMPLE.read_text(encoding="utf-8") if EXAMPLE.exists() else "", encoding="utf-8")
            ENV.chmod(0o600)
        except OSError:
            pass


def read() -> dict[str, str]:
    """Active (uncommented) KEY=value pairs."""
    _ensure()
    values: dict[str, str] = {}
    try:
        text = ENV.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        m = _LINE.match(line)
        if m and not m.group(1):
            values[m.group(2)] = m.group(3).split(" #")[0].strip().strip('"').strip("'")
    return values


def write(updates: dict[str, str | None]) -> None:
    """Set keys. None or "" comments an active key out. Other lines are kept as-is."""
    _ensure()
    try:
        lines = ENV.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    pending = dict(updates)
    out: list[str] = []
    for line in lines:
        m = _LINE.match(line)
        if m and m.group(2) in pending:
            key, value = m.group(2), pending.pop(m.group(2))
            if value:
                out.append(f"{key}={value}")
            elif not m.group(1):
                out.append(f"# {key}=")
            else:
                out.append(line)
        else:
            out.append(line)
    for key, value in pending.items():
        if value:
            out.append(f"{key}={value}")
    ENV.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        ENV.chmod(0o600)
    except OSError:
        pass


def mask(key: str) -> str:
    return "•••• " + key[-4:] if key else ""


def looks_like_google_key(key: str) -> bool:
    return key.startswith("AIza") and len(key) >= 30 and not re.search(r"\s", key)
