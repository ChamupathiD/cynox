"""Registry of live FRIDAY websocket sessions: broadcast events and inject text turns."""
from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger("hub")


class Hub:
    def __init__(self) -> None:
        self.sessions: dict[Any, Any] = {}  # websocket -> VoiceProvider

    def add(self, ws: Any, provider: Any) -> None:
        self.sessions[ws] = provider

    def remove(self, ws: Any) -> None:
        self.sessions.pop(ws, None)

    @property
    def count(self) -> int:
        return len(self.sessions)

    async def broadcast(self, event: dict[str, Any]) -> int:
        """Send a JSON event to every connected client; returns how many received it. Never raises."""
        sent = 0
        payload = json.dumps(event, ensure_ascii=False)
        for ws in list(self.sessions):
            try:
                await ws.send_text(payload)
                sent += 1
            except Exception:  # noqa: BLE001 - a dead socket must not stop the others
                log.debug("broadcast send failed", exc_info=True)
        return sent

    async def inject_text(self, text: str) -> int:
        """Feed a text turn into every active voice session so FRIDAY speaks it. Never raises."""
        sent = 0
        for provider in list(self.sessions.values()):
            try:
                await provider.send_text(text)
                sent += 1
            except Exception:  # noqa: BLE001
                log.debug("inject_text failed", exc_info=True)
        return sent


hub = Hub()
