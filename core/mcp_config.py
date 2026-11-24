"""data/mcp.json: which MCP servers CYNOX launches as plug-ins (Claude-desktop style).

Pure file logic, no MCP SDK import, so the Control app can use it without the server running.
Secrets: env values for names containing KEY/TOKEN/SECRET/HASH/PASSWORD are never returned by the API.
When set through the API they are written to .env and mcp.json keeps a "${NAME}" reference.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path
from typing import Any

from core.mcp_presets import DEFAULT_CONFIRM, OLD_DEFAULT_INCLUDES, make_presets
from core.settings import data_dir

MASK = "••••"
SENSITIVE = re.compile(r"KEY|TOKEN|SECRET|HASH|PASSWORD|PASSWD|CREDENTIAL", re.I)
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
EDITABLE = ("enabled", "include", "confirm", "env", "description", "command", "args")
PRESET_LOCKED = ("command", "args")  # presets keep their pinned launch command


class ConfigError(ValueError):
    """A plain-sentence validation error."""


def config_path() -> Path:
    return data_dir() / "mcp.json"


def default_config() -> dict[str, Any]:
    return {"mcpServers": make_presets()}


def _write(cfg: dict[str, Any]) -> None:
    p = config_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    tmp.replace(p)


def load_config() -> dict[str, Any]:
    """Read mcp.json fresh; create it with the (disabled) presets when missing or unreadable."""
    p = config_path()
    try:
        data = json.loads(p.read_text())
        if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
            cfg = {"mcpServers": {n: _lenient(n, s) for n, s in data["mcpServers"].items() if isinstance(s, dict)}}
            if _migrate_includes(cfg):
                with contextlib.suppress(OSError):
                    _write(cfg)
            return cfg
    except (OSError, ValueError):
        pass
    cfg = default_config()
    _write(cfg)
    return cfg


def _migrate_includes(cfg: dict[str, Any]) -> bool:
    """Replace an untouched OLD preset default include list with the current default. True if anything changed."""
    changed = False
    fresh: dict[str, Any] | None = None
    for name, s in cfg["mcpServers"].items():
        preset = s.get("preset")
        olds = OLD_DEFAULT_INCLUDES.get(preset or "")
        inc = s.get("include")
        if olds and isinstance(inc, list) and frozenset(inc) in olds:
            fresh = fresh or make_presets()
            s["include"] = list(fresh[preset]["include"])
            changed = True
    return changed


def save_config(cfg: dict[str, Any]) -> None:
    _write({"mcpServers": cfg["mcpServers"]})


def _lenient(name: str, s: dict[str, Any]) -> dict[str, Any]:
    """Fill missing fields without raising (a hand-edited file must not crash CYNOX)."""
    return {
        "command": str(s.get("command") or ""),
        "args": [str(a) for a in s.get("args") or []] if isinstance(s.get("args"), list) else [],
        "env": {str(k): str(v) for k, v in (s.get("env") or {}).items()} if isinstance(s.get("env"), dict) else {},
        "enabled": bool(s.get("enabled", False)),
        "include": [str(x) for x in s["include"]] if isinstance(s.get("include"), list) else None,
        "confirm": [str(x) for x in s["confirm"]] if isinstance(s.get("confirm"), list) else None,
        "description": str(s.get("description") or ""),
        "preset": s.get("preset") if isinstance(s.get("preset"), str) else None,
    }


# ---------- validation ----------


def _str_list(v: Any, field: str, allow_none: bool) -> list[str] | None:
    if v is None and allow_none:
        return None
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{field} must be a list of text values" + (" or null." if allow_none else "."))
    return [x.strip() for x in v if x.strip()] if field in ("include", "confirm") else list(v)


def _clean(field: str, v: Any) -> Any:
    if field == "enabled":
        if not isinstance(v, bool):
            raise ConfigError("enabled must be true or false.")
        return v
    if field in ("include", "confirm"):
        return _str_list(v, field, True)
    if field == "args":
        return _str_list(v, field, False)
    if field == "command":
        if not isinstance(v, str) or not v.strip() or "\0" in v or len(v) > 300:
            raise ConfigError("command must be a program name or path.")
        return v.strip()
    if field == "description":
        if not isinstance(v, str):
            raise ConfigError("description must be text.")
        return v.strip()[:600]
    if field == "env":
        if not isinstance(v, dict) or not all(isinstance(k, str) and isinstance(x, (str, type(None))) for k, x in v.items()):
            raise ConfigError("env must be an object of text values.")
        for k in v:
            if not ENV_NAME_RE.match(k):
                raise ConfigError(f"{k!r} is not a valid environment variable name.")
        return v
    raise ConfigError(f"{field} can't be changed.")


def store_secret(name: str, value: str) -> str:
    """Put a secret in .env (never in mcp.json) and return the "${NAME}" reference to store instead."""
    from control import envfile

    envfile.write({name: value})
    os.environ[name] = value
    return "${" + name + "}"


def _merge_env(current: dict[str, str], patch: dict[str, str | None]) -> dict[str, str]:
    out = dict(current)
    for k, v in patch.items():
        if v == MASK:
            continue  # the UI echoed the mask back: keep what we have
        if v is None or v == "":
            if SENSITIVE.search(k) and k in out:
                out[k] = ""  # keep the key listed (preset fields) but blank
            else:
                out.pop(k, None)
            continue
        out[k] = store_secret(k, v) if SENSITIVE.search(k) and not _REF.match(v) else v
    return out


def apply_patch(spec: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Validate a partial update and return the new server dict (the input is not modified)."""
    if not isinstance(patch, dict):
        raise ConfigError("That update wasn't in a form I understand.")
    new = dict(spec)
    for field, value in patch.items():
        if field not in EDITABLE:
            continue
        if field in PRESET_LOCKED and spec.get("preset"):
            continue
        value = _clean(field, value)
        new[field] = _merge_env(spec.get("env") or {}, value) if field == "env" else value
    if not new.get("command"):
        raise ConfigError("command must be a program name or path.")
    return new


def validate_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ConfigError("name must be lowercase letters, digits or underscores, starting with a letter (max 24).")
    return name


# ---------- operations used by both the server and the Control app ----------


def update_plugin(name: str, patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    if name not in cfg["mcpServers"]:
        raise ConfigError(f"There is no plug-in called {name}.")
    cfg["mcpServers"][name] = apply_patch(cfg["mcpServers"][name], patch)
    save_config(cfg)
    return cfg["mcpServers"][name]


def add_plugin(spec: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Add a custom server. It is saved disabled: turn it on deliberately."""
    if not isinstance(spec, dict):
        raise ConfigError("That plug-in wasn't in a form I understand.")
    name = validate_name(spec.get("name"))
    cfg = load_config()
    if name in cfg["mcpServers"]:
        raise ConfigError(f"There is already a plug-in called {name}.")
    base = {"command": "", "args": [], "env": {}, "enabled": False, "include": None, "confirm": None,
            "description": "", "preset": None}
    body = {k: v for k, v in spec.items() if k in EDITABLE and k != "enabled"}
    new = apply_patch(base, body)
    new["enabled"] = False
    cfg["mcpServers"][name] = new
    save_config(cfg)
    return name, new


def remove_plugin(name: str) -> None:
    cfg = load_config()
    spec = cfg["mcpServers"].get(name)
    if spec is None:
        raise ConfigError(f"There is no plug-in called {name}.")
    if spec.get("preset"):
        raise ConfigError("Built-in plug-ins can't be removed, only switched off.")
    del cfg["mcpServers"][name]
    save_config(cfg)


def is_enabled(name: str) -> bool:
    return bool((load_config()["mcpServers"].get(name) or {}).get("enabled"))


# ---------- helpers for launching and for the API ----------


def effective_confirm(spec: dict[str, Any]) -> list[str]:
    c = spec.get("confirm")
    return list(DEFAULT_CONFIRM) if c is None else list(c)


def resolve_env(env: dict[str, str]) -> dict[str, str]:
    """Expand "${NAME}" references from the process environment (.env) and drop empty values."""
    out: dict[str, str] = {}
    for k, v in env.items():
        m = _REF.match(v or "")
        if m:
            v = os.environ.get(m.group(1), "")
        if v:
            out[k] = v
    return out


def public_env(env: dict[str, str]) -> dict[str, str]:
    """Never return secrets: a sensitive name shows MASK when a value is set, "" when it is not."""
    out: dict[str, str] = {}
    for k, v in env.items():
        if SENSITIVE.search(k):
            m = _REF.match(v or "")
            is_set = bool(os.environ.get(m.group(1))) if m else bool(v)
            out[k] = MASK if is_set else ""
        else:
            out[k] = v
    return out


def public_plugin(name: str, spec: dict[str, Any], status: str = "off", error: str = "",
                  tools: list[str] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "description": spec.get("description", ""),
        "preset": spec.get("preset"),
        "enabled": bool(spec.get("enabled")),
        "status": status,
        "error": error,
        "tools": list(tools or []),
        "command": spec.get("command", ""),
        "args": list(spec.get("args") or []),
        "env": public_env(spec.get("env") or {}),
        "include": spec.get("include"),
        "confirm": spec.get("confirm"),
    }


def list_plugins_offline() -> list[dict[str, Any]]:
    return [public_plugin(n, s) for n, s in load_config()["mcpServers"].items()]
