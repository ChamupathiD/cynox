"""HTTP routes for memory."""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException

from mcp_servers.memory import store

router = APIRouter()


@router.get("/api/memory")
async def api_memory(q: str = "", limit: int = 100, offset: int = 0) -> dict:
    limit = max(1, min(limit, 500))
    items = store.search(q, limit) if q.strip() else store.list_facts(limit, max(0, offset))
    return {"items": items}


@router.post("/api/memory")
async def api_memory_add(body: dict = Body(...)) -> dict:
    try:
        return store.add(str(body.get("text", "")), source="user")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/api/memory/{fact_id}")
async def api_memory_update(fact_id: int, body: dict = Body(...)) -> dict:
    row = store.get(fact_id)
    if row is None:
        raise HTTPException(404, "not found")
    try:
        if "text" in body:
            row = store.update(fact_id, str(body["text"]))
        if "pinned" in body:
            row = store.pin(fact_id, bool(body["pinned"]))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return row or {}


@router.delete("/api/memory/{fact_id}")
async def api_memory_delete(fact_id: int) -> dict:
    if not store.delete(fact_id):
        raise HTTPException(404, "not found")
    return {"ok": True}
