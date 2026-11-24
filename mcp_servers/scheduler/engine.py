"""Scheduler loop: fires timers, reminders and routines. Compares wall-clock time every tick, so it
survives sleep/wake: overdue items fire once, routines more than 30 minutes late are skipped."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from core.hub import hub
from mcp_servers.scheduler import store

log = logging.getLogger("scheduler")
MISSED_AFTER = timedelta(minutes=30)
APP_URL = "http://127.0.0.1:8765/"


def notify(title: str, text: str) -> None:
    """macOS notification via osascript. Never raises."""
    try:
        from mcp_servers.mac_ctl.tools import _osa, applescript_quote

        _osa(f"display notification {applescript_quote(text)} with title {applescript_quote(title)}")
    except Exception:  # noqa: BLE001
        log.debug("notify failed", exc_info=True)


def open_url(url: str) -> None:
    try:
        from mcp_servers.mac_ctl.tools import _run

        _run(["open", url])
    except Exception:  # noqa: BLE001
        log.debug("open_url failed", exc_info=True)


def _parse(ts: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.astimezone()


def routine_due_at(r: dict[str, Any], now: datetime) -> datetime | None:
    """Today's scheduled moment for the routine, or None if it doesn't run today."""
    if not r.get("enabled") or store.DAYS[now.weekday()] not in (r.get("days") or []):
        return None
    t = store.normalize_time(r.get("time"))
    if not t:
        return None
    h, m = (int(x) for x in t.split(":"))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


class Scheduler:
    def __init__(self, clock=store.now) -> None:
        self.clock = clock
        self._task: asyncio.Task | None = None
        self._periodic: dict[str, dict[str, Any]] = {}

    def register_periodic(self, name: str, every_s: float, fn: Callable[[], Awaitable[Any]], first_delay: float = 0) -> None:
        """Run `fn` every `every_s` seconds as its own task (first run after `first_delay`); re-registering replaces it."""
        self._periodic[name] = {"every": every_s, "fn": fn, "next": time.monotonic() + first_delay, "task": None}

    def tick_periodic(self, now: float | None = None) -> list[str]:
        """Start due periodic jobs (never overlapping themselves); returns the names started."""
        now = time.monotonic() if now is None else now
        started: list[str] = []
        for name, job in self._periodic.items():
            task = job["task"]
            if now < job["next"] or (task is not None and not task.done()):
                continue
            job["next"] = now + job["every"]
            job["task"] = asyncio.create_task(self._run_job(name, job["fn"]))
            started.append(name)
        return started

    async def _run_job(self, name: str, fn: Callable[[], Awaitable[Any]]) -> None:
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("periodic job %s failed", name)

    async def tick(self) -> list[tuple[str, dict[str, Any]]]:
        """Run one pass; returns the (kind, item) pairs that fired."""
        now = self.clock()
        fire: list[tuple[str, dict[str, Any]]] = []
        with store.LOCK:
            data = store.load()
            changed = False
            for kind, key in (("timer", "timers"), ("reminder", "reminders")):
                due = [i for i in data[key] if (d := _parse(i.get("fires_at"))) is not None and d <= now]
                bad = [i for i in data[key] if _parse(i.get("fires_at")) is None]
                if due or bad:
                    data[key] = [i for i in data[key] if i not in due and i not in bad]
                    changed = True
                    fire += [(kind, i) for i in due]
            for r in data["routines"]:
                due_at = routine_due_at(r, now)
                if due_at is None or now < due_at:
                    continue
                last = _parse(r.get("last_run")) if r.get("last_run") else None
                if last is not None and last >= due_at:
                    continue
                r["last_run"] = now.isoformat(timespec="seconds")
                changed = True
                if now - due_at > MISSED_AFTER:
                    r["last_status"] = "skipped"
                    log.info("routine %s skipped (late)", r.get("name"))
                else:
                    r["last_status"] = "fired"
                    fire.append(("routine", dict(r)))
            if changed:
                store.save(data)
        for kind, item in fire:
            try:
                await self.fire(kind, item)
            except Exception:  # noqa: BLE001
                log.exception("fire failed")
        return fire

    async def fire(self, kind: str, item: dict[str, Any]) -> None:
        if kind == "routine":
            text, prompt = item.get("name", "Routine"), item.get("prompt", "")
        elif kind == "timer":
            label = (item.get("label") or "").strip()
            text, prompt = (f"Your {label} timer is up." if label else "Your timer is up."), None
        else:
            text, prompt = item.get("text", ""), None
        log.info("fire %s %s", kind, text)
        await asyncio.to_thread(notify, "CYNOX", text)
        event: dict[str, Any] = {"type": "alert", "kind": kind, "id": item.get("id"), "text": text}
        if kind == "routine":
            event["prompt"] = prompt
        clients = await hub.broadcast(event)
        if kind == "routine":
            if hub.count:
                await hub.inject_text(prompt or "")
            else:
                await asyncio.to_thread(open_url, f"{APP_URL}?routine={item.get('id')}")
        elif kind == "safety":
            if hub.count:
                await hub.inject_text(f"[Safety alert near the user] {text.rstrip('.')}. Tell them briefly and calmly.")
        elif clients or hub.count:
            await hub.inject_text(f"[Reminder due] {text.rstrip('.')}. Tell the user briefly.")

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
                self.tick_periodic()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick failed")
            await asyncio.sleep(1)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:  # noqa: BLE001
                pass
            self._task = None
        for job in self._periodic.values():
            if job["task"] is not None:
                job["task"].cancel()
                job["task"] = None


scheduler = Scheduler()
