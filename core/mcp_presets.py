"""Ready-made plug-in presets for the CYNOX plug-in hub (all ship disabled).

Every package version is pinned: never @latest. Versions were checked against the npm / PyPI
registries on 2026-11-21. Real presets are NOT launched by the tests.

Why each one
------------
apple       JonathanRReed/Apple-MCPs `apple-tools-mcp` (PyPI, uvx, Python SDK 2.x, pushed Nov 2026).
            One server covering Mail, Messages, Contacts, Notes, Calendar, Reminders, Maps, Shortcuts
            (+ Files, System). supermemoryai/apple-mcp is archived (last push Aug 2025) and
            krmj22/macos-mcp lacks Maps and Shortcuts. Needs macOS Automation / Calendar / Contacts
            permissions on first use.
playwright  Microsoft `@playwright/mcp` 0.0.86 (npx). First run downloads a browser: `npx playwright install`.
filesystem  `@modelcontextprotocol/server-filesystem` 2.4.0 (npx), limited to the three folders below.
telegram    `@overpod/mcp-telegram` 1.47.1 (npx, GramJS/MTProto user account, pushed Nov 2026). Get
            api_id/api_hash at my.telegram.org, then log in once with the QR flow (see description).
world       God's Eye View (bilawalsidhu/gods-eye-view, MIT) run from the user's own local install managed by
            control/world_app.py; node stdio server at <install>/server/mcp/stdio.js, reads the dev server on :4173.
gmail       `@mcp-z/mcp-gmail` 2.5.3 (npx, actively maintained; the popular GongRzhe server is archived,
            shinzolabs/gmail-mcp has not been touched since Nov 2025). Needs your own Google Cloud OAuth client.

Tool names in `include` are the server's own names; the hub sanitises them to "<server>__<tool>" and
matches `confirm` globs against the lower-cased name with "-" turned into "_".
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.env import env

# Used when a server's `confirm` is null (custom servers): anything that sends, changes or removes.
DEFAULT_CONFIRM: list[str] = [
    "*send*", "*reply*", "*respond*", "*forward*", "*delete*", "*remove*", "*trash*", "*move*",
    "*post*", "*write*", "*edit*", "*update*", "*append*", "*create_event*", "*archive*",
    "*upload*", "*rename*", "*publish*",
]


def _home() -> Path:
    return Path.home()


def world_dir() -> Path:
    """Where Control installs God's Eye View (override with CYNOX_WORLD_DIR)."""
    override = env("WORLD_DIR")
    return Path(override).expanduser() if override else _home() / "Library" / "Application Support" / "CYNOX" / "gods-eye-view"


WORLD_API_BASE = "http://localhost:4173"
# Names come from the server's real tools/list. show_in_gods_eye_view is the globe controller (area to fly to,
# layers, visual style, follow an aircraft or satellite, annotations); the rest are read-only queries.
WORLD_INCLUDE: list[str] = [
    "show_in_gods_eye_view", "situation_brief", "military_awareness",
    "aircraft_in_area", "find_aircraft", "get_aircraft_info", "get_aircraft_track",
    "vessels_in_area", "find_vessel", "get_vessel_track", "find_cctv_cameras",
]
# Earlier shipped defaults (they duplicated CYNOX's native World tools). A stored include equal to one of
# these was never customised, so the hub migrates it to the current default.
OLD_DEFAULT_INCLUDES: dict[str, list[frozenset[str]]] = {
    "world": [
        frozenset([
            "show_in_gods_eye_view", "situation_brief", "military_awareness",
            "aircraft_in_area", "find_aircraft", "get_aircraft_info", "get_aircraft_track",
            "vessels_in_area", "find_vessel", "get_vessel_track",
            "satellites_overhead", "next_satellite_pass",
            "get_earthquakes", "get_active_fires", "get_cyclones", "find_cctv_cameras",
        ]),
    ],
}


def make_presets() -> dict[str, dict[str, Any]]:
    h = _home()
    return {
        "world": {
            "command": "node",
            "args": [str(world_dir() / "server" / "mcp" / "stdio.js"), "--api-base", WORLD_API_BASE],
            "env": {},
            "enabled": False,
            "preset": "world",
            "description": (
                "God's Eye View globe: fly to places, toggle layers (flights, satellites, ships, quakes, "
                "weather, cameras), track aircraft, visual modes. Needs the World globe installed and running "
                "from CYNOX Control; it only changes the globe and never sends anything out."
            ),
            "include": list(WORLD_INCLUDE),
            "confirm": [],
        },
        "apple": {
            "command": "uvx",
            "args": ["apple-tools-mcp@1.1.7"],
            "env": {},
            "enabled": False,
            "preset": "apple",
            "description": (
                "Mail, Messages, Contacts, Notes, Calendar, Maps via Apple apps. macOS will ask for "
                "Automation / Calendar / Contacts access the first time each is used."
            ),
            "include": [
                "mail_search_messages", "mail_get_message", "mail_send_message", "mail_reply_message",
                "messages_list_conversations", "messages_get_conversation", "messages_send_message",
                "contacts_search_contacts", "calendar_list_events", "calendar_create_event",
                "notes_search_notes", "notes_create_note",
            ],
            "confirm": [
                "*send*", "*reply*", "*forward*", "*delete*", "*move*", "*archive*",
                "*create_event*", "*update*", "*create_contact*",
            ],
        },
        "playwright": {
            "command": "npx",
            "args": ["-y", "@playwright/mcp@0.0.86"],
            "env": {},
            "enabled": False,
            "preset": "playwright",
            "description": (
                "Drive a real browser. First run needs a browser download: npx playwright install. "
                "Clicks and typing ask for confirmation because a click can submit or buy."
            ),
            "include": [
                "browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_click",
                "browser_type", "browser_fill_form", "browser_select_option", "browser_press_key",
                "browser_wait_for", "browser_tabs", "browser_take_screenshot", "browser_hover",
            ],
            "confirm": [
                "browser_click", "browser_type", "browser_fill_form", "browser_select_option",
                "browser_press_key",
            ],
        },
        "filesystem": {
            "command": "npx",
            "args": [
                "-y", "@modelcontextprotocol/server-filesystem@2.4.0",
                str(h / "Desktop"), str(h / "Documents"), str(h / "Downloads"),
            ],
            "env": {},
            "enabled": False,
            "preset": "filesystem",
            "description": "Read and manage files in Desktop, Documents and Downloads only.",
            "include": [
                "read_text_file", "read_multiple_files", "list_directory", "directory_tree",
                "search_files", "get_file_info", "write_file", "edit_file", "append_file",
                "copy_file", "create_directory", "move_file",
            ],
            "confirm": [
                "write_file", "edit_file", "append_file", "copy_file", "create_directory", "move_file",
            ],
        },
        "telegram": {
            "command": "npx",
            "args": ["-y", "@overpod/mcp-telegram@1.47.1"],
            "env": {"TELEGRAM_API_ID": "", "TELEGRAM_API_HASH": ""},
            "enabled": False,
            "preset": "telegram",
            "description": (
                "Your own Telegram account (not a bot). Setup: get api_id and api_hash at my.telegram.org "
                "(API development tools), put them in the env fields, then log in once in Terminal: "
                "TELEGRAM_API_ID=<id> TELEGRAM_API_HASH=<hash> npx -y @overpod/mcp-telegram@1.47.1 login "
                "and scan the QR code in Telegram (Settings, Devices)."
            ),
            "include": [
                "telegram-status", "telegram-list-chats", "telegram-read-messages", "telegram-get-unread",
                "telegram-search-messages", "telegram-search-chats", "telegram-get-contacts",
                "telegram-send-message", "telegram-send-file", "telegram-forward-message",
                "telegram-edit-message", "telegram-delete-message",
            ],
            "confirm": ["*send*", "*forward*", "*edit*", "*delete*"],
        },
        "gmail": {
            "command": "npx",
            "args": ["-y", "@mcp-z/mcp-gmail@2.5.3"],
            "env": {"GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": ""},
            "enabled": False,
            "preset": "gmail",
            "description": (
                "Gmail with your own Google OAuth client. Setup: in Google Cloud Console enable the Gmail API, "
                "create an OAuth client of type Desktop app, add yourself as a test user, then paste the client id "
                "and secret in the env fields. The first tool call opens a browser to sign in."
            ),
            "include": [
                "message-search", "message-get", "message-send", "message-respond", "message-archive",
                "message-mark-read", "message-move-to-trash", "labels-list",
            ],
            "confirm": ["*send*", "*respond*", "*archive*", "*trash*", "*delete*", "*move*"],
        },
    }
