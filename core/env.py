"""Environment lookup that honours the CYNOX_* names first and the old FRIDAY_* names as a fallback."""
from __future__ import annotations

import os


def env(name: str, default: str | None = None) -> str | None:
    """Value of CYNOX_<name>, else FRIDAY_<name>, else `default`. Empty strings count as unset."""
    for prefix in ("CYNOX_", "FRIDAY_"):
        v = os.environ.get(prefix + name)
        if v:
            return v
    return default
