"""WebSocket protocol between the browser UI and the FRIDAY server.

Browser -> server
  BINARY: raw PCM16 little-endian mono 16 kHz mic audio.
  TEXT JSON: {"type":"text","text":...} | {"type":"interrupt"} | {"type":"mic","on":bool}

Server -> browser
  BINARY: raw PCM16 little-endian mono 24 kHz model audio.
  TEXT JSON events: ready, state, transcript, tool, interrupted, error (see builders below).
"""
from __future__ import annotations

from typing import Any, Literal

INPUT_SAMPLE_RATE = 16_000
OUTPUT_SAMPLE_RATE = 24_000

State = Literal["idle", "listening", "thinking", "speaking"]
Event = dict[str, Any]


def ready(provider: str, voice: str, name: str = "") -> Event:
    return {"type": "ready", "provider": provider, "voice": voice, "name": name}


def state(value: State) -> Event:
    return {"type": "state", "state": value}


def transcript(role: Literal["user", "friday"], text: str, final: bool) -> Event:
    return {"type": "transcript", "role": role, "text": text, "final": final}


def tool(
    call_id: str,
    name: str,
    args: dict[str, Any],
    status: Literal["running", "done", "error"],
    result: str = "",
) -> Event:
    return {"type": "tool", "id": call_id, "name": name, "args": args, "status": status, "result": result}


def interrupted() -> Event:
    return {"type": "interrupted"}


def error(message: str) -> Event:
    return {"type": "error", "message": message}
