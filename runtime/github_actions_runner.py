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
from virtual_trader.bale import format_display_number
from virtual_trader.paper_broker import PaperBroker
from virtual_trader.paper_execution import PaperExecutionConfig, execute_paper_cycle
from virtual_trader.reporting import build_trade_performance_metrics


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


def _format_instance_message(message, label=None):
    """Prefix every Bale notification so independent paper portfolios stay distinguishable."""
    instance = str(label or os.environ.get("TRADER_INSTANCE_LABEL") or "اصلی").strip()
    return f"【ربات {instance}】\n{str(message)}"


def _send_bale(message, *, token, chat_id, timeout=15):
    if not token or not chat_id:
        return {"sent": False, "reason": "Bale secrets are not configured"}
    url = f"https://tapi.bale.ai/bot{token}/sendMessage"
    body = json.dumps({"chat_id": chat_id, "text": _format_instance_message(message)[:3900]},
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
    """Build Bale notifications only for simulated buy/sell fills."""
    messages = []
    for item in actions or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "نامشخص")
        action = str(item.get("action") or "")
        if action.startswith("buy_"):
            side = "خرید مجازی"
            order_status = action.removeprefix("buy_")
            qty = format_display_number(item.get("quantity"))
            price = format_display_number(item.get("average_fill_price"))
            stop = format_display_number(item.get("stop_price"))
            engine = str(item.get("entry_engine") or item.get("strategy") or "نامشخص")
            engine_label = "موتور انفجاری کوتاه‌مدت" if engine == "explosive" else (
                "موتور روند ۲ تا ۵ روزه" if engine == "swing" else engine
            )
            message = (
                f"🟢 {side} انجام شد — {symbol}\n"
                f"موتور ورود: {engine_label}\n"
                f"وضعیت سفارش: {order_status}\n"
                f"مقدار پرشده: {qty}\n"
                f"میانگین قیمت اجرا: {price} تومان\n"
                f"حد ضرر اولیه: {stop} تومان\n"
                "این معامله کاملاً مجازی است؛ هیچ سفارش واقعی در نوبیتکس ثبت نشده است."
            )
            messages.append({"symbol": symbol, "message": message})
        elif action == "monitoring_unavailable":
            stop = format_display_number(item.get("stop_price"))
            reason = str(item.get("reason") or "داده تازه بازار در دسترس نیست")
            message = (
                f"⚠️ هشدار نظارت بر موقعیت — {symbol}\n"
                "در این چرخه قیمت و دفتر سفارش تازه دریافت نشد؛ خروج یا تغییر حد ضرر انجام نشده است.\n"
                f"حد ضرر ثبت‌شده: {stop} تومان\n"
                f"علت: {reason}\n"
                "وضعیت معامله همچنان مجازی است."
            )
            messages.append({"symbol": symbol, "message": message})
        elif action == "exit_submitted":
            order = item.get("exit_order") or {}
            filled = order.get("filled_quantity")
            if not filled or float(filled) <= 0:
                continue
            status = str(order.get("status") or "نامشخص")
            price = format_display_number(order.get("average_fill_price"))
            realized = item.get("realized_pnl_toman")
            realized_percent = item.get("realized_pnl_percent")
            if realized is not None and realized_percent is not None:
                pnl_line = (
                    f"سود/زیان خالص این بخش: {format_display_number(realized)} تومان "
                    f"({format_display_number(realized_percent)}٪)\n"
                )
            else:
                pnl_line = "سود/زیان خالص این بخش: نامشخص؛ داده کافی برای محاسبه ثبت نشده است\n"
            message = (
                f"🔴 فروش مجازی انجام شد — {symbol}\n"
                f"وضعیت سفارش: {status}\n"
                f"مقدار فروخته‌شده: {format_display_number(filled)}\n"
                f"میانگین قیمت اجرا: {price} تومان\n"
                f"{pnl_line}"
                f"کارمزد فروش: {format_display_number(order.get('fees_toman', item.get('exit_fees_toman', 0)))} تومان\n"
                f"حد ضرر ثبت‌شده: {format_display_number(item.get('stop_price'))} تومان\n"
                "این خروج شبیه‌سازی شده است؛ هیچ سفارش واقعی در نوبیتکس ثبت نشده است."
            )
            messages.append({"symbol": symbol, "message": message})
    return messages


def _open_position_valuation(broker, scan_result, *, fee_rate=0.0025, slippage_rate=0.001):
    """Estimate net liquidation PnL from fresh bid depth; never changes broker state."""
    from decimal import Decimal

    rows = {str(row.get("symbol", "")).upper(): row for row in scan_result.get("results", [])}
    valuations = []
    for symbol, position in broker.positions.items():
        row = rows.get(str(symbol).upper()) or {}
        book = row.get("order_book") or {}
        bids = book.get("bids") or []
        remaining = position.quantity
        gross = Decimal("0")
        covered = Decimal("0")
        for level in bids:
            try:
                price = Decimal(str(level.get("price_toman")))
                available = Decimal(str(level.get("quantity")))
            except Exception:
                continue
            if price <= 0 or available <= 0:
                continue
            quantity = min(remaining, available)
            gross += quantity * price * (Decimal("1") - Decimal(str(slippage_rate)))
            covered += quantity
            remaining -= quantity
            if remaining <= Decimal("0.00000001"):
                break
        if covered <= 0:
            valuations.append({"symbol": symbol, "quantity": str(position.quantity),
                               "average_entry_price": str(position.average_entry_price),
                               "status": "missing_bid_depth"})
            continue
        net_proceeds = gross * (Decimal("1") - Decimal(str(fee_rate)))
        allocated_cost = position.total_entry_cost * (covered / position.quantity)
        pnl = net_proceeds - allocated_cost
        valuations.append({
            "symbol": symbol,
            "quantity": str(position.quantity),
            "average_entry_price": str(position.average_entry_price),
            "covered_quantity": str(covered),
            "depth_complete": remaining <= Decimal("0.00000001"),
            "best_bid_toman": str(bids[0].get("price_toman")),
            "estimated_net_liquidation_toman": str(net_proceeds),
            "allocated_entry_cost_toman": str(allocated_cost),
            "estimated_unrealized_net_pnl_toman": str(pnl),
            "estimated_unrealized_net_pnl_percent": str(
                (pnl / allocated_cost * Decimal("100")) if allocated_cost > 0 else Decimal("0")
            ),
        })
    return valuations


def build_state_payload(state, scan_result, timestamp, broker_snapshot=None):
    return {
        "expected_version": int(state["version"]),
        "timestamp": int(timestamp),
        "broker_snapshot": broker_snapshot if broker_snapshot is not None else state["broker_snapshot"],
        "wave_states": scan_result["wave_states"],
        "last_scanned_symbol": scan_result["last_scanned_symbol"],
    }


def run_once(*, bridge_url, bridge_token, bale_token="", bale_chat_id="",
             batch_size=162, request_delay_seconds=0.75, scan_concurrency=4, now=None,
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

    scan_started_at = time.monotonic()
    scan = run_scan_cycle(
        client,
        last_scanned_symbol=state.get("last_scanned_symbol"),
        open_positions=open_positions,
        wave_states=state.get("wave_states") or {},
        now=timestamp,
        batch_size=batch_size,
        request_delay_seconds=request_delay_seconds,
        max_concurrency=scan_concurrency,
        scan_all_markets=True,
        **({"analysis_fn": analysis_fn} if analysis_fn is not None else {}),
        **({"wave_classifier": wave_classifier} if wave_classifier is not None else {}),
    )
    scan_elapsed_seconds = round(time.monotonic() - scan_started_at, 2)
    execution = execute_paper_cycle(
        broker, scan, timestamp=timestamp,
        config=paper_config or PaperExecutionConfig(),
    )
    payload = build_state_payload(state, scan, timestamp, broker.snapshot())
    saved = request_json(f"{base}/internal/state", method="POST",
                         token=secret, payload=payload)
    if saved.get("saved") is not True:
        raise RunnerError("Cloudflare did not confirm durable state save")

    # Wave alerts are informational and independent of paper-entry approval.
    # Send them only after the updated wave state is durably persisted.
    # Respect the workflow switch for ALL Bale messages. In particular,
    # a disabled main workflow must not leak informational or paper-trade
    # messages into the test chat.
    notifications_enabled = str(
        os.environ.get("BALE_NOTIFICATIONS_ENABLED", "true")
    ).strip().lower() not in {"0", "false", "no", "off"}

    alert_sent = 0
    alert_failed = 0
    paper_sent = 0
    paper_failed = 0
    if notifications_enabled:
        # Wave alerts are informational and independent of paper-entry approval.
        # Send them only after the updated wave state is durably persisted.
        for alert in scan.get("alerts", []):
            if not isinstance(alert, dict):
                continue
            message = str(alert.get("message") or "").strip()
            if not message:
                continue
            result = bale_sender(message, token=bale_token, chat_id=bale_chat_id)
            if result.get("sent"):
                alert_sent += 1
            else:
                alert_failed += 1

        # Simulated trade fills remain a separate notification category.
        for event in _paper_trade_messages(execution["actions"]):
            message = event.get("message") or ""
            if not message:
                continue
            result = bale_sender(message, token=bale_token, chat_id=bale_chat_id)
            if result.get("sent"):
                paper_sent += 1
            else:
                paper_failed += 1

    ordinary_stages = {}
    explosive_stages = {}
    swing_stages = {}
    for row in scan.get("results", []):
        ordinary_stage = str((row.get("ordinary_opportunity") or {}).get("stage", "missing"))
        explosive_stage = str((row.get("explosive_opportunity") or {}).get("stage", "missing"))
        ordinary_stages[ordinary_stage] = ordinary_stages.get(ordinary_stage, 0) + 1
        explosive_stages[explosive_stage] = explosive_stages.get(explosive_stage, 0) + 1
        swing_stage = str((row.get("swing_opportunity") or {}).get("stage", "missing"))
        swing_stages[swing_stage] = swing_stages.get(swing_stage, 0) + 1

    action_by_symbol = {
        str(item.get("symbol", "")).upper(): item
        for item in execution.get("actions", []) if isinstance(item, dict)
    }
    # Keep a compact decision record for EVERY scanned market, not only
    # candidates. This makes a zero-entry cycle explainable without guessing
    # which hidden gate rejected a symbol.
    entry_diagnostics = []
    entry_reason_counts = {}
    entry_block_counts = {}

    def collect_decision_text(engine, decision):
        decision = decision if isinstance(decision, dict) else {}
        reasons = decision.get("reasons") or []
        blocks = decision.get("blocks") or []
        if isinstance(reasons, str):
            reasons = [reasons]
        if isinstance(blocks, str):
            blocks = [blocks]
        reasons = [str(value) for value in reasons if value]
        blocks = [str(value) for value in blocks if value]
        for reason in reasons:
            key = f"{engine}: {reason}"
            entry_reason_counts[key] = entry_reason_counts.get(key, 0) + 1
        for reason in blocks:
            key = f"{engine}: {reason}"
            entry_block_counts[key] = entry_block_counts.get(key, 0) + 1
        return reasons, blocks

    for row in scan.get("results", []):
        analysis = row.get("analysis") or {}
        ordinary = row.get("ordinary_opportunity") or {}
        explosive = row.get("explosive_opportunity") or {}
        swing = row.get("swing_opportunity") or {}
        setup = analysis.get("setup") or {}
        fast = ((analysis.get("short_wave") or {}).get("fast_momentum") or {})
        symbol = str(row.get("symbol", "")).upper()

        ordinary_reasons, ordinary_blocks = collect_decision_text("ordinary", ordinary)
        explosive_reasons, explosive_blocks = collect_decision_text("explosive", explosive)
        swing_reasons, swing_blocks = collect_decision_text("swing", swing)
        setup_reasons, setup_blocks = collect_decision_text("setup", setup)

        entry_diagnostics.append({
            "symbol": symbol,
            "price_toman": row.get("price_toman"),
            "price_source": row.get("price_source"),
            "analysis_status": analysis.get("status"),
            "ordinary": {
                "stage": ordinary.get("stage"),
                "score": ordinary.get("score"),
                "reasons": ordinary_reasons,
                "blocks": ordinary_blocks,
            },
            "explosive": {
                "stage": explosive.get("stage"),
                "score": explosive.get("score"),
                "reasons": explosive_reasons,
                "blocks": explosive_blocks,
                "short_window_returns": explosive.get("short_window_returns"),
            },
            "swing": {
                "stage": swing.get("stage"),
                "score": swing.get("score"),
                "reasons": swing_reasons,
                "blocks": swing_blocks,
                "metrics": swing.get("metrics") or {},
            },
            "setup": {
                "stage": setup.get("stage"),
                "reasons": setup_reasons,
                "blocks": setup_blocks,
                "entry_context": setup.get("entry_context") or {},
            },
            "fast_momentum": {
                "early_impulse": fast.get("early_impulse"),
                "volume_demand_confirmed": fast.get("volume_demand_confirmed"),
                "windows": fast.get("windows") or {},
            },
            "paper_action": action_by_symbol.get(symbol),
        })

    def ranked_counts(counts):
        return [
            {"reason": reason, "count": count}
            for reason, count in sorted(
                counts.items(), key=lambda item: (-item[1], item[0])
            )
        ]

    position_valuations = _open_position_valuation(broker, scan)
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
        "scan_concurrency": scan_concurrency,
        "scan_elapsed_seconds": scan_elapsed_seconds,
        "request_metrics": scan.get("request_metrics", {}),
        "slowest_symbols": scan.get("slowest_symbols", []),
        "entry_diagnostic_markets": len(entry_diagnostics),
        "entry_diagnostics": entry_diagnostics,
        "entry_reason_counts": ranked_counts(entry_reason_counts),
        "entry_block_counts": ranked_counts(entry_block_counts),
        "ordinary_entry_stages": ordinary_stages,
        "explosive_stages": explosive_stages,
        "swing_stages": swing_stages,
        "state_version": saved.get("version"),
        "bale_notifications_enabled": notifications_enabled,
        "alerts_generated": len(scan["alerts"]),
        "alerts_sent": alert_sent,
        "alerts_failed": alert_failed,
        "paper_notifications_sent": paper_sent,
        "paper_notifications_failed": paper_failed,
        "paper_orders_executed": execution["paper_orders_executed"],
        "paper_open_positions": execution["open_positions"],
        "open_position_valuations": position_valuations,
        "paper_actions": execution["actions"],
        "entry_capacity_rejections": execution.get("entry_capacity_rejections", []),
        "paper_execution_errors": execution["errors"],
        "trade_performance": build_trade_performance_metrics(broker.closed_trades, as_of=timestamp),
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
        concurrency = int(os.environ.get("SCAN_CONCURRENCY", "4"))
        run_once(
            bridge_url=os.environ.get("CLOUDFLARE_STATE_URL", ""),
            bridge_token=os.environ.get("CLOUDFLARE_STATE_TOKEN", ""),
            bale_token=os.environ.get("BALE_BOT_TOKEN", ""),
            bale_chat_id=os.environ.get("BALE_CHAT_ID", ""),
            batch_size=batch,
            request_delay_seconds=delay,
            scan_concurrency=concurrency,
        )
    except (RunnerError, ValueError) as exc:
        print(f"RUNNER_ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
