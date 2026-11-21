"""Live usage stats. In-memory except today's counters, which persist in data/stats-YYYY-MM-DD.json."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from typing import Any

from core import settings

MAX_DELAY_S = 60.0


class Stats:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.reset()

    def reset(self) -> None:
        self.reply_delay_ms: list[int] = []
        self.last_user: str | None = None
        self.last_friday: str | None = None
        self.session_started_at: str | None = None
        self._session_counted = False
        self._t0: float | None = None

    # ---- persisted daily counters ------------------------------------
    @staticmethod
    def _file():
        return settings.data_dir() / f"stats-{datetime.now().astimezone().date().isoformat()}.json"

    def _read(self) -> dict[str, int]:
        try:
            d = json.loads(self._file().read_text())
            return {"conversations": int(d.get("conversations", 0)), "questions": int(d.get("questions", 0))}
        except (OSError, ValueError, TypeError, AttributeError):
            return {"conversations": 0, "questions": 0}

    def _bump(self, key: str) -> None:
        d = self._read()
        d[key] += 1
        try:
            self._file().write_text(json.dumps(d))
        except OSError:
            pass

    @property
    def conversations_today(self) -> int:
        return self._read()["conversations"]

    @property
    def questions_today(self) -> int:
        return self._read()["questions"]

    # ---- events -------------------------------------------------------
    def session_started(self) -> None:
        self.session_started_at = datetime.now().astimezone().isoformat()
        self._session_counted = False
        self._t0 = None

    def user_speech(self) -> None:
        """The user is still talking: (re)start the reply-delay clock."""
        self._t0 = time.monotonic()

    def user_final(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        if self._t0 is None:
            self._t0 = time.monotonic()
        self.last_user = text
        self._bump("questions")
        if not self._session_counted:
            self._session_counted = True
            self._bump("conversations")

    def friday_final(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self.last_friday = text

    def first_audio(self) -> None:
        if self._t0 is None:
            return
        delay = time.monotonic() - self._t0
        self._t0 = None
        if 0 <= delay <= MAX_DELAY_S:
            self.reply_delay_ms = (self.reply_delay_ms + [int(delay * 1000)])[-20:]

    def interrupted(self) -> None:
        self._t0 = None

    # ---- report -------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        from mcp_servers.dashboard import activity

        d = self.reply_delay_ms
        return {
            "running": True,
            "pid": os.getpid(),
            "uptime_s": int(time.monotonic() - self.started),
            "provider": "gemini" if os.environ.get("GEMINI_API_KEY", "").strip() else "mock",
            "actions_today": activity.actions_today().get("actions_today", 0),
            "conversations_today": self.conversations_today,
            "questions_today": self.questions_today,
            "reply_delay_ms_avg": int(sum(d) / len(d)) if d else None,
            "last_user": self.last_user,
            "last_friday": self.last_friday,
            "recent_actions": activity.recent_actions(10),
        }


stats = Stats()
