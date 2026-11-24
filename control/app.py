"""CYNOX Control: a small desktop app to run, watch and configure CYNOX.

    uv run cynox-control        (or: python -m control)

A native pywebview window showing control/ui.html. Public methods of `Api` are
callable from the page as window.pywebview.api.<name>(). They never raise:
failures come back as {"ok": false, "error": "<one plain sentence>"}.
"""
from __future__ import annotations

import copy
import functools
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx
import psutil

from control import envfile, world_app
from core.env import env

ROOT = Path(__file__).resolve().parent.parent
UI = Path(__file__).resolve().parent / "ui.html"
PORT = 8765
BASE_URL = f"http://127.0.0.1:{PORT}/"
LOGIN_LABEL = "com.cynox.server"
OLD_LOGIN_LABEL = "com.friday.server"

VOICES: dict[str, str] = {
    "Kore": "firm, confident",
    "Aoede": "breezy, easy-going",
    "Leda": "youthful, clear",
    "Zephyr": "bright, upbeat",
    "Callirrhoe": "easy-going, relaxed",
    "Autonoe": "bright, lively",
    "Despina": "smooth, warm",
    "Erinome": "clear, precise",
    "Laomedeia": "upbeat, friendly",
    "Achernar": "soft, gentle",
    "Gacrux": "mature, steady",
    "Pulcherrima": "forward, expressive",
    "Vindemiatrix": "gentle, calm",
    "Sulafat": "warm, welcoming",
}

DEFAULTS: dict[str, Any] = {
    "name": "Chamupathi",
    "city": "Colombo",
    "latitude": None,
    "longitude": None,
    "timezone": None,
    "call_me": "name",
    "nickname": "",
    "humour": "little",
    "nudges": True,
    "reply_length": "short",
    "extra_instructions": "",
    "voice": "Kore",
    "model": "auto",
    "idle_back_secs": 45,
    "languages": ["en-US"],
    "english_only": True,
    "end_silence_ms": 700,
    "briefing_autoplay": True,
    "briefing_earliest": "05:00",
    "start_at_login": False,
    "tiles": {"calendar": True, "reminders": True, "mac": True, "inbox": True, "weather": True},
    "tools": {"apps": True, "volume": True, "notes": True, "reminders": True, "search": True, "memory": True, "media": True},
    "theme": "night",
}

# One source of truth: the server's defaults (core/settings.py) win, so new settings such as the
# World block appear in Control without a second copy here. The dict above is only a fallback.
try:
    from core.settings import DEFAULTS as _CORE_DEFAULTS

    DEFAULTS = deep_merge(DEFAULTS, _CORE_DEFAULTS) if "deep_merge" in globals() else {**DEFAULTS, **_CORE_DEFAULTS}
except Exception:  # noqa: BLE001
    pass


# ---------- pure helpers (unit-tested) ----------


def data_dir() -> Path:
    d = Path(env("DATA_DIR") or ROOT / "data")
    d.mkdir(parents=True, exist_ok=True)
    return d


def deep_merge(base: dict, patch: dict) -> dict:
    """Return base with patch merged in recursively. Unknown keys in base are kept."""
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def explain_failure(code: int, tail: list[str]) -> str:
    """One plain sentence for why the server stopped by itself."""
    text = "\n".join(tail)
    m = re.search(r"No module named '([\w.]+)'", text)
    if m:
        return f"A Python package is missing ({m.group(1).split('.')[0]}); run uv sync, then start Cynox again."
    if re.search(r"address already in use|Errno 48|Errno 98", text, re.I):
        return "Another program is already using port 8765; close it or stop the other Cynox."
    last = next((x for x in reversed(tail) if re.search(r"Error|Exception|error:", x)), tail[-1] if tail else "")
    last = re.sub(r"^\S*\s*(INFO|ERROR|WARNING|CRITICAL):\s*", "", last.strip())[:160]
    return last if last else f"Cynox stopped unexpectedly (exit code {code})."


def label_for(rec: dict) -> str:
    """Human label for one activity.jsonl record (matches the server's style)."""
    for k in ("label", "summary"):
        if isinstance(rec.get(k), str) and rec[k].strip():
            return rec[k].strip()
    tool = str(rec.get("tool", "")) or "unknown"
    args = rec.get("args") if isinstance(rec.get("args"), dict) else {}
    detail = rec.get("detail")
    if tool in ("open_app", "launch_app"):
        app = args.get("name") or args.get("app") or detail
        if app:
            return f"Opened {app}"
    if tool in ("set_volume",):
        level = args.get("level", args.get("volume", detail))
        if level is not None:
            return f"Set volume to {level}%"
    if tool in ("add_note", "create_note", "take_note"):
        title = args.get("title") or detail
        if title:
            return f'Note "{title}"'
    text = tool.replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def read_activity(limit: int, path: Path | None = None) -> list[dict]:
    p = path or data_dir() / "activity.jsonl"
    rows: list[dict] = []
    try:
        with p.open(encoding="utf-8") as f:
            lines = deque(f, maxlen=limit * 3)
    except OSError:
        return []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        rows.append({"ts": rec.get("ts"), "tool": rec.get("tool"), "ok": bool(rec.get("ok")), "label": label_for(rec)})
    return rows[-limit:][::-1]


def launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LOGIN_LABEL}.plist"


def old_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{OLD_LOGIN_LABEL}.plist"


def _remove_old_launch_agent(domain: str) -> None:
    """Migration: drop the pre-rename com.friday.server agent so two copies never start at login."""
    old = old_launch_agent_path()
    if old.exists():
        subprocess.run(["launchctl", "bootout", domain, str(old)], capture_output=True, check=False)
        old.unlink(missing_ok=True)


def build_launch_agent(root: Path, uv: str) -> dict:
    return {
        "Label": LOGIN_LABEL,
        "ProgramArguments": [uv, "run", "--project", str(root), "cynox"],
        "WorkingDirectory": str(root),
        "RunAtLoad": True,
        "StandardOutPath": str(root / "data" / "friday-login.log"),
        "StandardErrorPath": str(root / "data" / "friday-login.log"),
    }


def set_login_item(enabled: bool) -> None:
    """Install or remove the launch agent. Raises RuntimeError with a plain sentence."""
    path = launch_agent_path()
    domain = f"gui/{os.getuid()}"
    _remove_old_launch_agent(domain)
    if enabled:
        uv = shutil.which("uv")
        if not uv:
            raise RuntimeError("Couldn't find uv on this Mac, so Cynox can't start at login.")
        path.parent.mkdir(parents=True, exist_ok=True)
        (ROOT / "data").mkdir(parents=True, exist_ok=True)
        subprocess.run(["launchctl", "bootout", domain, str(path)], capture_output=True, check=False)
        path.write_bytes(plistlib.dumps(build_launch_agent(ROOT, uv)))
        r = subprocess.run(["launchctl", "bootstrap", domain, str(path)], capture_output=True, check=False)
        if getattr(r, "returncode", 0) not in (0, None):
            raise RuntimeError("Couldn't register Cynox to start at login.")
    else:
        subprocess.run(["launchctl", "bootout", domain, str(path)], capture_output=True, check=False)
        path.unlink(missing_ok=True)


def api_safe(fn: Callable) -> Callable:
    """Never raise to JS: turn exceptions into {"ok": False, "error": ...}."""

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).strip().splitlines()[0][:160] if str(exc).strip() else type(exc).__name__
            return {"ok": False, "error": msg if msg.endswith(".") else msg + "."}

    return wrapper


# ---------- the API object exposed to the page ----------


class Api:
    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._started_at: float | None = None
        self._logs: deque[tuple[int, str]] = deque(maxlen=2000)
        self._seq = 0
        self._lock = threading.Lock()
        self._stopping = False
        self._last_error: str | None = None
        self._models_cache: tuple[float, list[str]] | None = None
        self._world = world_app.WorldApp()
        self._world.on_installed = self._world_sync
        psutil.cpu_percent(None)

    # -- internals --

    def _log(self, line: str) -> None:
        with self._lock:
            self._seq += 1
            self._logs.append((self._seq, line.rstrip()))

    def _child_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _fetch_stats(self, timeout: float = 1.5) -> dict | None:
        try:
            r = httpx.get(f"{BASE_URL}api/stats", timeout=timeout)
            r.raise_for_status()
            data = r.json()
            return data if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001
            return None

    def _listener_pid(self) -> int | None:
        try:
            for c in psutil.net_connections(kind="tcp"):
                if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == PORT and c.pid:
                    return c.pid
        except Exception:  # noqa: BLE001
            pass
        return None

    def _server_pid(self, stats: dict | None) -> int | None:
        if self._child_alive():
            return self._proc.pid  # type: ignore[union-attr]
        pid = (stats or {}).get("pid")
        if isinstance(pid, int):
            return pid
        return self._listener_pid() if stats is not None else None

    def _pump(self, proc: subprocess.Popen) -> None:
        tail: deque[str] = deque(maxlen=40)
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                self._log(line)
                if line.strip():
                    tail.append(line.rstrip())
        except Exception:  # noqa: BLE001
            pass
        code = proc.wait()
        self._log(f"--- Cynox exited (code {code}) ---")
        if code != 0 and not self._stopping and proc is self._proc:
            self._last_error = explain_failure(code, list(tail))

    def _spawn(self) -> subprocess.Popen:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        uv = shutil.which("uv")
        cmd = [uv, "run", "cynox"] if uv else [sys.executable, "-m", "core.server"]
        return subprocess.Popen(
            cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, start_new_session=True,
        )

    def _stop_pid(self, pid: int, group: bool) -> None:
        def send(sig: int) -> None:
            try:
                if group:
                    os.killpg(os.getpgid(pid), sig)
                else:
                    os.kill(pid, sig)
            except ProcessLookupError:
                pass

        send(signal.SIGTERM)
        deadline = time.time() + 5
        while time.time() < deadline:
            if not psutil.pid_exists(pid) or (self._proc and self._proc.pid == pid and self._proc.poll() is not None):
                return
            time.sleep(0.1)
        send(signal.SIGKILL)

    def shutdown(self) -> None:
        """Called when the window closes: stop the server only if we started it."""
        self._world.shutdown()
        if self._child_alive():
            self._stopping = True
            self._stop_pid(self._proc.pid, group=True)  # type: ignore[union-attr]

    # -- status / lifecycle --

    @api_safe
    def status(self) -> dict:
        alive = self._child_alive()
        stats = self._fetch_stats()
        running = alive or stats is not None
        pid = self._server_pid(stats) if running else None
        uptime = None
        if alive and self._started_at:
            uptime = int(time.time() - self._started_at)
        elif stats and isinstance(stats.get("uptime_s"), (int, float)):
            uptime = int(stats["uptime_s"])
        provider = stats.get("provider") if stats else None
        return {
            "running": running,
            "pid": pid,
            "port": PORT,
            "url": BASE_URL,
            "uptime_s": uptime if running else None,
            "provider": provider if provider in ("gemini", "mock") else None,
            "last_error": None if running else self._last_error,
        }

    @api_safe
    def start(self) -> dict:
        if self._child_alive() or self._fetch_stats() is not None:
            return self.status()
        self._last_error = None
        self._stopping = False
        self._world_auto_start()
        self._proc = self._spawn()
        self._started_at = time.time()
        self._log("--- starting Cynox ---")
        threading.Thread(target=self._pump, args=(self._proc,), daemon=True).start()
        time.sleep(0.4)
        return self.status()

    @api_safe
    def stop(self) -> dict:
        self._world_auto_stop()
        if self._child_alive():
            self._stopping = True
            self._stop_pid(self._proc.pid, group=True)  # type: ignore[union-attr]
        else:
            stats = self._fetch_stats()
            if stats is not None:
                pid = self._server_pid(stats)
                if pid is None:
                    return {**self.status(), "ok": False, "error": "Cynox was started elsewhere and I can't tell which process it is."}
                self._stopping = True
                self._stop_pid(pid, group=False)
        self._last_error = None
        time.sleep(0.2)
        return self.status()

    @api_safe
    def restart(self) -> dict:
        self.stop()
        for _ in range(30):
            if self._fetch_stats(0.3) is None:
                break
            time.sleep(0.2)
        return self.start()

    def _wait_up(self, seconds: float = 15) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if self._fetch_stats(1.0) is not None:
                return True
            if self._proc is not None and self._proc.poll() is not None:
                return False
            time.sleep(0.3)
        return False

    @api_safe
    def open_friday(self, brief: bool = False) -> dict:
        if not (self._child_alive() or self._fetch_stats() is not None):
            self.start()
        if not self._wait_up():
            return {"ok": False, "error": self._last_error or "Cynox didn't start in time."}
        subprocess.Popen(["open", BASE_URL + ("?brief=1" if brief else "")])
        return {"ok": True}

    # -- stats / services --

    @api_safe
    def stats(self) -> dict:
        server = self._fetch_stats()
        pid = self._server_pid(server) if (server is not None or self._child_alive()) else None
        battery = None
        try:
            b = psutil.sensors_battery()
            if b is not None:
                battery = {"percent": int(round(b.percent)), "charging": bool(b.power_plugged)}
        except Exception:  # noqa: BLE001
            pass
        f_cpu = f_mem = None
        if pid:
            try:
                p = psutil.Process(pid)
                procs = [p, *p.children(recursive=True)]
                f_cpu = round(sum(x.cpu_percent(None) for x in procs), 1)
                f_mem = round(sum(x.memory_info().rss for x in procs) / 1e6, 1)
            except Exception:  # noqa: BLE001
                f_cpu = f_mem = None
        out: dict[str, Any] = {
            "server": server,
            "system": {
                "cpu_percent": int(round(psutil.cpu_percent(None))),
                "memory_percent": int(round(psutil.virtual_memory().percent)),
                "battery": battery,
                "friday_cpu": f_cpu,
                "friday_mem_mb": f_mem,
            },
        }
        if server is None:
            out["recent_actions"] = [r["label"] for r in read_activity(10)]
        return out

    @api_safe
    def services(self) -> dict:
        key = bool(envfile.read().get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY"))
        running = self._child_alive() or self._fetch_stats() is not None
        if not key:
            gem = {"status": "no_key", "detail": "No API key yet"}
        elif running:
            gem = {"status": "ok", "detail": "Connected"}
        else:
            gem = {"status": "stopped", "detail": "Key saved; Cynox is stopped"}

        def perm(kind: str) -> dict:
            try:
                from mcp_servers.dashboard import calendar

                s = calendar.auth_status(kind)
            except Exception:  # noqa: BLE001
                return {"status": "error", "detail": "Couldn't check"}
            detail = {
                "ok": "Allowed",
                "needs_permission": "Needs your permission",
                "denied": "Blocked in System Settings",
            }.get(s, "Couldn't check")
            return {"status": s, "detail": detail}

        try:
            from mcp_servers.dashboard import weather

            w = weather.get_weather()
            if w.get("status") == "ok":
                weather_s = {"status": "ok", "detail": f"{w['temp']}° · {w['city']}"}
            else:
                weather_s = {"status": "error", "detail": "Weather unavailable"}
        except Exception:  # noqa: BLE001
            weather_s = {"status": "error", "detail": "Weather unavailable"}
        return {"gemini": gem, "calendar": perm("events"), "reminders": perm("reminders"), "weather": weather_s}

    @api_safe
    def request_permission(self, kind: str) -> dict:
        if kind not in ("events", "reminders"):
            return {"ok": False, "error": "Unknown permission."}
        if self._child_alive() or self._fetch_stats() is not None:
            r = httpx.post(f"{BASE_URL}api/permissions/{kind}", timeout=70)
            r.raise_for_status()
            return r.json()
        from mcp_servers.dashboard import calendar

        box: dict[str, str] = {}
        t = threading.Thread(target=lambda: box.update(s=calendar.request_access(kind)), daemon=True)
        t.start()
        t.join(70)
        return {"status": box.get("s", "error")}

    # -- settings --

    def _settings_path(self) -> Path:
        return data_dir() / "settings.json"

    def _read_raw_settings(self) -> dict:
        p = self._settings_path()
        if not p.exists():
            try:
                from core import settings as core_settings

                loader = getattr(core_settings, "load_settings", None) or getattr(core_settings, "load", None)
                if loader:
                    loader()
            except Exception:  # noqa: BLE001
                pass
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @api_safe
    def get_settings(self) -> dict:
        return {"settings": deep_merge(DEFAULTS, self._read_raw_settings())}

    @api_safe
    def save_settings(self, partial: dict) -> dict:
        if not isinstance(partial, dict):
            return {"ok": False, "error": "Those settings weren't in a form I understand."}
        raw = self._read_raw_settings()
        before = deep_merge(DEFAULTS, raw)
        patch = dict(partial)
        if "languages" in patch:
            langs = patch["languages"]
            if not isinstance(langs, list) or not 1 <= len(langs) <= 4 or not all(
                isinstance(x, str) and re.match(r"^[a-z]{2,3}-[A-Z]{2}$", x.strip()) for x in langs
            ):
                return {"ok": False, "error": "Languages must be 1 to 4 codes like en-US."}
            patch["languages"] = [x.strip() for x in langs]
        if "end_silence_ms" in patch:
            v = patch["end_silence_ms"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 300 <= v <= 2000:
                return {"ok": False, "error": "Wait time must be between 300 and 2000 ms."}
            patch["end_silence_ms"] = int(v)
        if "english_only" in patch and not isinstance(patch["english_only"], bool):
            return {"ok": False, "error": "English only must be on or off."}
        if "city" in patch and str(patch["city"]).strip() != str(before.get("city", "")).strip():
            patch["latitude"] = patch["longitude"] = patch["timezone"] = None
        merged = deep_merge(raw, patch)
        after = deep_merge(DEFAULTS, merged)
        if bool(before.get("start_at_login")) != bool(after.get("start_at_login")):
            set_login_item(bool(after["start_at_login"]))
        self._settings_path().write_text(json.dumps(merged, indent=2), encoding="utf-8")
        if "world" in patch:
            self._world_sync()
        running = self._child_alive() or self._fetch_stats() is not None
        changed = before.get("voice") != after.get("voice") or before.get("model") != after.get("model") or any(before.get(k) != after.get(k) for k in ("languages", "english_only", "end_silence_ms"))
        return {"settings": after, "restart_needed": bool(running and changed)}

    # -- API key --

    @api_safe
    def key_status(self) -> dict:
        key = envfile.read().get("GEMINI_API_KEY", "")
        return {"set": bool(key), "masked": envfile.mask(key)}

    @api_safe
    def set_key(self, key: str) -> dict:
        key = (key or "").strip()
        if not envfile.looks_like_google_key(key):
            return {"ok": False, "error": "That doesn't look like an API key. Copy the whole key from Google AI Studio and paste it again."}
        verdict = envfile.check_key(key)
        if verdict == "invalid":
            return {"ok": False, "error": "Google says that key isn't valid. Check you copied all of it, or create a new one in AI Studio."}
        envfile.write({"GEMINI_API_KEY": key})
        self._models_cache = None
        running = self._child_alive() or self._fetch_stats() is not None
        return {**self.key_status(), "ok": True, "verified": verdict == "ok", "restart_needed": running}

    # -- voices / models --

    @api_safe
    def voices(self) -> dict:
        return {"voices": list(VOICES), "descriptions": dict(VOICES)}

    @api_safe
    def models(self) -> list:
        key = envfile.read().get("GEMINI_API_KEY", "")
        if not key:
            return ["auto"]
        if self._models_cache and time.time() - self._models_cache[0] < 600:
            return list(self._models_cache[1])

        def fetch() -> list[str]:
            from google import genai

            client = genai.Client(api_key=key, http_options=genai.types.HttpOptions(api_version="v1beta"))
            return sorted(
                m.name.removeprefix("models/") for m in client.models.list() if "native-audio" in (m.name or "")
            )

        ex = ThreadPoolExecutor(max_workers=1)
        try:
            found = ex.submit(fetch).result(timeout=5)
        except (FutureTimeout, Exception):  # noqa: BLE001
            found = []
        finally:
            ex.shutdown(wait=False)
        # Live models usually aren't listed for AI Studio keys, so always offer the known ones.
        from voice.gemini_live import KNOWN_LIVE_MODELS

        result = ["auto", *dict.fromkeys([*KNOWN_LIVE_MODELS, *found])]
        self._models_cache = (time.time(), result)
        return result

    @api_safe
    def preview_voice(self, voice: str) -> dict:
        if voice not in VOICES:
            return {"ok": False, "error": "Couldn't preview that voice: unknown voice."}
        key = envfile.read().get("GEMINI_API_KEY", "")
        if not key:
            return {"ok": False, "error": "Couldn't preview that voice: add your API key first."}
        name = self.get_settings().get("settings", {}).get("name") or "there"
        text = f"Hi {name}, I'm Cynox. Ready when you are."
        box: dict[str, Any] = {}

        def work() -> None:
            try:
                from google import genai
                from google.genai import types

                client = genai.Client(api_key=key, http_options=genai.types.HttpOptions(api_version="v1beta"))
                names = [m.name.removeprefix("models/") for m in client.models.list() if (m.name or "").endswith("-tts") or "-tts" in (m.name or "")]
                model = "gemini-2.5-flash-preview-tts" if not names or "gemini-2.5-flash-preview-tts" in names else sorted(names)[-1]
                resp = client.models.generate_content(
                    model=model,
                    contents=text,
                    config=types.GenerateContentConfig(
                        response_modalities=["AUDIO"],
                        speech_config=types.SpeechConfig(
                            voice_config=types.VoiceConfig(
                                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
                            )
                        ),
                    ),
                )
                pcm = resp.candidates[0].content.parts[0].inline_data.data
                fd, path = tempfile.mkstemp(suffix=".wav", prefix="friday-voice-")
                os.close(fd)
                with wave.open(path, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(24000)
                    w.writeframes(pcm)
                subprocess.run(["afplay", path], check=False)
                Path(path).unlink(missing_ok=True)
                box["ok"] = True
            except Exception as exc:  # noqa: BLE001
                reason = str(exc).splitlines()[0][:100] if str(exc) else "unknown error"
                box["error"] = f"Couldn't preview that voice: {reason}"

        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(60)
        if box.get("ok"):
            return {"ok": True}
        return {"ok": False, "error": box.get("error", "Couldn't preview that voice: it took too long.")}

    # -- logs / activity / files --

    @api_safe
    def logs(self, since: int = 0) -> dict:
        since = int(since or 0)
        if not self._child_alive() and not self._logs and self._fetch_stats() is not None:
            lines = ["Logs aren't available because Cynox was started outside this app."] if since == 0 else []
            return {"lines": lines, "next": since}
        with self._lock:
            rows = [(i, s) for i, s in self._logs if i > since]
        return {"lines": [s for _, s in rows], "next": rows[-1][0] if rows else since}

    @api_safe
    def recent_activity(self) -> dict:
        return {"items": read_activity(50)}

    # -- memory (reads the db directly, works while the server is stopped) --

    @api_safe
    def memory(self, q: str = "", limit: int = 100) -> dict:
        from mcp_servers.memory import store

        limit = max(1, min(int(limit), 500))
        return {"items": store.search(q, limit) if str(q).strip() else store.list_facts(limit)}

    @api_safe
    def memory_add(self, text: str) -> dict:
        from mcp_servers.memory import store

        return {"item": store.add(str(text), source="user")}

    @api_safe
    def memory_update(self, id: int, partial: dict) -> dict:
        from mcp_servers.memory import store

        row = store.get(int(id))
        if row is None:
            return {"ok": False, "error": "I couldn't find that memory."}
        if "text" in partial:
            row = store.update(int(id), str(partial["text"]))
        if "pinned" in partial:
            row = store.pin(int(id), bool(partial["pinned"]))
        return {"item": row}

    @api_safe
    def memory_delete(self, id: int) -> dict:
        from mcp_servers.memory import store

        return {"ok": store.delete(int(id))}

    # -- schedule and routines (persisted in data/schedule.json) --

    @api_safe
    def schedule(self) -> dict:
        from mcp_servers.scheduler import api as sched

        return sched.schedule_view()

    @api_safe
    def cancel_schedule(self, id: str) -> dict:
        from mcp_servers.scheduler import api as sched

        return {"ok": sched.cancel_item(str(id))}

    @api_safe
    def routines(self) -> dict:
        from mcp_servers.scheduler import store as sched_store

        return {"routines": sched_store.load()["routines"]}

    @api_safe
    def save_routine(self, spec: dict) -> dict:
        """Create a routine, or update it when spec has an existing id."""
        from mcp_servers.scheduler import api as sched

        if not isinstance(spec, dict):
            return {"ok": False, "error": "That routine wasn't in a form I understand."}
        if spec.get("id"):
            r = sched.update_routine(str(spec["id"]), spec)
            if r is None:
                return {"ok": False, "error": "I couldn't find that routine."}
            return {"routine": r}
        return {"routine": sched.create_routine(spec)}

    @api_safe
    def delete_routine(self, id: str) -> dict:
        from mcp_servers.scheduler import api as sched

        return {"ok": sched.delete_routine(str(id))}

    @api_safe
    def open_path(self, which: str) -> dict:
        target = {"data": data_dir(), "env": envfile.ENV}.get(which)
        if target is None:
            return {"ok": False, "error": "I don't know that location."}
        if which == "env" and not target.exists():
            envfile._ensure()
        subprocess.Popen(["open", "-R", str(target)] if target.exists() else ["open", str(target.parent)])
        return {"ok": True}

    # -- World globe (God's Eye View) --

    def _world_wanted(self) -> bool:
        w = self._read_raw_settings().get("world")
        return isinstance(w, dict) and bool(w.get("enabled")) and bool(w.get("globe"))

    def _world_sync(self) -> None:
        """Keep the "world" plug-in in step with settings: on only when enabled, globe on and installed."""
        from core import mcp_config

        want = self._world_wanted() and self._world.installed()
        cfg = mcp_config.load_config()
        fresh = mcp_config.default_config()["mcpServers"]["world"]
        cur = cfg["mcpServers"].get("world")
        if cur is None:
            cur = {**fresh, "enabled": False}
            cfg["mcpServers"]["world"] = cur
        # the install folder may have moved (CYNOX_WORLD_DIR): the preset's launch command follows it
        cur["command"], cur["args"] = fresh["command"], fresh["args"]
        if not cur.get("include"):
            cur["include"] = fresh["include"]
        mcp_config.save_config(cfg)
        if bool(cur.get("enabled")) != want:
            self.set_plugin("world", {"enabled": want})

    def _world_auto_start(self) -> None:
        try:
            self._world_sync()
            if self._world_wanted() and self._world.installed():
                self._world.start()
        except Exception as exc:  # noqa: BLE001
            self._world._log(f"Couldn't start the globe: {exc}")

    def _world_auto_stop(self) -> None:
        try:
            self._world.shutdown()
        except Exception:  # noqa: BLE001
            pass

    @api_safe
    def world_status(self) -> dict:
        return self._world.status()

    @api_safe
    def world_install(self) -> dict:
        return self._world.install()

    @api_safe
    def world_start(self) -> dict:
        try:
            st = self._world.start()
        except world_app.WorldError as exc:
            return {"ok": False, "error": str(exc)}
        return st

    @api_safe
    def world_stop(self) -> dict:
        try:
            return self._world.stop()
        except world_app.WorldError as exc:
            return {"ok": False, "error": str(exc)}

    @api_safe
    def world_update(self) -> dict:
        """Moves the pin to upstream's latest commit. The UI asks the user first."""
        try:
            return self._world.update()
        except world_app.WorldError as exc:
            return {"ok": False, "error": str(exc)}

    @api_safe
    def world_logs(self, since: int = 0) -> dict:
        return self._world.logs(since)

    # -- plug-ins (MCP hub): proxied to the running server, otherwise edits data/mcp.json directly --

    def _plugin_proxy(self, method: str, path: str = "", body: Any = None) -> Any:
        """The server's JSON answer, or None when Cynox isn't running. HTTP errors become {"ok": False, ...}."""
        if self._fetch_stats() is None:
            return None
        r = httpx.request(method, f"{BASE_URL}api/plugins{path}", json=body, timeout=45)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = None
            return {"ok": False, "error": str(detail or "Cynox couldn't do that.")}
        return r.json()

    @api_safe
    def plugins(self) -> Any:
        from core import mcp_config

        got = self._plugin_proxy("GET")
        return got if got is not None else mcp_config.list_plugins_offline()

    @api_safe
    def set_plugin(self, name: str, partial: dict) -> dict:
        from core import mcp_config

        got = self._plugin_proxy("PUT", "/" + quote(str(name), safe=""), partial)
        if got is not None:
            return got
        try:
            spec = mcp_config.update_plugin(str(name), partial)
        except mcp_config.ConfigError as exc:
            return {"ok": False, "error": str(exc)}
        return mcp_config.public_plugin(str(name), spec)

    @api_safe
    def add_plugin(self, spec: dict) -> dict:
        from core import mcp_config

        got = self._plugin_proxy("POST", "", spec)
        if got is not None:
            return got
        try:
            name, new = mcp_config.add_plugin(spec)
        except mcp_config.ConfigError as exc:
            return {"ok": False, "error": str(exc)}
        return mcp_config.public_plugin(name, new)

    @api_safe
    def remove_plugin(self, name: str) -> dict:
        from core import mcp_config

        got = self._plugin_proxy("DELETE", "/" + quote(str(name), safe=""))
        if got is not None:
            return got
        try:
            mcp_config.remove_plugin(str(name))
        except mcp_config.ConfigError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True}


# ---------- entry point ----------


def main() -> None:
    import webview  # lazy: importing this module must not need a display

    api = Api()
    window = webview.create_window(
        "CYNOX Control",
        url=str(UI),
        js_api=api,
        width=1100,
        height=760,
        min_size=(900, 620),
        background_color="#16070F",
    )
    window.events.closed += api.shutdown
    webview.start()
    api.shutdown()


if __name__ == "__main__":
    main()
