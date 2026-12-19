"""Bale notification adapter for Cloudflare Python Workers.

Credentials are passed from Worker environment bindings; never commit them.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


BALE_API_BASE = "https://tapi.bale.ai/bot"


def format_display_number(value):
    """Format notification numbers to two decimals without changing stored values."""
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return str(value)
        rounded = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{rounded:,.2f}"
    except (InvalidOperation, TypeError, ValueError):
        return str(value)


def format_event_message(event):
    if not isinstance(event, dict):
        raise ValueError("event must be a mapping")
    message = str(event.get("message") or "").strip()
    if not message:
        raise ValueError("event message is empty")
    return message[:3900]


async def send_bale_message(message, *, bot_token, chat_id, fetcher=None):
    """Send one text notification; supports injected fetcher for unit tests."""
    token = str(bot_token or "").strip()
    target = str(chat_id or "").strip()
    if not token or not target:
        return {"sent": False, "skipped": True, "reason": "تنظیمات بله انجام نشده است"}
    try:
        if fetcher is None:
            from workers import fetch
            fetcher = fetch
        response = await fetcher(
            f"{BALE_API_BASE}{token}/sendMessage",
            method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"chat_id": target, "text": str(message)[:3900]}),
        )
        if not response.ok:
            return {"sent": False, "skipped": False,
                    "reason": f"Bale HTTP {response.status}"}
        payload = await response.json()
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            return {"sent": False, "skipped": False, "reason": "پاسخ نامعتبر از بله"}
        return {"sent": True, "skipped": False}
    except Exception as exc:
        # Do not expose token, request URL, or credentials in logs/results.
        return {"sent": False, "skipped": False,
                "reason": f"Bale request failed: {type(exc).__name__}"}
