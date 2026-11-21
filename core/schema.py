"""Convert MCP tool input schemas (arbitrary JSON Schema) into the small subset Gemini accepts."""
from __future__ import annotations

from typing import Any

KEEP_TYPES = ("string", "number", "integer", "boolean", "array", "object")
MAX_DEPTH = 8
_FORMAT_OK = ("date-time",)  # every other format string is dropped; enums are kept via the enum key


def _is_null(s: Any) -> bool:
    return isinstance(s, dict) and s.get("type") == "null"


def _lookup_ref(ref: str, root: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve a local '#/$defs/x' or '#/definitions/x' (or any '#/a/b') pointer; None when not local/found."""
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, dict) else None


def _convert(s: Any, root: dict[str, Any], seen: tuple[str, ...], depth: int) -> dict[str, Any]:
    if not isinstance(s, dict) or depth > MAX_DEPTH:
        return {"type": "string"}
    s = dict(s)
    nullable = bool(s.get("nullable"))
    desc = s.get("description") if isinstance(s.get("description"), str) else None

    # $ref: inline simple local refs once; recursive or non-local refs degrade to string
    if "$ref" in s:
        ref = s["$ref"]
        target = _lookup_ref(ref, root) if ref not in seen else None
        if target is None:
            out: dict[str, Any] = {"type": "string"}
            if desc:
                out["description"] = desc
            return out
        merged = {**target, **{k: v for k, v in s.items() if k != "$ref"}}
        return _convert(merged, root, (*seen, ref), depth + 1)

    # union types: take the first non-null branch
    for key in ("anyOf", "oneOf"):
        if isinstance(s.get(key), list) and s[key]:
            options = [o for o in s[key] if isinstance(o, dict)]
            non_null = [o for o in options if not _is_null(o)]
            if len(non_null) < len(options):
                nullable = True
            base = {k: v for k, v in s.items() if k not in ("anyOf", "oneOf")}
            first = non_null[0] if non_null else {"type": "string"}
            s = {**first, **base}
            if nullable:
                s["nullable"] = True
            return _convert(s, root, seen, depth + 1)
    if isinstance(s.get("allOf"), list) and s["allOf"]:
        merged = {k: v for k, v in s.items() if k != "allOf"}
        for part in s["allOf"]:
            if isinstance(part, dict):
                merged = {**part, **merged}
        return _convert(merged, root, seen, depth + 1)

    t = s.get("type")
    if isinstance(t, list):
        if "null" in t:
            nullable = True
        t = next((x for x in t if x != "null"), None)
    if "const" in s and "enum" not in s:
        s["enum"] = [s["const"]]
    if t not in KEEP_TYPES:
        t = "object" if isinstance(s.get("properties"), dict) else ("array" if "items" in s else "string")

    out = {"type": t}
    if desc:
        out["description"] = desc
    if nullable:
        out["nullable"] = True
    if isinstance(s.get("format"), str) and s["format"] in _FORMAT_OK:
        out["format"] = s["format"]
    enum = s.get("enum")
    if isinstance(enum, list) and enum and t == "string" and all(isinstance(e, (str, int, float, bool)) for e in enum):
        out["enum"] = [str(e) for e in enum]
    if t == "object":
        props = s.get("properties") if isinstance(s.get("properties"), dict) else {}
        out["properties"] = {str(k): _convert(v, root, seen, depth + 1) for k, v in props.items()}
        req = [r for r in (s.get("required") or []) if isinstance(r, str) and r in out["properties"]]
        if req:
            out["required"] = req
    elif t == "array":
        out["items"] = _convert(s.get("items"), root, seen, depth + 1) if isinstance(s.get("items"), dict) else {"type": "string"}
    return out


def to_gemini_schema(schema: Any) -> dict[str, Any]:
    """Return a Gemini-safe object schema. Always an object with a 'properties' dict (possibly empty)."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    out = _convert(schema, schema, (), 0)
    if out.get("type") != "object":
        return {"type": "object", "properties": {}}
    out.pop("description", None)
    out.pop("nullable", None)
    out.setdefault("properties", {})
    return out
