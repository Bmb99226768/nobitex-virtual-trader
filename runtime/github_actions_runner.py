"""GitHub Actions compute runner for the paper-only Nobitex scanner.

Requires a deployed authenticated Cloudflare D1 state bridge. This runner
reads public Nobitex market data only and cannot place real orders.
"""
from __future__ import annotations

import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from market_data.nobitex_public import NobitexPublicMarketData
from runtime.scan_cycle import run_scan_cycle
from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle


class RunnerError(RuntimeError):
    pass


def _safe_http_error_diagnostics(exc, token):
    """Return bounded, non-secret response diagnostics for bridge HTTP errors."""
    headers = getattr(exc, "headers", None)
    details = []
    if headers is not None:
        for name in ("CF-Ray", "Server", "Content-Type", "cf-mitigated",
                     "cf-error-type", "cf-cache-status"):
            value = headers.get(name)
            if value:
                details.append(f"{name.lower()}={str(value)[:120]}")

    try:
        body = exc.read(512).decode("utf-8", errors="replace")
    except Exception:
        body = ""
    if body:
        if token:
            body = body.replace(str(token), "[redacted]")
        body = " ".join(body.split())[:240]
        if body:
            details.append(f"body={body!r}")

    return "; ".join(details) if details else "no diagnostic response metadata"


def _request_json(url, *, method="GET", token, payload=None, timeout=20):
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "NobitexVirtualTrader/1.0",
    }
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except HTTPError as exc:
        if exc.code == 409:
            raise RunnerError("D1 state version conflict; cycle stopped without overwriting newer state") from None
        detail = _safe_http_error_diagnostics(exc, token)
        raise RunnerError(f"State bridge HTTP error: {exc.code}; {detail}") from None
    except (URLError, TimeoutError, OSError):
        raise RunnerError("Could not reach the Cloudflare state bridge") from None
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RunnerError("State bridge returned invalid JSON") from None
    if status < 200 or status >= 300 or not isinstance(decoded, dict) or decoded.get("ok") is False:
        raise RunnerError("State bridge rejected the request")
    return decoded


def _send_bale(message, *, token, chat_id, timeout=15):
    if not token or not chat_id:
        return {"sent": False, "reason": "Bale secrets are not configured"}
    url = f"https://tapi.bale.ai/bot{token}/sendMessage"
    body = json.dumps({"chat_id": chat_id, "text": str(message)[:3900]},
                      ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body,
                      headers={"Content-Type": "application/json"},
                      method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
        if isinstance(result, dict) and result.get("ok") is True:
            return {"sent": True}
        return {"sent": False, "reason": "Bale API rejected the message"}
    except Exception as exc:
        return {"sent": False, "reason": f"Bale delivery failed ({type(exc).__name__})"}




def _paper_trade_messages(actions):
    """Build auditable Bale notifications for simulated fills and meaningful stop advances."""
    messages = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "نامشخص")
        action = str(item.get("action") or "")
        if action.startswith("buy_"):
            stop = item.get("stop_price")
            diagnostics = item.get("stop_diagnostics") or {}
            stop_distance = diagnostics.get("actual_fill_stop_distance_percent")
            strategy = "موج انفجاری" if item.get("strategy") == "explosive" else "استراتژی اصلی"
            target_note = (
                "هدف سود ثابت ندارد؛ خروج با مدیریت روند، حد ضرر متحرک و نشانه‌های برگشت انجام می‌شود."
            )
            message = (
                f"🟢 خرید مجازی انجام شد — {symbol}\n"
                f"استراتژی ورود: {strategy}\n"
                f"وضعیت سفارش: {action.removeprefix('buy_')}\n"
                f"مقدار پرشده: {item.get('quantity')}\n"
                f"میانگین قیمت اجرا: {item.get('average_fill_price')} تومان\n"
                f"ارزش موقعیت: {item.get('position_value_toman')} تومان\n"
                f"بودجه ریسک این معامله: {item.get('risk_budget_toman')} تومان\n"
                f"زیان برآوردی تا حد ضرر: {item.get('estimated_loss_toman')} تومان\n"
                f"حد ضرر اولیه: {stop} تومان"
                + (f" (فاصله از ورود: {stop_distance}٪)" if stop_distance is not None else "")
                + f"\n{target_note}\n"
                "این معامله کاملاً مجازی است؛ هیچ سفارش واقعی در نوبیتکس ثبت نشده است."
            )
            messages.append({"symbol": symbol, "message": message})
        elif action == "exit_submitted":
            order = item.get("exit_order") or {}
            filled = order.get("filled_quantity")
            if not filled or float(filled) <= 0:
                continue
            decision = item.get("exit_decision") or {}
            reason = (
                decision.get("reason")
                or decision.get("action")
                or ("فعال‌شدن حد ضرر یا قاعده مدیریت موقعیت" if item.get("stop_exit_triggered") else "قاعده خروج استراتژی")
            )
            message = (
                f"🔴 فروش مجازی انجام شد — {symbol}\n"
                f"علت خروج: {reason}\n"
                f"وضعیت سفارش: {order.get('status', 'نامشخص')}\n"
                f"مقدار فروخته‌شده: {filled}\n"
                f"میانگین قیمت اجرا: {order.get('average_fill_price')} تومان\n"
                f"کارمزد فروش: {order.get('fees_toman', 'نامشخص')} تومان\n"
                f"سود/زیان تحقق‌یافته این خروج: {item.get('realized_pnl_delta_toman', 'نامشخص')} تومان\n"
                f"حد ضرر هنگام خروج: {item.get('stop_price', 'نامشخص')} تومان\n"
                "این خروج شبیه‌سازی شده است؛ هیچ سفارش واقعی در نوبیتکس ثبت نشده است."
            )
            messages.append({"symbol": symbol, "message": message})

        stop_update = item.get("stop_update") or {}
        if stop_update.get("notify"):
            message = (
                f"🛡️ حد ضرر متحرک به‌روزرسانی شد — {symbol}\n"
                f"حد قبلی: {stop_update.get('previous_stop_price')} تومان\n"
                f"حد جدید: {stop_update.get('new_stop_price')} تومان\n"
                f"بهبود حد ضرر: {stop_update.get('improvement_percent')}٪\n"
                f"وضعیت تریلینگ: {'فعال' if stop_update.get('trailing_active') else 'در انتظار فعال‌سازی'}\n"
                "حد ضرر فقط در جهت محافظت از موقعیت جابه‌جا می‌شود؛ قیمت اجرای نهایی به عمق سفارش‌های خرید بستگی دارد."
            )
            messages.append({"symbol": symbol, "message": message})
    return messages


def build_state_payload(state, scan_result, timestamp, broker_snapshot=None):
    return {
        "expected_version": int(state["version"]),
        "timestamp": int(timestamp),
        "broker_snapshot": broker_snapshot if broker_snapshot is not None else state["broker_snapshot"],
        "wave_states": scan_result["wave_states"],
        "last_scanned_symbol": scan_result["last_scanned_symbol"],
    }


def run_once(*, bridge_url, bridge_token, bale_token="", bale_chat_id="",
             batch_size=162, request_delay_seconds=0.75, now=None,
             market_client=None, request_json=_request_json, bale_sender=_send_bale,
             analysis_fn=None, wave_classifier=None, paper_config=None):
    base = str(bridge_url or "").strip().rstrip("/")
    secret = str(bridge_token or "").strip()
    if not base.startswith("https://") or not secret:
        raise RunnerError("CLOUDFLARE_STATE_URL and CLOUDFLARE_STATE_TOKEN are required")
    timestamp = int(time.time() if now is None else now)
    # The pause switch is shared with the Cloudflare Worker and realtime
    # stream path. Fail closed if its durable state cannot be verified.
    control = request_json(f"{base}/internal/control", token=secret)
    if not isinstance(control, dict) or not isinstance(control.get("paused"), bool):
        raise RunnerError("Runtime control endpoint returned an invalid pause state")
    if control["paused"]:
        summary = {
            "ok": True, "mode": "paper_analysis_only", "trading_enabled": False,
            "paused": True, "status": "paused",
            "scan_started": False, "alerts_sent": 0, "paper_orders_executed": 0,
            "reason": "Trader is paused; no market scan, paper execution, or Bale notification was performed.",
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary
    state = request_json(f"{base}/internal/state", token=secret)
    if not isinstance(state.get("version"), int) or not isinstance(state.get("broker_snapshot"), dict):
        raise RunnerError("State bridge response is missing broker version or snapshot")
    broker = PaperBroker.restore(state["broker_snapshot"])
    open_positions = tuple(broker.positions.keys())
    client = market_client or NobitexPublicMarketData()

    # Progress notifications let the user see the cycle start before market
    # discovery begins. Delivery failure must never stop paper analysis.
    start_notice = (
        "🔄 شروع چرخه معامله‌گر مجازی نوبیتکس\n"
        f"سرمایه مجازی اولیه: {broker.initial_cash:,.0f} تومان\n"
        f"موقعیت‌های باز: {len(open_positions)} از {broker.max_positions}\n"
        "در حال دریافت فهرست بازارهای تومانی و جست‌وجوی فرصت‌ها هستم..."
    )
    start_notice_result = bale_sender(
        start_notice, token=bale_token, chat_id=bale_chat_id
    )

    scan_started_at = time.monotonic()
    scan = run_scan_cycle(
        client,
        last_scanned_symbol=state.get("last_scanned_symbol"),
        open_positions=open_positions,
        wave_states=state.get("wave_states") or {},
        now=timestamp,
        batch_size=batch_size,
        request_delay_seconds=request_delay_seconds,
        **({"analysis_fn": analysis_fn} if analysis_fn is not None else {}),
        **({"wave_classifier": wave_classifier} if wave_classifier is not None else {}),
    )
    scan_elapsed_seconds = round(time.monotonic() - scan_started_at, 2)
    execution = execute_paper_cycle(
        broker, scan, timestamp=timestamp,
        config=paper_config or PaperExecutionConfig(),
    )
    # Deliver alerts before committing their cooldown state. If delivery fails,
    # restore that symbol's previous state so the next cycle can retry it.
    sent = 0
    failed = 0
    retry_symbols = set()
    # Wave alerts are sent before commit so failed delivery can roll back
    # their cooldown state. Trade-fill notifications wait until the broker
    # snapshot is durably committed, preventing phantom buy/sell messages.
    for event in scan["alerts"]:
        message = event.get("message") or ""
        if not message:
            continue
        result = bale_sender(message, token=bale_token, chat_id=bale_chat_id)
        if result.get("sent"):
            sent += 1
        else:
            failed += 1
            retry_symbols.add(str(event.get("symbol", "")).upper())

    for symbol in retry_symbols:
        previous = (state.get("wave_states") or {}).get(symbol)
        if previous is None:
            scan["wave_states"].pop(symbol, None)
        else:
            scan["wave_states"][symbol] = previous

    payload = build_state_payload(state, scan, timestamp, broker.snapshot())
    saved = request_json(f"{base}/internal/state", method="POST",
                         token=secret, payload=payload)
    if saved.get("saved") is not True:
        raise RunnerError("Cloudflare did not confirm durable state save")

    # Notify simulated fills only after their portfolio state is durable.
    for event in _paper_trade_messages(execution["actions"]):
        message = event.get("message") or ""
        if not message:
            continue
        result = bale_sender(message, token=bale_token, chat_id=bale_chat_id)
        if result.get("sent"):
            sent += 1
        else:
            failed += 1

    # Send a compact cycle summary after durable state is committed.
    open_lines = []
    for symbol, position in broker.positions.items():
        open_lines.append(
            f"{symbol}: {position.quantity} واحد، میانگین خرید "
            f"{position.average_entry_price} تومان، حد ضرر {position.stop_price} تومان"
        )
    completed_notice = (
        "✅ چرخه اسکن و معامله مجازی تمام شد\n"
        f"بازارهای واجد شرایط: {scan['eligible_market_count']}\n"
        f"بازارهای بررسی‌شده: {scan['scanned_market_count']}\n"
        f"خطای دریافت/تحلیل بازار: {scan['failed_market_count']}\n"
        + ("بازارهای ناموفق:\n" + "\n".join(
            f"- {item.get('symbol', '?')}: {item.get('error_type', 'Error')} — {item.get('message', '')[:120]}"
            for item in scan.get("failures", [])[:8]
        ) + "\n" if scan.get("failures") else "")
        + f"زمان اسکن: {scan_elapsed_seconds} ثانیه\n"
        + f"هشدارهای شناسایی‌شده: {len(scan['alerts'])}\n"
        f"سفارش‌های مجازی اجراشده: {execution['paper_orders_executed']}\n"
        f"موقعیت‌های باز: {len(broker.positions)} از {broker.max_positions}\n"
        + ("موقعیت‌ها:\n" + "\n".join(open_lines) if open_lines else "موقعیت بازی وجود ندارد.")
        + "\nهیچ سفارش واقعی به نوبیتکس ارسال نشده است."
    )
    completion_notice_result = bale_sender(
        completed_notice, token=bale_token, chat_id=bale_chat_id
    )

    ordinary_stages = {}
    explosive_stages = {}
    for row in scan.get("results", []):
        ordinary_stage = str((row.get("ordinary_opportunity") or {}).get("stage", "missing"))
        explosive_stage = str((row.get("explosive_opportunity") or {}).get("stage", "missing"))
        ordinary_stages[ordinary_stage] = ordinary_stages.get(ordinary_stage, 0) + 1
        explosive_stages[explosive_stage] = explosive_stages.get(explosive_stage, 0) + 1

    action_by_symbol = {
        str(item.get("symbol", "")).upper(): item
        for item in execution.get("actions", []) if isinstance(item, dict)
    }
    # Keep a compact decision record for EVERY successfully analyzed market.
    # This is diagnostic only: it never changes entry gates or order execution.
    market_diagnostics = []
    for row in scan.get("results", []):
        analysis = row.get("analysis") or {}
        ordinary = row.get("ordinary_opportunity") or {}
        explosive = row.get("explosive_opportunity") or {}
        setup = analysis.get("setup") or {}
        fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
        frames = analysis.get("timeframes") or {}
        timeframe_diagnostics = {}
        for timeframe in ("5m", "15m", "1h", "4h"):
            frame = frames.get(timeframe) or {}
            structure = frame.get("market_structure") or {}
            timeframe_diagnostics[timeframe] = {
                "status": frame.get("status"),
                "structure": structure.get("status"),
                "rsi14": frame.get("rsi14"),
                "rvol20": frame.get("rvol20"),
            }
        symbol = str(row.get("symbol", "")).upper()
        market_diagnostics.append({
            "symbol": symbol,
            "price_toman": row.get("price_toman"),
            "day_change_percent": row.get("day_change_percent"),
            "analysis_status": analysis.get("status"),
            "ordinary_stage": ordinary.get("stage"),
            "ordinary_score": ordinary.get("score"),
            "ordinary_reasons": ordinary.get("reasons") or [],
            "ordinary_blocks": ordinary.get("blocks") or [],
            "explosive_stage": explosive.get("stage"),
            "explosive_reasons": explosive.get("reasons") or [],
            "setup_stage": setup.get("stage"),
            "setup_reasons": setup.get("reasons") or [],
            "timeframes": timeframe_diagnostics,
            "fast_momentum": {
                "early_impulse": fast.get("early_impulse"),
                "volume_demand_confirmed": fast.get("volume_demand_confirmed"),
                "windows": fast.get("windows") or {},
            },
            "paper_action": action_by_symbol.get(symbol),
        })
    # Retain the former focused list for quick review of promising setups.
    entry_diagnostics = [
        item for item in market_diagnostics
        if item.get("explosive_stage") == "explosive_entry_candidate"
        or item.get("setup_stage") == "momentum_alert"
        or (item.get("fast_momentum") or {}).get("early_impulse") is True
    ]

    summary = {
        "ok": True,
        "mode": "paper_analysis_only",
        "trading_enabled": False,
        "eligible_markets": scan["eligible_market_count"],
        "selected_markets": scan["selected_market_count"],
        "scanned_markets": scan["scanned_market_count"],
        "failed_markets": scan["failed_market_count"],
        "market_failures": scan.get("failures", []),
        "scan_request_count": scan.get("request_count"),
        "scan_elapsed_seconds": scan_elapsed_seconds,
        "request_metrics": scan.get("request_metrics", {}),
        "slowest_symbols": scan.get("slowest_symbols", []),
        "entry_diagnostics": entry_diagnostics[:12],
        "market_diagnostics": market_diagnostics,
        "market_diagnostics_count": len(market_diagnostics),
        "ordinary_entry_stages": ordinary_stages,
        "explosive_stages": explosive_stages,
        "state_version": saved.get("version"),
        "alerts_generated": len(scan["alerts"]),
        "scan_start_notice_sent": bool(start_notice_result.get("sent")),
        "scan_completion_notice_sent": bool(completion_notice_result.get("sent")),
        "alerts_sent": sent,
        "alerts_failed": failed,
        "paper_orders_executed": execution["paper_orders_executed"],
        "paper_open_positions": execution["open_positions"],
        "paper_actions": execution["actions"],
        "paper_execution_errors": execution["errors"],
        "risk_percent_per_trade": execution["risk_percent_per_trade"],
        "risk_budget_per_trade_toman": execution["risk_budget_per_trade_toman"],
        "assumed_fee_rate_per_side": execution["assumed_fee_rate_per_side"],
        "assumed_entry_slippage_rate": execution["assumed_entry_slippage_rate"],
        "assumed_exit_slippage_rate": execution["assumed_exit_slippage_rate"],
        "max_position_allocation_fraction": execution["max_position_allocation_fraction"],
        "order_authorized": False,
        "next_cursor": scan["last_scanned_symbol"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if scan["failed_market_count"] and not scan["scanned_market_count"]:
        raise RunnerError("No market could be analyzed; state cursor was not advanced")
    return summary


def main():
    try:
        batch = int(os.environ.get("SCAN_BATCH_SIZE", "162"))
        delay = float(os.environ.get("NOBITEX_REQUEST_DELAY_SECONDS", "0.75"))
        run_once(
            bridge_url=os.environ.get("CLOUDFLARE_STATE_URL", ""),
            bridge_token=os.environ.get("CLOUDFLARE_STATE_TOKEN", ""),
            bale_token=os.environ.get("BALE_BOT_TOKEN", ""),
            bale_chat_id=os.environ.get("BALE_CHAT_ID", ""),
            batch_size=batch,
            request_delay_seconds=delay,
        )
    except (RunnerError, ValueError) as exc:
        print(f"RUNNER_ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
