"""Authenticated, single-symbol paper-analysis entrypoint for realtime watch events.

A stream event is only a reason to re-check a market. It never authorizes an
order. The normal multi-timeframe, risk, liquidity, fee and paper-fill gates
remain authoritative.
"""
from __future__ import annotations

import asyncio
import time

from market_data.cloudflare_worker import CloudflareNobitexPublicMarketData
from market_data.nobitex_public import MarketDataError
from runtime.scan_cycle import _book_for_strategy
from runtime.state_bridge import read_persistent_state, write_persistent_state
from virtual_trader.analysis_service import analyze_market_snapshot
from virtual_trader.bale import send_bale_message
from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle
from virtual_trader.strategy import score_opportunity
from virtual_trader.wave_alerts import classify_wave_alert


class MarketWatchEventError(ValueError):
    """Invalid or stale public-stream watch event."""


def validate_market_watch_event(payload, *, now_ms=None, max_age_ms=120_000):
    if not isinstance(payload, dict):
        raise MarketWatchEventError("event must be an object")
    if payload.get("type") != "market_watch":
        raise MarketWatchEventError("only market_watch events are accepted")
    symbol = str(payload.get("symbol") or "").upper()
    if not symbol.endswith("IRT") or not symbol[:-3].isalnum():
        raise MarketWatchEventError("symbol must be a Nobitex IRT market")
    if payload.get("stage") not in {"early_watch", "surge_watch"}:
        raise MarketWatchEventError("unsupported watch stage")
    if payload.get("entry_authorized") is not False:
        raise MarketWatchEventError("stream events cannot authorize entries")
    sequence = payload.get("sequence")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence <= 0:
        raise MarketWatchEventError("sequence must be a positive integer")
    timestamp_ms = payload.get("timestampMs")
    if not isinstance(timestamp_ms, int) or isinstance(timestamp_ms, bool) or timestamp_ms <= 0:
        raise MarketWatchEventError("timestampMs must be a positive integer")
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
        "WHERE event_type = 'realtime_market_watch' "
        "AND json_extract(payload_json, '$.stream_event_id') = ? LIMIT 1"
    ).bind(stream_event_id)
    row = await statement.first()
    return row is not None


def _watch_message(event, analysis, ordinary, explosive):
    symbol = event["symbol"]
    returns = event.get("returnsPercent") or {}
    reasons = (explosive or {}).get("reasons") or (ordinary or {}).get("reasons") or []
    return (
        f"🟠 هشدار زودهنگام بازار — {symbol}\n"
        f"مرحله: {event.get('stage')}\n"
        f"قیمت لحظه‌ای هنگام هشدار: {event.get('lastPriceToman')} تومان\n"
        f"بازده معاملات زنده: ۱ دقیقه {returns.get('1m')}٪ | "
        f"۳ دقیقه {returns.get('3m')}٪ | ۵ دقیقه {returns.get('5m')}٪\n"
        f"حجم نسبی یک‌دقیقه‌ای: {event.get('relativeVolume1m')}\n"
        f"سهم ارزش معاملات خرید: {event.get('buyShare1m')}\n"
        f"وضعیت تحلیل: {(analysis or {}).get('status')} | "
        f"فرصت عادی: {(ordinary or {}).get('stage')} | "
        f"فرصت انفجاری: {(explosive or {}).get('stage')}\n"
        + ("دلایل تحلیل: " + "؛ ".join(str(item) for item in reasons[:3]) + "\n" if reasons else "")
        + "این پیام فقط هشدار زیرنظر است؛ خرید مجازی فقط پس از تأیید کامل موتور اصلی انجام می‌شود."
    )[:3900]


def _fill_messages(actions):
    """Build detailed Bale messages for realtime paper fills and stop advances."""
    messages = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol") or "نامشخص"
        action = str(item.get("action") or "")
        if action.startswith("buy_"):
            diagnostics = item.get("stop_diagnostics") or {}
            stop_distance = diagnostics.get("actual_fill_stop_distance_percent")
            strategy = "موج انفجاری" if item.get("strategy") == "explosive" else "استراتژی اصلی"
            message = (
                f"🟢 خرید مجازی انجام شد — {symbol}\n"
                f"استراتژی ورود: {strategy}\n"
                f"وضعیت سفارش: {action.removeprefix('buy_')}\n"
                f"مقدار پرشده: {item.get('quantity')}\n"
                f"میانگین قیمت اجرا: {item.get('average_fill_price')} تومان\n"
                f"ارزش موقعیت: {item.get('position_value_toman')} تومان\n"
                f"بودجه ریسک: {item.get('risk_budget_toman')} تومان\n"
                f"زیان برآوردی تا حد ضرر: {item.get('estimated_loss_toman')} تومان\n"
                f"حد ضرر اولیه: {item.get('stop_price')} تومان"
                + (f" (فاصله از ورود: {stop_distance}٪)" if stop_distance is not None else "")
                + "\nهدف سود ثابت ندارد؛ خروج با مدیریت روند و حد ضرر متحرک انجام می‌شود.\n"
                "هیچ سفارش واقعی به نوبیتکس ارسال نشده است."
            )
            messages.append(message)
        elif action == "exit_submitted":
            order = item.get("exit_order") or {}
            filled = order.get("filled_quantity")
            if filled and float(filled) > 0:
                decision = item.get("exit_decision") or {}
                reason = (
                    decision.get("reason") or decision.get("action")
                    or "قاعده خروج یا فعال‌شدن حد ضرر"
                )
                messages.append(
                    f"🔴 فروش مجازی انجام شد — {symbol}\n"
                    f"علت خروج: {reason}\n"
                    f"وضعیت سفارش: {order.get('status', 'نامشخص')}\n"
                    f"مقدار فروخته‌شده: {filled}\n"
                    f"میانگین قیمت اجرا: {order.get('average_fill_price')} تومان\n"
                    f"کارمزد فروش: {order.get('fees_toman', 'نامشخص')} تومان\n"
                    f"سود/زیان تحقق‌یافته این خروج: {item.get('realized_pnl_delta_toman', 'نامشخص')} تومان\n"
                    f"حد ضرر هنگام خروج: {item.get('stop_price', 'نامشخص')} تومان\n"
                    "هیچ سفارش واقعی به نوبیتکس ارسال نشده است."
                )
        stop_update = item.get("stop_update") or {}
        if stop_update.get("notify"):
            messages.append(
                f"🛡️ حد ضرر متحرک به‌روزرسانی شد — {symbol}\n"
                f"حد قبلی: {stop_update.get('previous_stop_price')} تومان\n"
                f"حد جدید: {stop_update.get('new_stop_price')} تومان\n"
                f"بهبود حد ضرر: {stop_update.get('improvement_percent')}٪\n"
                f"وضعیت تریلینگ: {'فعال' if stop_update.get('trailing_active') else 'در انتظار فعال‌سازی'}"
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
    sequence = int(payload["sequence"])
    stream_event_id = f"nobitex-realtime:{sequence}:{symbol}:{payload['timestampMs']}"
    if await _stream_event_already_processed(database, stream_event_id):
        return {
            "processed": True, "duplicate": True, "reason": "already_processed",
            "symbol": symbol, "paper_orders_executed": 0,
            "trading_enabled": False, "entry_authorized": False,
        }

    state = await state_reader(database)
    broker = PaperBroker.restore(state["broker_snapshot"])
    client = market_client or CloudflareNobitexPublicMarketData()
    markets = await client.get_toman_markets()
    market = next((item for item in markets if item.symbol == symbol), None)
    if market is None:
        return {
            "processed": False, "reason": "market_not_eligible_or_closed",
            "symbol": symbol, "entry_authorized": False,
        }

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
    ordinary = score_opportunity(
        symbol=symbol,
        price_toman=market.price_toman,
        day_change_percent=market.day_change_percent,
        analysis=analysis,
        order_book=book_summary,
    )
    wave_states = dict(state.get("wave_states") or {})
    wave_result = wave_classifier(
        symbol, analysis, wave_states.get(symbol), now=now_seconds
    )
    wave_states[symbol] = wave_result["state"]
    row = {
        "symbol": symbol,
        "price_toman": format(market.price_toman, "f"),
        "day_change_percent": format(market.day_change_percent, "f"),
        "analysis_status": analysis.get("status"),
        "ordinary_opportunity": ordinary,
        "explosive_opportunity": analysis.get("explosive_opportunity") or {},
        "wave_state": wave_states[symbol],
        "analysis": analysis,
        "order_book": book_summary,
    }
    scan_result = {
        "timestamp": now_seconds,
        "eligible_market_count": len(markets),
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
    )
    saved = await state_writer(database, {
        "expected_version": int(state["version"]),
        "timestamp": now_seconds,
        "broker_snapshot": broker.snapshot(),
        "wave_states": wave_states,
        "last_scanned_symbol": state.get("last_scanned_symbol"),
        "event_type": "realtime_market_watch",
        "event_metadata": {"stream_event_id": stream_event_id, "symbol": symbol},
    })
    if saved.get("saved") is not True:
        return {
            "processed": False, "reason": "state_version_conflict",
            "symbol": symbol, "entry_authorized": False,
        }

    bot_token = str(getattr(env, "BALE_BOT_TOKEN", "") or "")
    chat_id = str(getattr(env, "BALE_CHAT_ID", "") or "")
    messages = [_watch_message(payload, analysis, ordinary, row["explosive_opportunity"])]
    wave_alert = wave_result.get("alert") or {}
    if wave_alert.get("message"):
        messages.append(wave_alert["message"])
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
        "trading_enabled": False,
        "entry_authorized": False,
    }
