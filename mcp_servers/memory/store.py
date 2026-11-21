"""Long-term memory: SQLite (data/memory.db) with an FTS5 index over fact text."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from core import settings

MAX_TEXT = 500
_TOKEN = re.compile(r"[\w']+", re.UNICODE)


def db_path() -> Path:
    return settings.data_dir() / "memory.db"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(db_path(), timeout=5)
    c.row_factory = sqlite3.Row
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS facts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            created TEXT NOT NULL,
            updated TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'user',
            pinned INTEGER NOT NULL DEFAULT 0
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(text, content='facts', content_rowid='id');
        CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
            INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text);
        END;
        CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
            INSERT INTO facts_fts(facts_fts, rowid, text) VALUES ('delete', old.id, old.text);
        END;
        CREATE TRIGGER IF NOT EXISTS facts_au AFTER UPDATE OF text ON facts BEGIN
            INSERT INTO facts_fts(facts_fts, rowid, text) VALUES ('delete', old.id, old.text);
            INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text);
        END;
        """
    )
    return c


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["pinned"] = bool(d["pinned"])
    return d


def _fts_query(q: str) -> str:
    toks = sorted(_tokens(q))
    return " OR ".join(f'"{t}"' for t in toks)


def search(q: str, limit: int = 10) -> list[dict[str, Any]]:
    q = (q or "").strip()
    if not q:
        return list_facts(limit)
    match = _fts_query(q)
    if not match:
        return []
    with _conn() as c:
        rows = c.execute(
            "SELECT f.* FROM facts_fts JOIN facts f ON f.id = facts_fts.rowid "
            "WHERE facts_fts MATCH ? ORDER BY bm25(facts_fts) LIMIT ?",
            (match, int(limit)),
        ).fetchall()
    return [_row(r) for r in rows]


def list_facts(limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM facts ORDER BY pinned DESC, updated DESC, id DESC LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ).fetchall()
    return [_row(r) for r in rows]


# the brief names this `list`; keep both spellings
list = list_facts  # noqa: A001


def get(fact_id: int) -> dict[str, Any] | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM facts WHERE id = ?", (int(fact_id),)).fetchone()
    return _row(r) if r else None


def _find_duplicate(c: sqlite3.Connection, text: str) -> int | None:
    n = _norm(text)
    for r in c.execute("SELECT id, text FROM facts"):
        if _norm(r["text"]) == n:
            return r["id"]
    toks = _tokens(text)
    match = _fts_query(text)
    if not toks or not match:
        return None
    for r in c.execute(
        "SELECT f.id, f.text FROM facts_fts JOIN facts f ON f.id = facts_fts.rowid WHERE facts_fts MATCH ? LIMIT 20",
        (match,),
    ):
        other = _tokens(r["text"])
        if other and len(toks & other) / max(len(toks), len(other)) >= 0.9:
            return r["id"]
    return None


def add(text: str, source: str = "user") -> dict[str, Any]:
    """Store a fact; near-identical existing facts are updated instead. Returns the row plus 'duplicate'."""
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    if not text:
        raise ValueError("Nothing to remember.")
    if source not in ("user", "friday"):
        source = "user"
    with _conn() as c:
        dup = _find_duplicate(c, text)
        if dup is not None:
            c.execute("UPDATE facts SET text = ?, updated = ? WHERE id = ?", (text, _now(), dup))
            fid, duplicate = dup, True
        else:
            now = _now()
            fid = c.execute(
                "INSERT INTO facts(text, created, updated, source, pinned) VALUES (?, ?, ?, ?, 0)",
                (text, now, now, source),
            ).lastrowid
            duplicate = False
    out = get(int(fid)) or {}
    out["duplicate"] = duplicate
    return out


def update(fact_id: int, text: str) -> dict[str, Any] | None:
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    if not text:
        raise ValueError("Text can't be empty.")
    with _conn() as c:
        cur = c.execute("UPDATE facts SET text = ?, updated = ? WHERE id = ?", (text, _now(), int(fact_id)))
        if cur.rowcount == 0:
            return None
    return get(fact_id)


def delete(fact_id: int) -> bool:
    with _conn() as c:
        return c.execute("DELETE FROM facts WHERE id = ?", (int(fact_id),)).rowcount > 0


def pin(fact_id: int, pinned: bool = True) -> dict[str, Any] | None:
    with _conn() as c:
        cur = c.execute("UPDATE facts SET pinned = ? WHERE id = ?", (1 if pinned else 0, int(fact_id)))
        if cur.rowcount == 0:
            return None
    return get(fact_id)


def top_for_prompt(max_chars: int = 1500) -> str:
    """Bulleted facts, pinned first then most recent, trimmed to max_chars. Empty string if none."""
    lines: list[str] = []
    used = 0
    for f in list_facts(limit=500):
        line = f"- {f['text']}"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)
