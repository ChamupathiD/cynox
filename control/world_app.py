"""Manage a local God's Eye View install (the "World" globe) for CYNOX Control.

CYNOX does not copy the project's code: it clones the user's own copy from GitHub at a pinned commit,
installs its locked dependencies and runs its dev server on localhost only. See THIRD_PARTY.md.

Location : ~/Library/Application Support/CYNOX/gods-eye-view   (override: CYNOX_WORLD_DIR)
Install  : git init + fetch --depth 1 <PINNED_SHA> + checkout, `npm ci` (never `npm install`), `npm run build:panel`
Run      : `npm run dev` bound to 127.0.0.1:4173 in its own process group; healthy = HTTP 200 on /
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import httpx

from core.mcp_presets import world_dir

REPO_URL = "https://github.com/bilawalsidhu/gods-eye-view.git"
# Upstream default-branch HEAD, resolved 2026-11-24. update() moves it only when the user asks.
PINNED_SHA = "841f26a0a83bec7875100730c5428884b024290c"
PINNED_DATE = "2026-11-24"
HOST = "127.0.0.1"
PORT = 4173
URL = f"http://localhost:{PORT}"
HEALTH_URL = f"http://{HOST}:{PORT}/"
MARKER = ".cynox-installed"
PIN_FILE = ".cynox-pin"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
EXTRA_PATH = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]


# ---------- pure helpers ----------


def parse_node_version(text: str) -> tuple[int, int, int] | None:
    m = re.search(r"v?(\d+)\.(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def node_check(version: tuple[int, int, int] | None) -> tuple[bool, str]:
    """(ok, note). Upstream supports 24.14+ or 26.x; older patch levels work but miss security fixes."""
    if version is None:
        return False, "Node 24.14 or newer (or Node 26) is needed, and I couldn't find Node on this Mac."
    major, minor, patch = version
    v = f"{major}.{minor}.{patch}"
    if major == 24 and (minor, patch) >= (14, 0):
        if (minor, patch) < (22, 1):
            return True, f"Node {v} works, but 24.22.1 or newer has recent security fixes."
        return True, ""
    if major == 26:
        if (minor, patch) < (12, 1):
            return True, f"Node {v} works, but 26.12.1 or newer has recent security fixes."
        return True, ""
    if major == 25:
        return False, "Node 25 is end-of-life; use Node 24.14 or newer, or Node 26."
    return False, f"Node 24.14 or newer (or Node 26) is needed; this Mac has {v}."


def _env() -> dict[str, str]:
    e = dict(os.environ)
    parts = [p for p in e.get("PATH", "").split(":") if p]
    for extra in EXTRA_PATH:
        if extra not in parts:
            parts.append(extra)
    e["PATH"] = ":".join(parts)
    # Upstream's dev tooling pulls puppeteer, which would download a ~200 MB Chrome; the globe doesn't need it.
    e.setdefault("PUPPETEER_SKIP_DOWNLOAD", "1")
    e.setdefault("PUPPETEER_SKIP_CHROMIUM_DOWNLOAD", "1")
    return e


def mcp_script() -> str:
    return str(world_dir() / "server" / "mcp" / "stdio.js")


class WorldError(RuntimeError):
    """A plain one-sentence failure."""


class WorldApp:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._logs: deque[tuple[int, str]] = deque(maxlen=500)
        self._seq = 0
        self._installing = False
        self._error: str | None = None
        self._proc: subprocess.Popen | None = None
        self._stopping = False
        self.on_installed: Any = None  # optional callback after a successful install or update

    # -- logging --

    def _log(self, line: str) -> None:
        line = line.rstrip()
        if not line:
            return
        with self._lock:
            self._seq += 1
            self._logs.append((self._seq, line[:400]))

    def logs(self, since: int = 0) -> dict:
        with self._lock:
            rows = [(i, s) for i, s in self._logs if i > int(since or 0)]
        return {"lines": [s for _, s in rows], "next": rows[-1][0] if rows else int(since or 0)}

    # -- state --

    def directory(self) -> Path:
        return world_dir()

    def installed(self) -> bool:
        d = self.directory()
        return (d / MARKER).exists() and (d / "node_modules").is_dir() and (d / "server" / "mcp" / "stdio.js").exists()

    def pinned_sha(self) -> str:
        try:
            s = (self.directory() / PIN_FILE).read_text().strip()
            if SHA_RE.match(s):
                return s
        except OSError:
            pass
        return PINNED_SHA

    def installed_sha(self) -> str | None:
        try:
            return (self.directory() / MARKER).read_text().strip() or None
        except OSError:
            return None

    def node_version(self) -> str | None:
        try:
            r = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=10, env=_env(), check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        v = parse_node_version(r.stdout)
        return ".".join(map(str, v)) if v else None

    def healthy(self, timeout: float = 0.8) -> bool:
        try:
            return httpx.get(HEALTH_URL, timeout=timeout).status_code == 200
        except Exception:  # noqa: BLE001
            return False

    def _child_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def status(self) -> dict:
        installed = self.installed()
        healthy = self.healthy()
        running = healthy or self._child_alive()
        if self._installing:
            st = "installing"
        elif running and installed:
            st = "running"
        elif self._error and not installed:
            st = "error"
        elif installed:
            st = "installed"
        else:
            st = "not_installed"
        nv = self.node_version()
        node_ok, note = node_check(parse_node_version(nv or ""))
        with self._lock:
            tail = [s for _, s in list(self._logs)[-12:]]
        return {
            "installed": installed,
            "status": st,
            "running": bool(running and installed),
            "url": URL,
            "node_version": nv,
            "node_ok": node_ok,
            "node_note": note,
            "pinned_sha": self.pinned_sha(),
            "pinned_date": PINNED_DATE if self.pinned_sha() == PINNED_SHA else None,
            "installed_sha": self.installed_sha(),
            "error": self._error if st == "error" or (self._error and not running) else None,
            "log_tail": tail,
        }

    # -- running subprocesses with streamed output --

    def _run(self, cmd: list[str], cwd: Path, label: str) -> None:
        self._log(f"$ {' '.join(cmd)}")
        try:
            p = subprocess.Popen(
                cmd, cwd=str(cwd), env=_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
        except OSError as exc:
            raise WorldError(f"{label} failed: couldn't run {cmd[0]} ({exc.strerror or exc}).") from exc
        last = ""
        for line in p.stdout or []:
            self._log(line)
            if line.strip():
                last = line.strip()
        code = p.wait()
        if code != 0:
            raise WorldError(f"{label} failed: {last[:140] or f'exit code {code}'}.")

    # -- install / update --

    def _check_prereqs(self) -> None:
        nv = self.node_version()
        ok, note = node_check(parse_node_version(nv or ""))
        if not ok:
            raise WorldError(note)
        if note:
            self._log("note: " + note)
        if not shutil.which("git", path=_env()["PATH"]):
            raise WorldError("git isn't installed, so I can't download the globe.")
        if not shutil.which("npm", path=_env()["PATH"]):
            raise WorldError("npm isn't installed (it comes with Node).")

    def _do_install(self, sha: str) -> None:
        d = self.directory()
        d.mkdir(parents=True, exist_ok=True)
        if not (d / ".git").exists():
            self._run(["git", "init", "-q"], d, "git init")
            self._run(["git", "remote", "add", "origin", REPO_URL], d, "git remote")
        self._run(["git", "fetch", "--depth", "1", "origin", sha], d, "git fetch")
        self._run(["git", "checkout", "-q", "-f", "--detach", "FETCH_HEAD"], d, "git checkout")
        self._run(["npm", "ci", "--no-fund"], d, "npm ci")
        self._run(["npm", "run", "build:panel"], d, "npm run build:panel")
        (d / MARKER).write_text(sha + "\n")
        self._log("--- God's Eye View is installed ---")

    def _worker(self, sha: str, new_pin: bool) -> None:
        try:
            self._check_prereqs()
            self._do_install(sha)
            if new_pin:
                (self.directory() / PIN_FILE).write_text(sha + "\n")
            self._error = None
            if self.on_installed:
                try:
                    self.on_installed()
                except Exception:  # noqa: BLE001
                    pass
        except WorldError as exc:
            self._error = str(exc)
            self._log("ERROR: " + self._error)
        except Exception as exc:  # noqa: BLE001
            self._error = f"Install failed: {str(exc).splitlines()[0][:120] if str(exc) else type(exc).__name__}."
            self._log("ERROR: " + self._error)
        finally:
            self._installing = False

    def _begin(self, sha: str, new_pin: bool) -> bool:
        with self._lock:
            if self._installing:
                return False
            self._installing = True
            self._error = None
        t = threading.Thread(target=self._worker, args=(sha, new_pin), daemon=True)
        self._thread = t
        t.start()
        return True

    def install(self) -> dict:
        """Idempotent: does nothing when already installed at the pin or already installing."""
        if self._installing or (self.installed() and self.installed_sha() == self.pinned_sha()):
            return self.status()
        self._begin(self.pinned_sha(), new_pin=False)
        return self.status()

    def latest_upstream(self) -> str:
        try:
            r = subprocess.run(["git", "ls-remote", REPO_URL, "HEAD"], capture_output=True, text=True, timeout=30, env=_env(), check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorldError("Couldn't reach GitHub to check for a newer version.") from exc
        sha = (r.stdout.split() or [""])[0]
        if r.returncode != 0 or not SHA_RE.match(sha):
            raise WorldError("Couldn't reach GitHub to check for a newer version.")
        return sha

    def update(self) -> dict:
        """Move the pin to upstream's current HEAD and reinstall. Call only after the user confirms."""
        if self._installing:
            return self.status()
        sha = self.latest_upstream()
        if sha == self.pinned_sha() and self.installed_sha() == sha:
            self._log("Already on the latest version.")
            return self.status()
        if self._child_alive() or self.healthy():
            self.stop()
        self._begin(sha, new_pin=True)
        return self.status()

    # -- run / stop --

    def start(self) -> dict:
        if not self.installed():
            raise WorldError("The globe isn't installed yet.")
        if self._child_alive() or self.healthy():
            return self.status()
        ok, note = node_check(parse_node_version(self.node_version() or ""))
        if not ok:
            raise WorldError(note)
        self._error = None
        self._stopping = False
        cmd = ["npm", "run", "dev", "--", "--host", HOST, "--port", str(PORT), "--strictPort"]
        self._log("$ " + " ".join(cmd))
        self._proc = subprocess.Popen(
            cmd, cwd=str(self.directory()), env=_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, start_new_session=True,
        )
        threading.Thread(target=self._pump, args=(self._proc,), daemon=True).start()
        return self.status()

    def _pump(self, proc: subprocess.Popen) -> None:
        tail: deque[str] = deque(maxlen=20)
        try:
            for line in proc.stdout or []:
                self._log(line)
                if line.strip():
                    tail.append(line.strip())
        except Exception:  # noqa: BLE001
            pass
        code = proc.wait()
        self._log(f"--- globe exited (code {code}) ---")
        if code != 0 and not self._stopping and proc is self._proc:
            last = next((x for x in reversed(tail) if re.search(r"error|in use|EADDRINUSE", x, re.I)), tail[-1] if tail else "")
            if re.search(r"in use|EADDRINUSE", last, re.I):
                self._error = f"Port {PORT} is already in use by another program."
            else:
                self._error = f"The globe stopped unexpectedly: {last[:120]}." if last else f"The globe stopped unexpectedly (exit code {code})."

    def stop(self) -> dict:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            self._stopping = True
            try:
                pgid = os.getpgid(proc.pid)
            except ProcessLookupError:
                pgid = None
            self._signal(pgid, proc.pid, signal.SIGTERM)
            deadline = time.time() + 5
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.1)
            if proc.poll() is None:
                self._signal(pgid, proc.pid, signal.SIGKILL)
        elif self.healthy():
            raise WorldError("The globe was started outside CYNOX, so I won't stop it.")
        return self.status()

    @staticmethod
    def _signal(pgid: int | None, pid: int, sig: int) -> None:
        try:
            if pgid is not None:
                os.killpg(pgid, sig)
            else:
                os.kill(pid, sig)
        except ProcessLookupError:
            pass

    def shutdown(self) -> None:
        if self._child_alive():
            try:
                self.stop()
            except WorldError:
                pass
