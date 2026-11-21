"""Apple Calendar events + Reminders via EventKit.

Reads never trigger the permission prompt; request_access() does, on demand.
"""
from __future__ import annotations

import threading
from datetime import datetime, time, timedelta
from typing import Any

from mcp_servers.dashboard.cache import clear, guarded

try:  # preload so the first guarded call doesn't spend its timeout on the import
    import EventKit  # noqa: F401
    import Foundation  # noqa: F401
except Exception:  # noqa: BLE001
    pass

_store: Any = None
_store_lock = threading.Lock()


def _ek() -> Any:
    import EventKit

    return EventKit


def _get_store() -> Any:
    global _store
    with _store_lock:
        if _store is None:
            _store = _ek().EKEventStore.alloc().init()
        return _store


def _etype(kind: str) -> int:
    ek = _ek()
    return ek.EKEntityTypeEvent if kind == "events" else ek.EKEntityTypeReminder


def auth_status(kind: str) -> str:
    """Return ok | needs_permission | denied | error. Never prompts."""
    try:
        raw = int(_ek().EKEventStore.authorizationStatusForEntityType_(_etype(kind)))
    except Exception:  # noqa: BLE001
        return "error"
    # 0 notDetermined, 1 restricted, 2 denied, 3 fullAccess/authorized, 4 writeOnly
    if raw == 3:
        return "ok"
    if raw == 0:
        return "needs_permission"
    if raw in (1, 2, 4):
        return "denied"
    return "error"


def request_access(kind: str) -> str:
    """Ask macOS for access (pops a dialog). Waits up to 60 s. Returns the new status."""
    if kind not in ("events", "reminders"):
        return "error"
    try:
        store = _get_store()
        done = threading.Event()

        def cb(granted: bool, error: Any) -> None:
            done.set()

        if kind == "events":
            if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
                store.requestFullAccessToEventsWithCompletion_(cb)
            else:
                store.requestAccessToEntityType_completion_(_etype(kind), cb)
        else:
            if hasattr(store, "requestFullAccessToRemindersWithCompletion_"):
                store.requestFullAccessToRemindersWithCompletion_(cb)
            else:
                store.requestAccessToEntityType_completion_(_etype(kind), cb)
        done.wait(60)
    except Exception:  # noqa: BLE001
        return "error"
    clear("cal:")
    clear("rem:")
    return auth_status(kind)


def _to_dt(nsdate: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(nsdate.timeIntervalSince1970())).astimezone()
    except Exception:  # noqa: BLE001
        return None


def _day_bounds(offset: int = 0) -> tuple[datetime, datetime]:
    now = datetime.now().astimezone()
    start = datetime.combine(now.date() + timedelta(days=offset), time.min, tzinfo=now.tzinfo)
    return start, start + timedelta(days=1)


def _nsdate(dt: datetime) -> Any:
    from Foundation import NSDate

    return NSDate.dateWithTimeIntervalSince1970_(dt.timestamp())


def _events(offset: int) -> dict[str, Any]:
    status = auth_status("events")
    if status != "ok":
        return {"status": status, "items": []}
    start, end = _day_bounds(offset)
    store = _get_store()
    pred = store.predicateForEventsWithStartDate_endDate_calendars_(_nsdate(start), _nsdate(end), None)
    items = []
    for ev in store.eventsMatchingPredicate_(pred) or []:
        s, e = _to_dt(ev.startDate()), _to_dt(ev.endDate())
        if s is None:
            continue
        loc = ev.location()
        cal = ev.calendar()
        items.append(
            {
                "title": str(ev.title() or "Untitled"),
                "start": s.isoformat(),
                "end": (e or s).isoformat(),
                "all_day": bool(ev.isAllDay()),
                "location": str(loc) if loc else None,
                "calendar": str(cal.title()) if cal else "",
            }
        )
    items.sort(key=lambda i: (not i["all_day"], i["start"]))
    return {"status": "ok", "items": items}


def get_events(offset: int = 0) -> dict[str, Any]:
    return guarded(f"cal:{offset}", 60, 3, lambda: _events(offset), {"status": "error", "items": []})


def _due(rem: Any) -> datetime | None:
    comps = rem.dueDateComponents()
    if comps is None:
        return None
    from Foundation import NSCalendar

    d = NSCalendar.currentCalendar().dateFromComponents_(comps)
    return _to_dt(d) if d is not None else None


def _fetch_reminders(store: Any, pred: Any, timeout: float = 2.5) -> list[Any]:
    out: list[Any] = []
    done = threading.Event()

    def cb(reminders: Any) -> None:
        out.extend(list(reminders or []))
        done.set()

    store.fetchRemindersMatchingPredicate_completion_(pred, cb)
    if not done.wait(timeout):
        raise TimeoutError("reminders fetch timed out")
    return out


def _reminders() -> dict[str, Any]:
    status = auth_status("reminders")
    if status != "ok":
        return {"status": status, "open": [], "done_today": []}
    store = _get_store()
    start, end = _day_bounds(0)
    now = datetime.now().astimezone()
    inc = store.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(None, _nsdate(end), None)
    open_items = []
    for r in _fetch_reminders(store, inc):
        due = _due(r)
        if due is None:
            continue  # only due today or overdue
        open_items.append(
            {"title": str(r.title() or "Untitled"), "due": due.isoformat(), "overdue": due < now, "_k": due}
        )
    open_items.sort(key=lambda i: i["_k"])
    for i in open_items:
        del i["_k"]
    comp = store.predicateForCompletedRemindersWithCompletionDateStarting_ending_calendars_(
        _nsdate(start), _nsdate(end), None
    )
    done_items = [{"title": str(r.title() or "Untitled")} for r in _fetch_reminders(store, comp)]
    return {"status": "ok", "open": open_items[:8], "done_today": done_items[:8]}


def get_reminders() -> dict[str, Any]:
    return guarded("rem:today", 60, 3, _reminders, {"status": "error", "open": [], "done_today": []})


def add_reminder_item(title: str, due: datetime | None = None) -> dict[str, Any]:
    status = auth_status("reminders")
    if status != "ok":
        return {"status": status}
    try:
        from Foundation import NSCalendar, NSCalendarUnitDay, NSCalendarUnitHour, NSCalendarUnitMinute
        from Foundation import NSCalendarUnitMonth, NSCalendarUnitYear

        store = _get_store()
        rem = _ek().EKReminder.reminderWithEventStore_(store)
        rem.setTitle_(title)
        rem.setCalendar_(store.defaultCalendarForNewReminders())
        if due is not None:
            units = (
                NSCalendarUnitYear | NSCalendarUnitMonth | NSCalendarUnitDay
                | NSCalendarUnitHour | NSCalendarUnitMinute
            )
            rem.setDueDateComponents_(NSCalendar.currentCalendar().components_fromDate_(units, _nsdate(due)))
        ok, err = store.saveReminder_commit_error_(rem, True, None)
        clear("rem:")
        return {"status": "ok"} if ok else {"status": "error", "error": str(err)}
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "error": str(exc)}
