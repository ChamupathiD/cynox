"""Confirmation gate: external side-effect tools are parked until the user approves."""
from __future__ import annotations

import asyncio
import inspect
import json
import secrets
from dataclasses import dataclass
from typing import Any

from core.tools import ToolSpec, registry, tool


@dataclass
class Pending:
    spec: ToolSpec
    args: dict[str, Any]
    summary: str


class ConfirmGate:
    def __init__(self) -> None:
        self.pending: dict[str, Pending] = {}

    def request(self, spec: ToolSpec, args: dict[str, Any]) -> dict[str, Any]:
        token = secrets.token_urlsafe(8)
        summary = f"{spec.name}({json.dumps(args, ensure_ascii=False)}): {spec.description}"
        self.pending[token] = Pending(spec, args, summary)
        return {"status": "needs_confirmation", "summary": summary, "token": token}

    async def resolve(self, token: str, approved: bool) -> Any:
        item = self.pending.pop(token, None)
        if item is None:
            return "No pending action for that token (already used or unknown)."
        if not approved:
            return f"Cancelled: {item.spec.name}"
        try:
            if inspect.iscoroutinefunction(item.spec.fn):
                return await item.spec.fn(**item.args)
            return await asyncio.to_thread(item.spec.fn, **item.args)
        except Exception as exc:  # noqa: BLE001
            return f"Tool {item.spec.name} failed: {exc}"


gate = ConfirmGate()


@tool(
    "confirm_action",
    "Execute or cancel an action that needed the user's confirmation. Only call after the user clearly said yes or no.",
    {
        "type": "object",
        "properties": {
            "token": {"type": "string", "description": "Token from the needs_confirmation result."},
            "approved": {"type": "boolean", "description": "True only if the user explicitly approved."},
        },
        "required": ["token", "approved"],
    },
    side_effect="none",
)
async def confirm_action(token: str, approved: bool) -> Any:
    return await gate.resolve(token, approved)


__all__ = ["gate", "ConfirmGate", "confirm_action", "registry"]
