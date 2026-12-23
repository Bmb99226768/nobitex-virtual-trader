"""Authenticated, single-symbol paper-analysis entrypoint for realtime watch events.

A stream event is only a reason to re-check a market. It never authorizes an
order. The normal multi-timeframe, risk, liquidity, fee and paper-fill gates
remain authoritative.
"""
from __future__ import annotations

import asyncio
import math
import time
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from market_data.cloudflare_worker import CloudflareNobitexPublicMarketData
from market_data.nobitex_public import MarketDataError
from runtime.scan_cycle import _book_for_strategy
from runtime.state_bridge import read_persistent_state, write_persistent_state
from virtual_trader.analysis_service import analyze_market_snapshot
from virtual_trader.bale import format_display_number, send_bale_message
from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle
from virtual_trader.strategy import score_opportunity
from virtual_trader.wave_alerts import classify_wave_alert


class MarketWatchEventError(ValueError):
    """Invalid or stale public-stream watch event."""


def validate_market_watch_event(payload, *, now_ms=None, max_age_ms=120_000):
    if not isinstance(payload, dict):
        raise MarketWatchEventError("event must be an object")
    event_type = payload.get("type")
    if event_type not in {"market_watch", "position_watch"}:
        raise MarketWatchEventError("unsupported realtime event type")
    symbol = str(payload.get("symbol") or "").upper()
    if not symbol.endswith("IRT") or not symbol[:-3].isalnum():
        raise MarketWatchEventError("symbol must be a Nobitex IRT market")
    allowed_stages = {"early_watch", "surge_watch"} if event_type == "market_watch" else {"position_tick"}
    if payload.get("stage") not in allowed_stages:
        raise MarketWatchEventError("unsupported realtime stage")
    if payload.get("entry_authorized") is not False:
        raise MarketWatchEventError("stream events cannot authorize entries")
    sequence = payload.get("sequence")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence <= 0:
        raise MarketWatchEventError("sequence must be a positive integer")
    timestamp_ms = payload.get("timestampMs")
    if not isinstance(timestamp_ms, int) or isinstance(timestamp_ms, bool) or timestamp_ms <= 0:
        raise MarketWatchEventError("timestampMs must be a positive integer")
    try:
        live_price = float(payload.get("lastPriceToman"))
    except (TypeError, ValueError, OverflowError):
        raise MarketWatchEventError("realtime market event requires a valid lastPriceToman")
    if not math.isfinite(live_price) or live_price <= 0:
        raise MarketWatchEventError("realtime market event requires a positive lastPriceToman")
    current_ms = int(time.time() * 1000 if now_ms is None else now_ms)
    if timestamp_ms > current_ms + 30_000:
        raise MarketWatchEventError("event timestamp is in the future")
    if current_ms - timestamp_ms > max_age_ms:
        raise MarketWatchEventError("stream watch event is stale")
    return symbol


async def _stream_event_already_processed(database, stream_event_id):
    prepare = getattr(database, "prepare", None)
    if not callable(prepare):
        return False
    statement = prepare(
        "SELECT id FROM runtime_events "
        "WHERE event_type IN ('realtime_market_watch', 'realtime_position_watch') "
        "AND json_extract(payload_json, '$.stream_event_id') = ? LIMIT 1"
    ).bind(stream_event_id)
    row = await statement.first()
    return row is not None


def _fill_messages(actions):
    messages = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol") or "نامشخص"
        action = str(item.get("action") or "")
        if action.startswith("buy_"):
            messages.append(
                f"🟢 خرید مجازی — {symbol}\n"
                f"وضعیت: {action.removeprefix('buy_')}\n"
                f"مقدار: {format_display_number(item.get('quantity'))}\n"
                f"میانگین اجرا: {format_display_number(item.get('average_fill_price'))} تومان\n"
                f"حد ضرر اولیه: {format_display_number(item.get('stop_price'))} تومان\n"
                "هیچ سفارش واقعی به نوبیتکس ارسال نشده است."
            )
        elif action == "monitoring_unavailable" and item.get("notify_user") is True:
            messages.append(
                f"⚠️ پایش خروج موقعیت — {symbol}\n"
                "قیمت قابل‌اجرای فروش کل موقعیت از دفتر سفارش قابل محاسبه نبود؛ "
                "حد ضرر در این نوبت تأیید یا اجرا نشد.\n"
                f"علت: {item.get('reason') or 'عمق سفارش ناکافی'}\n"
                "معامله همچنان مجازی است."
            )
        elif action == "exit_submitted":
            order = item.get("exit_order") or {}
            if float(order.get("filled_quantity") or 0) > 0:
                realized = item.get("realized_pnl_toman")
                realized_percent = item.get("realized_pnl_percent")
                if realized is not None and realized_percent is not None:
                    pnl_line = (
                        f"سود/زیان خالص این بخش: {format_display_number(realized)} تومان "
                        f"({format_display_number(realized_percent)}٪)\n"
                    )
                else:
                    pnl_line = "سود/زیان خالص این بخش: نامشخص؛ داده کافی برای محاسبه ثبت نشده است\n"
                messages.append(
                    f"🔴 فروش مجازی — {symbol}\n"
                    f"مقدار فروخته‌شده: {format_display_number(order.get('filled_quantity'))}\n"
                    f"میانگین اجرا: {format_display_number(order.get('average_fill_price'))} تومان\n"
                    f"{pnl_line}"
                    f"کارمزد فروش: {format_display_number(order.get('fees_toman', item.get('exit_fees_toman', 0)))} تومان\n"
                    "هیچ سفارش واقعی به نوبیتکس ارسال نشده است."
                )
    return messages


async def process_market_watch_event(
    env,
    payload,
    *,
    market_client=None,
    state_reader=read_persistent_state,
    state_writer=write_persistent_state,
    analysis_fn=analyze_market_snapshot,
    wave_classifier=classify_wave_alert,
    paper_config=None,
    bale_sender=send_bale_message,
    now=None,
):
    """Re-analyze one watched IRT market and persist only paper-trading state."""
    now_seconds = int(time.time() if now is None else now)
    symbol = validate_market_watch_event(payload, now_ms=now_seconds * 1000)
    database = getattr(env, "DB", None)
    if database is None:
        raise RuntimeError("D1 binding is not configured")
    event_type = str(payload["type"])
    position_only = event_type == "position_watch"
    sequence = int(payload["sequence"])
    stream_event_id = f"nobitex-realtime:{event_type}:{sequence}:{symbol}:{payload['timestampMs']}"
    if await _stream_event_already_processed(database, stream_event_id):
        return {
            "processed": True, "duplicate": True, "reason": "already_processed",
            "symbol": symbol, "paper_orders_executed": 0,
            "trading_enabled": False, "entry_authorized": False,
        }

    state = await state_reader(database)
    broker = PaperBroker.restore(state["broker_snapshot"])
    if position_only and symbol not in broker.positions:
        return {
            "processed": True, "reason": "position_not_open",
            "symbol": symbol, "open_position_symbols": list(broker.positions),
            "paper_orders_executed": 0, "trading_enabled": False,
            "entry_authorized": False,
        }
    client = market_client or CloudflareNobitexPublicMarketData()
    if position_only:
        market = SimpleNamespace(
            symbol=symbol,
            price_toman=Decimal(str(payload["lastPriceToman"])),
            day_change_percent=Decimal("0"),
        )
        eligible_market_count = 1
    else:
        markets = await client.get_toman_markets()
        market = next((item for item in markets if item.symbol == symbol), None)
        if market is None:
            return {
                "processed": False, "reason": "market_not_eligible_or_closed",
                "symbol": symbol, "entry_authorized": False,
            }
        eligible_market_count = len(markets)
        # Market statistics can lag the public trade stream. Keep their
        # eligibility/day-change metadata, but make the stream's validated
        # last trade the authoritative live price for analysis and entry.
        market = SimpleNamespace(
            symbol=symbol,
            price_toman=Decimal(str(payload["lastPriceToman"])),
            day_change_percent=market.day_change_percent,
        )

    candles_5m, candles_1h, candles_4h, book = await asyncio.gather(
        client.get_candles(symbol, "5", count=250),
        client.get_candles(symbol, "60", count=100),
        client.get_candles(symbol, "240", count=100),
        client.get_order_book(symbol),
    )
    analysis = analysis_fn(
        candles_5m=candles_5m,
        candles_1h=candles_1h,
        candles_4h=candles_4h,
        live_price=market.price_toman,
        order_book=book,
        day_change_percent=market.day_change_percent,
        symbol=symbol,
    )
    book_summary = _book_for_strategy(book)
    if position_only:
        ordinary = {"stage": "watch", "entry_authorized": False,
                    "reasons": ["رویداد فقط برای مدیریت موقعیت باز است؛ ورود جدید ممنوع است"]}
    else:
        ordinary = score_opportunity(
            symbol=symbol,
            price_toman=market.price_toman,
            day_change_percent=market.day_change_percent,
            analysis=analysis,
            order_book=book_summary,
        )
    wave_states = dict(state.get("wave_states") or {})
    if position_only:
        wave_result = {"state": wave_states.get(symbol, {}), "alert": None}
        ordinary = {"stage": "watch", "entry_authorized": False,
                    "reasons": ["رویداد فقط برای مدیریت موقعیت باز است؛ ورود جدید ممنوع است"]}
        explosive_opportunity = {"stage": "watch", "entry_authorized": False}
        swing_opportunity = {"stage": "watch", "entry_authorized": False}
    else:
        wave_result = wave_classifier(
            symbol, analysis, wave_states.get(symbol), now=now_seconds
        )
        wave_states[symbol] = wave_result["state"]
        explosive_opportunity = analysis.get("explosive_opportunity") or {}
        swing_opportunity = analysis.get("swing_opportunity") or {}
    row = {
        "symbol": symbol,
        "price_toman": format(market.price_toman, "f"),
        "day_change_percent": format(market.day_change_percent, "f"),
        "analysis_status": analysis.get("status"),
        "ordinary_opportunity": ordinary,
        "explosive_opportunity": explosive_opportunity,
        "swing_opportunity": swing_opportunity,
        "wave_state": wave_states.get(symbol, {}),
        "analysis": analysis,
        "order_book": book_summary,
    }
    scan_result = {
        "timestamp": now_seconds,
        "eligible_market_count": eligible_market_count,
        "selected_market_count": 1,
        "scanned_market_count": 1,
        "failed_market_count": 0,
        "last_scanned_symbol": state.get("last_scanned_symbol"),
        "results": [row],
        "alerts": [],
        "failures": [],
        "wave_states": wave_states,
        "order_authorized": False,
        "paper_orders_executed": 0,
    }
    execution = execute_paper_cycle(
        broker, scan_result, timestamp=now_seconds,
        config=paper_config or PaperExecutionConfig(),
        manage_symbols=[symbol],
    )
    # Do not flood Bale with the same data-depth warning every few seconds.
    for action in execution.get("actions", []):
        if action.get("action") == "monitoring_unavailable":
            wave_state = dict(wave_states.get(symbol) or {})
            last_warning = int(wave_state.get("last_position_monitor_warning_at") or 0)
            action["notify_user"] = now_seconds - last_warning >= 60
            if action["notify_user"]:
                wave_state["last_position_monitor_warning_at"] = now_seconds
                wave_states[symbol] = wave_state
    saved = await state_writer(database, {
        "expected_version": int(state["version"]),
        "timestamp": now_seconds,
        "broker_snapshot": broker.snapshot(),
        "wave_states": wave_states,
        "last_scanned_symbol": state.get("last_scanned_symbol"),
        "event_type": "realtime_position_watch" if position_only else "realtime_market_watch",
        "event_metadata": {"stream_event_id": stream_event_id, "symbol": symbol, "event_type": event_type},
    })
    if saved.get("saved") is not True:
        return {
            "processed": False, "reason": "state_version_conflict",
            "symbol": symbol, "entry_authorized": False,
        }

    bot_token = str(getattr(env, "BALE_BOT_TOKEN", "") or "")
    chat_id = str(getattr(env, "BALE_CHAT_ID", "") or "")
    # A newly classified wave alert is informational, not an order signal.
    # Send it independently of whether the paper broker opened a position.
    messages = []
    wave_alert = wave_result.get("alert") or {}
    wave_message = str(wave_alert.get("message") or "").strip()
    if wave_message:
        messages.append(wave_message)
    messages.extend(_fill_messages(execution["actions"]))
    sent, failed = 0, 0
    for message in messages:
        result = await bale_sender(message, bot_token=bot_token, chat_id=chat_id)
        if result.get("sent"):
            sent += 1
        elif not result.get("skipped"):
            failed += 1

    return {
        "processed": True,
        "symbol": symbol,
        "event_type": event_type,
        "event_stage": payload.get("stage"),
        "analysis_status": analysis.get("status"),
        "ordinary_stage": ordinary.get("stage"),
        "explosive_stage": row["explosive_opportunity"].get("stage"),
        "setup_stage": (analysis.get("setup") or {}).get("stage"),
        "paper_orders_executed": execution["paper_orders_executed"],
        "paper_actions": execution["actions"],
        "paper_execution_errors": execution["errors"],
        "bale_messages_sent": sent,
        "bale_messages_failed": failed,
        "state_version": saved.get("version"),
        "open_position_symbols": list(broker.positions),
        "trading_enabled": False,
        "entry_authorized": False,
    }
