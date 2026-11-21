"""Media tools: system media keys, now playing, music, YouTube and radio. Never raise into the session."""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

import httpx

from core.tools import tool
from mcp_servers.mac_ctl.tools import _osa, _run, applescript_quote

log = logging.getLogger("media")

NX_KEYTYPE = {"play": 16, "pause": 16, "toggle": 16, "next": 17, "previous": 18}
ACTIONS = ("play", "pause", "toggle", "next", "previous")
RADIO_FALLBACK = "https://de1.api.radio-browser.info"
HTTP_TIMEOUT = 8
_SPOTIFY_URI = re.compile(r"^spotify:(track|album|playlist|artist|episode|show):[A-Za-z0-9]+$")
_SPOTIFY_URL = re.compile(r"^https?://open\.spotify\.com/(?:intl-[a-z]+/)?(track|album|playlist|artist|episode|show)/([A-Za-z0-9]+)")
_radio: dict[str, Any] = {"app": None, "name": None}


# ---------- media keys ----------


def media_key_data1(key: int, down: bool) -> int:
    """data1 field of an NX_SYSDEFINED media key event."""
    return (key << 16) | ((0xA if down else 0xB) << 8)


def _post_media_key(key: int) -> None:
    """Post a key-down then key-up system media key event (needs pyobjc)."""
    import Quartz
    from AppKit import NSEvent

    for down in (True, False):
        ev = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14,  # NSEventTypeSystemDefined
            (0, 0),
            0xA00 if down else 0xB00,
            0,
            0,
            None,
            8,  # NX_SUBTYPE_AUX_CONTROL_BUTTONS
            media_key_data1(key, down),
            -1,
        )
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev.CGEvent())


@tool(
    "media_control",
    "Play, pause, toggle, skip to next or go to previous on whatever is playing (Spotify, Music or YouTube in a browser).",
    {
        "type": "object",
        "properties": {"action": {"type": "string", "enum": list(ACTIONS)}},
        "required": ["action"],
    },
    side_effect="local",
)
def media_control(action: str) -> str:
    action = (action or "").strip().lower()
    if action not in NX_KEYTYPE:
        return "I can play, pause, toggle, skip to next or go to previous."
    try:
        _post_media_key(NX_KEYTYPE[action])
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't send the media key: {exc}"
    return {"play": "Playing.", "pause": "Paused.", "toggle": "Toggled playback.", "next": "Skipped to the next track.", "previous": "Went back a track."}[action]


# ---------- now playing ----------

_NOW_SCRIPT = """
set out to ""
if application "Spotify" is running then
  tell application "Spotify"
    if player state is not stopped then set out to "Spotify|" & (player state as text) & "|" & (name of current track) & "|" & (artist of current track)
  end tell
end if
if out is "" and application "Music" is running then
  tell application "Music"
    if player state is not stopped then set out to "Music|" & (player state as text) & "|" & (name of current track) & "|" & (artist of current track)
  end tell
end if
return out
"""


def parse_now_playing(raw: str) -> str:
    parts = (raw or "").strip().split("|")
    if len(parts) < 4:
        return "I can't tell what's playing in the browser."
    app, state, track, artist = parts[0], parts[1], parts[2], "|".join(parts[3:])
    verb = "playing" if state == "playing" else state
    return f"{track} by {artist} on {app} ({verb})."


@tool("now_playing", "Say what is playing in Spotify or Music.", side_effect="none")
def now_playing() -> str:
    ok, out = _osa(_NOW_SCRIPT)
    if not ok:
        return "I can't tell what's playing in the browser."
    return parse_now_playing(out)


# ---------- play_music ----------


def _spotify_uri(query: str) -> str | None:
    q = query.strip()
    if _SPOTIFY_URI.match(q):
        return q
    m = _SPOTIFY_URL.match(q)
    return f"spotify:{m.group(1)}:{m.group(2)}" if m else None


def _is_running(app: str) -> bool:
    ok, out = _osa(f"application {applescript_quote(app)} is running")
    return ok and out.strip().lower() == "true"


def _play_spotify(query: str) -> str:
    uri = _spotify_uri(query)
    if uri:
        ok, out = _osa(f"tell application \"Spotify\" to play track {applescript_quote(uri)}")
        return f"Playing that on Spotify." if ok else f"Couldn't play it on Spotify: {out}"
    ok, out = _run(["open", f"spotify:search:{quote(query)}"])
    if not ok:
        return f"Couldn't open Spotify: {out}"
    return f"I've opened a Spotify search for {query}, but I can't start a specific song without a link, so you'll need to press play."


def _play_apple_music(query: str) -> str | None:
    """Play the first library hit; None if there isn't one."""
    script = (
        'tell application "Music"\n'
        f"set r to search playlist \"Library\" for {applescript_quote(query)}\n"
        'if (count of r) is 0 then return ""\n'
        "play item 1 of r\n"
        'return (name of item 1 of r) & " by " & (artist of item 1 of r)\n'
        "end tell"
    )
    ok, out = _osa(script)
    return f"Playing {out} in Music." if ok and out.strip() else None


def _search_youtube(query: str) -> tuple[str, str] | None:
    """Top yt-dlp search hit as (video id, title), or None. Never raises."""
    try:
        from yt_dlp import YoutubeDL

        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True, "socket_timeout": 10}
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch1:{query}", download=False)
        entries = [e for e in (info or {}).get("entries") or [] if e and e.get("id")]
        if not entries:
            return None
        return str(entries[0]["id"]), str(entries[0].get("title") or query)
    except Exception:  # noqa: BLE001
        log.debug("yt-dlp search failed", exc_info=True)
        return None


def _open_url(url: str) -> tuple[bool, str]:
    return _run(["open", url])


def _play_youtube_music(query: str) -> str:
    hit = _search_youtube(query)
    if not hit:
        return f"I couldn't find {query} on YouTube Music."
    vid, title = hit
    ok, out = _open_url(f"https://music.youtube.com/watch?v={quote(vid)}")
    return f"Playing {title} on YouTube Music." if ok else f"Couldn't open the browser: {out}"


@tool(
    "play_music",
    "Play music. service is spotify, apple_music, youtube_music or auto (default). For Spotify, a track link works best.",
    {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Song, artist, playlist, or a Spotify link."},
            "service": {"type": "string", "enum": ["spotify", "apple_music", "youtube_music", "auto"]},
        },
        "required": ["query"],
    },
    side_effect="local",
)
def play_music(query: str, service: str = "auto") -> str:
    query = (query or "").strip()
    if not query:
        return "What should I play?"
    service = (service or "auto").strip().lower()
    try:
        if service == "spotify":
            return _play_spotify(query)
        if service == "apple_music":
            return _play_apple_music(query) or _apple_music_fallback(query)
        if service == "youtube_music":
            return _play_youtube_music(query)
        if _is_running("Spotify"):
            return _play_spotify(query)
        return _play_apple_music(query) or _play_youtube_music(query)
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't play that: {exc}"


def _apple_music_fallback(query: str) -> str:
    ok, out = _open_url(f"https://music.apple.com/search?term={quote(query)}")
    return f"It's not in your library, so I've opened an Apple Music search for {query}." if ok else f"Couldn't open Apple Music: {out}"


# ---------- YouTube ----------


@tool(
    "play_youtube",
    "Search YouTube and play the top result in the browser.",
    {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    side_effect="local",
)
def play_youtube(query: str) -> str:
    query = (query or "").strip()
    if not query:
        return "What should I play on YouTube?"
    hit = _search_youtube(query)
    if not hit:
        return f"I couldn't find anything on YouTube for {query}."
    vid, title = hit
    ok, out = _open_url(f"https://www.youtube.com/watch?v={quote(vid)}")
    return f"Playing {title}." if ok else f"Couldn't open the browser: {out}"


# ---------- radio ----------


def pick_station(stations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Top-voted station that is working and has a stream URL."""
    good = [s for s in stations if isinstance(s, dict) and s.get("url_resolved") and int(s.get("lastcheckok") or 0) == 1]
    if not good:
        return None
    return max(good, key=lambda s: int(s.get("votes") or 0))


def _radio_servers() -> list[str]:
    try:
        r = httpx.get("https://all.api.radio-browser.info/json/servers", timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        names = [s.get("name") for s in r.json() if isinstance(s, dict) and s.get("name")]
        out = [f"https://{n}" for n in dict.fromkeys(names)]
        if out:
            return out[:3]
    except Exception:  # noqa: BLE001
        log.debug("radio server discovery failed", exc_info=True)
    return [RADIO_FALLBACK]


def _radio_search(query: str) -> dict[str, Any] | None:
    params = {"order": "votes", "reverse": "true", "hidebroken": "true", "limit": 20}
    for base in _radio_servers():
        try:
            for field in ("name", "tag"):
                r = httpx.get(f"{base}/json/stations/search", params={**params, field: query}, timeout=HTTP_TIMEOUT, headers={"User-Agent": "FRIDAY/0.1"})
                r.raise_for_status()
                st = pick_station(r.json())
                if st:
                    return st
            return None
        except Exception:  # noqa: BLE001
            log.debug("radio search failed on %s", base, exc_info=True)
    return None


@tool(
    "play_radio",
    "Play an internet radio station by name or genre.",
    {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    side_effect="local",
)
def play_radio(query: str) -> str:
    query = (query or "").strip()
    if not query:
        return "Which station or genre?"
    try:
        st = _radio_search(query)
        if not st:
            return f"I couldn't find a working radio station for {query}."
        url, name = str(st["url_resolved"]), str(st.get("name") or query).strip()
        ok, _ = _osa(f"tell application \"Music\" to open location {applescript_quote(url)}")
        app = "Music"
        if not ok:
            ok, out = _run(["open", "-a", "QuickTime Player", url])
            app = "QuickTime Player"
            if not ok:
                return f"Found {name} but couldn't start it: {out}"
        _radio.update(app=app, name=name)
        return f"Playing {name}."
    except Exception as exc:  # noqa: BLE001
        return f"Couldn't play the radio: {exc}"


@tool("stop_radio", "Stop the radio.", side_effect="local")
def stop_radio() -> str:
    app = _radio.get("app")
    if not app:
        return "No radio is playing."
    if app == "QuickTime Player":
        ok, out = _osa('tell application "QuickTime Player" to quit')
    else:
        ok, out = _osa('tell application "Music" to stop')
    _radio.update(app=None, name=None)
    return "Radio stopped." if ok else f"Couldn't stop the radio: {out}"
