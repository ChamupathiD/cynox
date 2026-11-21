"""Memory tools: remember, recall, forget."""
from __future__ import annotations

from core.tools import tool
from mcp_servers.memory import store


@tool(
    "remember",
    "Remember a lasting fact or preference about the user. Never store passwords, financial or health details.",
    {
        "type": "object",
        "properties": {"fact": {"type": "string", "description": "The fact, phrased as a short sentence."}},
        "required": ["fact"],
    },
    side_effect="local",
)
def remember(fact: str) -> str:
    try:
        store.add(fact, source="friday")
    except ValueError as exc:
        return str(exc)
    return "Got it, I'll remember that."


@tool(
    "recall",
    "Search what you remember about the user.",
    {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
    side_effect="none",
)
def recall(query: str) -> str:
    rows = store.search(query, limit=8)
    if not rows:
        return "I don't remember anything about that."
    return "\n".join(f"{r['id']}: {r['text']}" for r in rows)


@tool(
    "forget",
    "Forget a remembered fact, by id or by describing it.",
    {
        "type": "object",
        "properties": {"query_or_id": {"type": "string"}},
        "required": ["query_or_id"],
    },
    side_effect="local",
)
def forget(query_or_id: str) -> str:
    q = str(query_or_id).strip()
    if q.isdigit():
        f = store.get(int(q))
        if f and store.delete(f["id"]):
            return f"Forgot: {f['text']}"
    rows = store.search(q, limit=8)
    if not rows:
        return "I couldn't find anything matching that."
    if len(rows) > 1:
        cands = "; ".join(f"{r['id']}: {r['text']}" for r in rows)
        return f"That matches more than one thing: {cands}. Which one should I forget? Tell me the number."
    store.delete(rows[0]["id"])
    return f"Forgot: {rows[0]['text']}"
