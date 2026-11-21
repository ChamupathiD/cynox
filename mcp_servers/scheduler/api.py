"""HTTP routes for the schedule and routines."""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from mcp_servers.scheduler import store

router = APIRouter()


def schedule_view() -> dict:
    d = store.load()
    return {"timers": d["timers"], "reminders": d["reminders"]}


def cancel_item(item_id: str) -> bool:
    with store.LOCK:
        d = store.load()
        n = len(d["timers"]) + len(d["reminders"])
        d["timers"] = [i for i in d["timers"] if i.get("id") != item_id]
        d["reminders"] = [i for i in d["reminders"] if i.get("id") != item_id]
        if len(d["timers"]) + len(d["reminders"]) == n:
            return False
        store.save(d)
        return True


def create_routine(spec: dict) -> dict:
    r = store.clean_routine(spec or {})
    with store.LOCK:
        d = store.load()
        d["routines"].append(r)
        store.save(d)
    return r


def update_routine(rid: str, spec: dict) -> dict | None:
    with store.LOCK:
        d = store.load()
        for n, r in enumerate(d["routines"]):
            if r["id"] == rid:
                new = store.clean_routine({k: v for k, v in (spec or {}).items() if k != "id"}, base=r)
                d["routines"][n] = new
                store.save(d)
                return new
    return None


def delete_routine(rid: str) -> bool:
    with store.LOCK:
        d = store.load()
        n = len(d["routines"])
        d["routines"] = [r for r in d["routines"] if r["id"] != rid]
        if len(d["routines"]) == n:
            return False
        store.save(d)
        return True


def run_routine(rid: str) -> dict | None:
    """Return the routine's prompt and mark it run now."""
    with store.LOCK:
        d = store.load()
        for r in d["routines"]:
            if r["id"] == rid:
                r["last_run"] = store.now().isoformat(timespec="seconds")
                store.save(d)
                return {"id": rid, "name": r["name"], "prompt": r["prompt"]}
    return None


@router.get("/api/schedule")
async def api_schedule() -> dict:
    return schedule_view()


@router.delete("/api/schedule/{item_id}")
async def api_cancel(item_id: str) -> dict:
    if not cancel_item(item_id):
        raise HTTPException(404, "not found")
    return {"ok": True}


@router.get("/api/routines")
async def api_routines() -> dict:
    return {"routines": store.load()["routines"]}


@router.post("/api/routines")
async def api_routine_create(body: dict = Body(...)) -> dict:
    try:
        return create_routine(body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/api/routines/{rid}")
async def api_routine_update(rid: str, body: dict = Body(...)) -> dict:
    try:
        r = update_routine(rid, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if r is None:
        raise HTTPException(404, "not found")
    return r


@router.delete("/api/routines/{rid}")
async def api_routine_delete(rid: str) -> dict:
    if not delete_routine(rid):
        raise HTTPException(404, "not found")
    return {"ok": True}


@router.get("/api/routines/{rid}/run")
async def api_routine_run(rid: str) -> dict:
    r = run_routine(rid)
    if r is None:
        raise HTTPException(404, "not found")
    return r
