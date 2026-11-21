"""Mac control tools. Never shell=True; errors are returned as text."""
from __future__ import annotations

import html
import re
import subprocess
from datetime import datetime

from core.tools import tool

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def applescript_quote(text: str) -> str:
    """Return text as a safe AppleScript string literal (including the quotes)."""
    text = _CTRL.sub("", str(text))
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", '" & linefeed & "')
    return f'"{text}"'


def _run(cmd: list[str]) -> tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    except FileNotFoundError:
        return False, f"{cmd[0]} is not available on this system."
    except subprocess.TimeoutExpired:
        return False, "The command timed out."
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
    return True, (proc.stdout or "").strip()


def _osa(script: str) -> tuple[bool, str]:
    return _run(["osascript", "-e", script])


def _valid_name(name: str) -> str | None:
    name = (name or "").strip()
    if not name or name.startswith("-") or len(name) > 100:
        return None
    return name


@tool(
    "open_app",
    "Open (launch or bring to front) a Mac application by name, e.g. Spotify, Safari.",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Application name."}},
        "required": ["name"],
    },
    side_effect="local",
)
def open_app(name: str) -> str:
    app = _valid_name(name)
    if not app:
        return "I need a valid app name."
    ok, out = _run(["open", "-a", app])
    return f"Opened {app}." if ok else f"Couldn't open {app}: {out}"


@tool(
    "quit_app",
    "Quit a running Mac application by name.",
    {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Application name."}},
        "required": ["name"],
    },
    side_effect="local",
)
def quit_app(name: str) -> str:
    app = _valid_name(name)
    if not app:
        return "I need a valid app name."
    ok, out = _osa(f"tell application {applescript_quote(app)} to quit")
    return f"Quit {app}." if ok else f"Couldn't quit {app}: {out}"


@tool(
    "set_volume",
    "Set the Mac output volume from 0 to 100.",
    {
        "type": "object",
        "properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}},
        "required": ["level"],
    },
    side_effect="local",
)
def set_volume(level: int) -> str:
    try:
        lvl = int(round(float(level)))
    except (TypeError, ValueError):
        return "Volume must be a number from 0 to 100."
    if not 0 <= lvl <= 100:
        return "Volume must be between 0 and 100."
    ok, out = _osa(f"set volume output volume {lvl}")
    return f"Volume set to {lvl}." if ok else f"Couldn't set volume: {out}"


@tool("get_volume", "Get the current Mac output volume (0 to 100).", side_effect="none")
def get_volume() -> str:
    ok, out = _osa("output volume of (get volume settings)")
    return f"Volume is {out}." if ok else f"Couldn't read volume: {out}"


@tool("get_datetime", "Get the current local date and time.", side_effect="none")
def get_datetime() -> str:
    return datetime.now().astimezone().strftime("It's %A, %d %B %Y, %H:%M %Z.")


@tool(
    "create_note",
    "Create a new note in Apple Notes.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "body": {"type": "string"},
        },
        "required": ["title", "body"],
    },
    side_effect="local",
)
def create_note(title: str, body: str) -> str:
    title = (title or "").strip() or "Untitled"
    body_html = html.escape(body or "").replace("\n", "<br>")
    note_html = f"<h1>{html.escape(title)}</h1>{body_html}"
    script = (
        'tell application "Notes" to make new note with properties '
        f"{{body:{applescript_quote(note_html)}}}"
    )
    ok, out = _osa(script)
    return f"Created note '{title}'." if ok else f"Couldn't create the note: {out}"
