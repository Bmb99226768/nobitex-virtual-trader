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




def _paper_trade_messages(actions, broker=None):
    """Build auditable Bale notifications for simulated fills and stop changes."""
    messages = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "نامشخص")
        action = str(item.get("action") or "")
        if action.startswith("buy_"):
            room = item.get("reward_room") or {}
            stop = item.get("stop_price")
            details = [
                f"وضعیت سفارش: {action.removeprefix('buy_')}",
                f"مقدار پرشده: {item.get('quantity')}",
                f"میانگین قیمت اجرا: {item.get('average_fill_price')} تومان",
                f"حد ضرر اولیه: {stop} تومان",
                f"ریسک بودجه‌ای معامله: {item.get('risk_budget_toman')} تومان",
                f"زیان برآوردی تا حد ضرر: {item.get('estimated_loss_toman')} تومان",
                f"ارزش موقعیت: {item.get('position_value_toman')} تومان",
                f"فضای سود خالص تخمینی: {room.get('net_room_percent', 'نامشخص')}٪",
                f"نسبت سود به ریسک: {room.get('reward_risk_ratio', 'نامشخص')}",
                f"دلیل/مرحله ورود: {item.get('entry_reason') or item.get('entry_stage') or 'تأیید فیلترهای ورود'}",
                f"استراتژی: {item.get('strategy', 'ordinary')}",
            ]
            messages.append({"symbol": symbol, "message":
                "🟢 خرید مجازی انجام شد — " + symbol + "\n" +
                "\n".join(details) +
                "\nاین معامله کاملاً مجازی است؛ هیچ سفارش واقعی در نوبیتکس ثبت نشده است."})
        elif action == "exit_submitted":
            order = item.get("exit_order") or {}
            filled = order.get("filled_quantity")
            if not filled or float(filled) <= 0:
                continue
            pnl = None
            pnl_percent = None
            if broker is not None:
                position = broker.positions.get(symbol)
                if position is not None:
                    pnl = float(position.realized_pnl_accumulated)
                    basis = float(position.trade_entry_cost or 0)
                    pnl_percent = pnl / basis * 100 if basis else None
                else:
                    closed = next((trade for trade in reversed(broker.closed_trades)
                                   if trade.get("symbol") == symbol), None)
                    if closed:
                        pnl = float(closed.get("realized_pnl_toman", 0))
                        basis = float(closed.get("allocated_entry_cost_toman", 0))
                        pnl_percent = pnl / basis * 100 if basis else None
            pnl_text = "در انتظار تکمیل محاسبه" if pnl is None else f"{pnl:,.0f} تومان ({pnl_percent:+.2f}٪)"
            messages.append({"symbol": symbol, "message":
                f"🔴 فروش مجازی انجام شد — {symbol}\n"
                f"وضعیت سفارش: {order.get('status', 'نامشخص')}\n"
                f"مقدار فروخته‌شده: {filled}\n"
                f"میانگین قیمت اجرا: {order.get('average_fill_price')} تومان\n"
                f"حد ضرر هنگام خروج: {item.get('stop_price')} تومان\n"
                f"سود/زیان تحقق‌یافته تا این لحظه: {pnl_text}\n"
                "این خروج شبیه‌سازی شده است؛ هیچ سفارش واقعی در نوبیتکس ثبت نشده است."})
        elif item.get("stop_raised"):
            messages.append({"symbol": symbol, "message":
                f"🛡 حد ضرر مجازی افزایش یافت — {symbol}\n"
                f"حد قبلی: {item.get('previous_stop_price')} تومان\n"
                f"حد جدید: {item.get('stop_price')} تومان\n"
                "حد ضرر فقط در جهت محافظت از سرمایه بالا می‌رود."})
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
    # This private virtual trader reports confirmed paper fills only.
    # Generic early-wave alerts are intentionally not sent from this runner.
    sent = 0
    failed = 0

    payload = build_state_payload(state, scan, timestamp, broker.snapshot())
    saved = request_json(f"{base}/internal/state", method="POST",
                         token=secret, payload=payload)
    if saved.get("saved") is not True:
        raise RunnerError("Cloudflare did not confirm durable state save")

    # Notify simulated fills only after their portfolio state is durable.
    for event in _paper_trade_messages(execution["actions"], broker):
        message = event.get("message") or ""
        if not message:
            continue
        result = bale_sender(message, token=bale_token, chat_id=bale_chat_id)
        if result.get("sent"):
            sent += 1
        else:
            failed += 1

    # Mark the portfolio against the latest scanned prices so every cycle
    # reports cash, realized/unrealized PnL and total equity.
    mark_prices = {
        str(row.get("symbol", "")).upper(): row.get("price_toman")
        for row in scan.get("results", [])
        if row.get("symbol") and row.get("price_toman") is not None
    }
    portfolio = broker.mark_to_market(mark_prices)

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
        f"وجه نقد مجازی: {float(portfolio['cash_toman']):,.0f} تومان\n"
        f"سود/زیان تحقق‌یافته: {float(portfolio['realized_pnl_toman']):+,.0f} تومان\n"
        f"سود/زیان باز (برآوردی): {float(portfolio['unrealized_pnl_toman']):+,.0f} تومان\n"
        f"ارزش کل پرتفوی: {float(portfolio['equity_toman']):,.0f} تومان\n"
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
        "paper_portfolio": portfolio,
        "paper_closed_trades": broker.closed_trades,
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
