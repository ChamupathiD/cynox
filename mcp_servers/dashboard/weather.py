"""Open-Meteo weather for the configured city."""
from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from core import settings
from mcp_servers.dashboard.cache import guarded

# WMO code -> (summary, icon)
_CODES: dict[int, tuple[str, str]] = {
    0: ("Clear sky", "clear"),
    1: ("Mostly clear", "clear"),
    2: ("Partly cloudy", "partly"),
    3: ("Overcast", "cloud"),
    45: ("Fog", "fog"),
    48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "drizzle"),
    53: ("Drizzle", "drizzle"),
    55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "drizzle"),
    57: ("Freezing drizzle", "drizzle"),
    61: ("Light rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "rain"),
    67: ("Freezing rain", "rain"),
    71: ("Light snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"),
    80: ("Light showers", "rain"),
    81: ("Showers", "rain"),
    82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"),
    86: ("Heavy snow showers", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm with hail", "storm"),
    99: ("Thunderstorm with hail", "storm"),
}


def wmo(code: int | None) -> tuple[str, str]:
    return _CODES.get(int(code), ("Unknown", "cloud")) if code is not None else ("Unknown", "cloud")


def _fmt_hour(h: int) -> str:
    return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"


def rain_note(hourly_probs: list[int | float | None], current_hour: int) -> str | None:
    """First remaining hour today with probability >= 50."""
    for h in range(max(0, current_hour), min(len(hourly_probs), 24)):
        p = hourly_probs[h]
        if p is not None and p >= 50:
            return "Rain likely now" if h == current_hour else f"Rain likely after {_fmt_hour(h)}"
    return None


def parse(payload: dict[str, Any], city: str) -> dict[str, Any]:
    cur, daily = payload["current"], payload["daily"]
    summary, icon = wmo(cur.get("weather_code"))
    try:
        hour = datetime.fromisoformat(cur["time"]).hour
    except (KeyError, ValueError):
        hour = datetime.now().hour
    return {
        "status": "ok",
        "city": city,
        "temp": int(round(cur["temperature_2m"])),
        "feels": int(round(cur["apparent_temperature"])),
        "summary": summary,
        "icon": icon,
        "high": int(round(daily["temperature_2m_max"][0])),
        "low": int(round(daily["temperature_2m_min"][0])),
        "rain_note": rain_note(payload.get("hourly", {}).get("precipitation_probability", []), hour),
    }


def _fetch() -> dict[str, Any]:
    s = settings.resolve_location()
    r = httpx.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": s["latitude"],
            "longitude": s["longitude"],
            "current": "temperature_2m,apparent_temperature,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min",
            "hourly": "precipitation_probability",
            "timezone": "auto",
            "forecast_days": 1,
        },
        timeout=5.5,
    )
    r.raise_for_status()
    return parse(r.json(), s["city"])


def get_weather() -> dict[str, Any]:
    city = settings.load()["city"]
    return guarded(f"weather:{city}", 900, 6, _fetch, {"status": "error", "city": city})
