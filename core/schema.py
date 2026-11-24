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
    if t in ("number", "integer") and isinstance(s.get("maximum"), (int, float)) and not isinstance(s["maximum"], bool):
        out["maximum"] = s["maximum"]  # Gemini accepts it; resolve_places clamps default radii to it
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


# ---------- one-level flattening (voice models fill flat params far more reliably than nested objects) ----------

NO_PLACE_ERROR = "Say where: a place name, or lat and lon."


def flatten_schema(schema: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Flatten top-level object properties that have their own properties, one level only.

    Child `c` of parent `P` becomes the top-level param "P_c" (suffixed "_2", "_3"... on a name clash).
    No child is marked required; the parent's description (with a "give one of" hint) is prefixed to the
    first child. Returns (flat_schema, mapping) where mapping[parent] = {"required": bool, "children": {flat: child}}.
    Deeper nesting and non-object properties pass through unchanged.
    """
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = set(schema.get("required") or [])
    taken = set(props)
    flat_props: dict[str, Any] = {}
    mapping: dict[str, dict[str, Any]] = {}
    for pname, pschema in props.items():
        kids = pschema.get("properties") if isinstance(pschema, dict) and pschema.get("type") == "object" else None
        if not isinstance(kids, dict) or not kids:
            flat_props[pname] = pschema
            continue
        children: dict[str, str] = {}
        pdesc = (pschema.get("description") or "").strip()
        first = True
        for cname, cschema in kids.items():
            flat = f"{pname}_{cname}"
            n = 2
            while flat in taken or flat in children:
                flat = f"{pname}_{cname}_{n}"
                n += 1
            taken.add(flat)
            child = dict(cschema) if isinstance(cschema, dict) else {"type": "string"}
            cdesc = (child.get("description") or "").strip()
            if first:
                lead = pdesc or f"{pname}: give one of these"
                if pname in required:
                    lead += " (required: give at least one)"
                child["description"] = f"{lead}. {cdesc}".strip() if cdesc else lead
                first = False
            elif cdesc:
                child["description"] = cdesc
            flat_props[flat] = child
            children[flat] = cname
        mapping[pname] = {"required": pname in required, "children": children,
                          "schemas": {c: (kids[c] if isinstance(kids[c], dict) else {}) for c in children.values()}}
    out = {k: v for k, v in schema.items() if k not in ("properties", "required")}
    out["properties"] = flat_props
    req = [r for r in required if r in flat_props]  # only non-flattened required props stay required
    if req:
        out["required"] = req
    return out, mapping


def unflatten_args(args: dict[str, Any], mapping: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str | None]:
    """Rebuild nested objects from flat args. Returns (nested_args, error); error is set when a required parent got nothing."""
    out = dict(args or {})
    for parent, info in mapping.items():
        base = out.pop(parent, None)
        nested: dict[str, Any] = dict(base) if isinstance(base, dict) else {}
        for flat, child in info["children"].items():
            if flat in out:
                v = out.pop(flat)
                if v is not None and v != "" and v != []:
                    nested[child] = v
        if nested:
            out[parent] = nested
        elif info["required"]:
            return out, NO_PLACE_ERROR
    return out, None


# ---------- place -> lat/lon/radius resolution (for tools whose server cannot geocode) ----------

_AREA_KM = {"country": 400.0, "state": 400.0, "county": 150.0, "city": 60.0, "town": 40.0, "district": 60.0}
_DEFAULT_KM = 25.0


def resolve_places(args: dict[str, Any], mapping: dict[str, dict[str, Any]], geocoder: Any) -> dict[str, Any]:
    """Swap a nested {place} for {lat, lon[, radius_km]} when the parent's schema has lat and lon children.

    Driven purely by the schema (via mapping["schemas"]); explicit lat/lon are never touched. `geocoder(place)`
    returns (lat, lon, label, kind) where kind is a type string or a radius in km; any failure leaves the place untouched. Never raises.
    """
    out = dict(args)
    for parent, info in mapping.items():
        kids = info.get("schemas") or {}
        nested = out.get(parent)
        if not (isinstance(nested, dict) and "place" in kids and "lat" in kids and "lon" in kids):
            continue
        place = nested.get("place")
        if not isinstance(place, str) or not place.strip() or "lat" in nested or "lon" in nested:
            continue
        try:
            lat, lon, _label, kind = geocoder(place.strip())
            lat, lon = float(lat), float(lon)
        except Exception:  # noqa: BLE001 - the server may still know the place; never fail the call
            continue
        fixed = {k: v for k, v in nested.items() if k != "place"}
        fixed.update(lat=lat, lon=lon)
        if "radius_km" in kids and "radius_km" not in nested:
            km = float(kind) if isinstance(kind, (int, float)) and not isinstance(kind, bool) else \
                _AREA_KM.get(str(kind or "").lower(), _DEFAULT_KM)
            mx = kids["radius_km"].get("maximum")
            if isinstance(mx, (int, float)):
                km = min(km, float(mx))
            fixed["radius_km"] = km
        out[parent] = fixed
    return out
