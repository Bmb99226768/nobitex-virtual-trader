"""Auditable net performance statistics and Persian report formatting."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal


def _d(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else Decimal("0")
    except Exception:
        return Decimal("0")


def _trade_return_percent(trade):
    pnl = _d(trade.get("realized_pnl_toman"))
    cost = _d(trade.get("allocated_entry_cost_toman"))
    if cost <= 0:
        return None
    return pnl * Decimal("100") / cost


def _group_metrics(trades):
    pnls = [_d(t.get("realized_pnl_toman")) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    returns = [_trade_return_percent(t) for t in trades]
    win_returns = [r for r in returns if r is not None and r > 0]
    loss_returns = [r for r in returns if r is not None and r < 0]
    gross_profit = sum(wins, Decimal("0"))
    gross_loss = abs(sum(losses, Decimal("0")))
    avg_win = gross_profit / len(wins) if wins else Decimal("0")
    avg_loss = sum(losses, Decimal("0")) / len(losses) if losses else Decimal("0")
    win_rate = Decimal(len(wins)) / len(pnls) if pnls else Decimal("0")
    loss_rate = Decimal(len(losses)) / len(pnls) if pnls else Decimal("0")
    expectancy = win_rate * avg_win + loss_rate * avg_loss
    return {
        "trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": sum(1 for p in pnls if p == 0),
        "win_rate_percent": float(win_rate * 100),
        "net_pnl_toman": float(sum(pnls, Decimal("0"))),
        "average_win_toman": float(avg_win),
        "average_loss_toman": float(avg_loss),
        "average_win_exceeds_average_loss": bool(avg_win > abs(avg_loss)) if wins and losses else None,
        "average_win_percent": float(sum(win_returns, Decimal("0")) / len(win_returns)) if win_returns else None,
        "average_loss_percent": float(sum(loss_returns, Decimal("0")) / len(loss_returns)) if loss_returns else None,
        "payoff_ratio": float(avg_win / abs(avg_loss)) if avg_win > 0 and avg_loss < 0 else None,
        "break_even_win_rate_percent": float(abs(avg_loss) / (avg_win + abs(avg_loss)) * 100) if avg_win > 0 and avg_loss < 0 else None,
        "profit_factor": float(gross_profit / gross_loss) if gross_loss > 0 else (None if gross_profit == 0 else "infinite"),
        "expectancy_per_trade_toman": float(expectancy),
        "positive_expectancy": bool(expectancy > 0) if pnls else None,
        "gross_profit_toman": float(gross_profit),
        "gross_loss_toman": float(gross_loss),
    }


def build_trade_performance_metrics(closed_trades, *, as_of=None, lookback_days=5):
    """Return all-time and recent net metrics, split by engine; exclude open P/L."""
    trades = list(closed_trades or [])

    def summarize(items):
        groups = {}
        for trade in items:
            strategy = str(trade.get("strategy") or "legacy")
            groups.setdefault(strategy, []).append(trade)
        return {
            "overall": _group_metrics(items),
            "by_engine": {key: _group_metrics(value) for key, value in sorted(groups.items())},
        }

    timestamp = int(as_of if as_of is not None else datetime.now(timezone.utc).timestamp())
    days = max(1, int(lookback_days))
    cutoff = timestamp - days * 86400
    recent = []
    for trade in trades:
        try:
            closed_at = int(trade.get("timestamp"))
        except (TypeError, ValueError, OverflowError):
            continue
        if cutoff <= closed_at <= timestamp:
            recent.append(trade)
    all_time = summarize(trades)
    recent_summary = summarize(recent)
    return {
        "scope": "all_closed_trades",
        **all_time,
        "last_5_days": {
            **recent_summary,
            "from_timestamp": cutoff,
            "through_timestamp": timestamp,
            "trades_with_timestamps": len(recent),
        },
    }


def build_five_day_report(*, initial_capital, closed_trades, open_positions,
                          cash, equity_history=(), rejected_opportunities=(),
                          as_of=None):
    """Build auditable statistics; open P/L is never counted as realized P/L."""
    initial = _d(initial_capital)
    cash_value = _d(cash)
    trades = list(closed_trades or [])
    metrics = build_trade_performance_metrics(trades)
    overall = metrics["overall"]
    pnls = [_d(t.get("realized_pnl_toman")) for t in trades]
    wins = [x for x in pnls if x > 0]
    losses = [x for x in pnls if x < 0]
    realized = sum(pnls, Decimal("0"))
    unrealized = Decimal("0")
    partial_realized = Decimal("0")
    open_lines = []
    for pos in open_positions or []:
        qty = _d(pos.get("quantity"))
        mark = _d(pos.get("mark_price_toman"))
        cost = _d(pos.get("total_entry_cost_toman"))
        pnl = qty * mark - cost
        partial_pnl = _d(pos.get("realized_pnl_accumulated_toman"))
        unrealized += pnl
        partial_realized += partial_pnl
        strategy = str(pos.get("strategy") or "legacy")
        engine_label = "موتور انفجاری" if strategy == "explosive" else (
            "موتور روند چندروزه" if strategy == "swing" else "قدیمی/نامشخص"
        )
        open_lines.append(
            f"- {pos.get('symbol')} ({engine_label}): مقدار {qty}، قیمت مرجع {mark:,.2f}، "
            f"سود/زیان تحقق‌نیافته {pnl:,.0f} تومان، "
            f"تحقق‌یافته از خروج پله‌ای {partial_pnl:,.0f} تومان"
        )
    best = max(pnls) if pnls else Decimal("0")
    worst = min(pnls) if pnls else Decimal("0")
    average_win = sum(wins, Decimal("0")) / len(wins) if wins else Decimal("0")
    average_loss = sum(losses, Decimal("0")) / len(losses) if losses else Decimal("0")
    win_rate = Decimal(len(wins)) * 100 / len(trades) if trades else Decimal("0")
    realized_total = realized + partial_realized
    return_pct = realized_total * 100 / initial if initial > 0 else Decimal("0")

    peak = None
    max_drawdown = Decimal("0")
    for value in equity_history or []:
        equity = _d(value)
        peak = equity if peak is None else max(peak, equity)
        if peak and peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) * 100 / peak)

    timestamp = int(as_of if as_of is not None else datetime.now(timezone.utc).timestamp())
    heading = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
    rejected = list(rejected_opportunities or [])
    labels = {
        "explosive": "موتور انفجاری کوتاه‌مدت",
        "swing": "موتور روند ۲ تا ۵ روزه",
        "ordinary": "معاملات قدیمی (پیش از تفکیک موتورها)",
        "legacy": "معاملات بدون برچسب موتور",
    }
    engine_lines = []
    for key, value in sorted(metrics["by_engine"].items()):
        engine_lines.append(
            f"- {labels.get(key, key)}: {value['trades']} معامله؛ برد {value['wins']}؛ "
            f"باخت {value['losses']}؛ میانگین سود {value['average_win_toman']:,.0f} تومان "
            f"({value['average_win_percent'] if value['average_win_percent'] is not None else 'نامشخص'}٪)؛ "
            f"میانگین زیان {value['average_loss_toman']:,.0f} تومان "
            f"({value['average_loss_percent'] if value['average_loss_percent'] is not None else 'نامشخص'}٪)؛ "
            f"Payoff={value['payoff_ratio'] if value['payoff_ratio'] is not None else 'نامشخص'}؛ "
            f"Expectancy={value['expectancy_per_trade_toman']:,.0f} تومان؛ "
            f"Profit Factor={value['profit_factor']}"
        )
    lines = [
        f"گزارش عملکرد معامله‌گر مجازی نوبیتکس — {heading}",
        "━━━━━━━━━━━━━━━━━━",
        f"تعداد معاملات بسته‌شده: {len(trades)}",
        f"معاملات سودده: {len(wins)} | زیان‌ده: {len(losses)}",
        f"درصد برد: {win_rate:.1f}٪",
        f"سود/زیان خالص تحقق‌یافته پس از هزینه‌ها: {realized_total:,.0f} تومان",
        f"بازده نسبت به سرمایه اولیه: {return_pct:.2f}٪",
        f"میانگین سود معامله برنده: {average_win:,.0f} تومان",
        f"میانگین زیان معامله بازنده: {average_loss:,.0f} تومان",
        f"میانگین سود درصدی برنده‌ها: {overall['average_win_percent'] if overall['average_win_percent'] is not None else 'نامشخص'}٪",
        f"میانگین زیان درصدی بازنده‌ها: {overall['average_loss_percent'] if overall['average_loss_percent'] is not None else 'نامشخص'}٪",
        f"نسبت میانگین سود به میانگین زیان (Payoff): {overall['payoff_ratio']}",
        f"نرخ برد سربه‌سر موردنیاز: {overall['break_even_win_rate_percent'] if overall['break_even_win_rate_percent'] is not None else 'نامشخص'}٪",
        f"امید ریاضی خالص هر معامله: {overall['expectancy_per_trade_toman']:,.0f} تومان",
        f"Profit Factor: {overall['profit_factor']}",
        f"بهترین معامله: {best:,.0f} تومان | بدترین معامله: {worst:,.0f} تومان",
        f"بیشترین افت سرمایه ثبت‌شده: {max_drawdown:.2f}٪",
        "عملکرد تفکیکی موتورها:",
        *(engine_lines or ["- هنوز معامله بسته‌شده‌ای برای سنجش موتورها وجود ندارد"]),
        f"موجودی نقد مجازی: {cash_value:,.0f} تومان",
        f"سود/زیان تحقق‌نیافته موقعیت‌های باز: {unrealized:,.0f} تومان",
        "موقعیت‌های باز:",
        *(open_lines or ["- ندارد"]),
        f"فرصت‌های ردشده ثبت‌شده: {len(rejected)}",
        "توجه: آمار معاملات بسته‌شده پس از کارمزد و لغزش ثبت‌شده محاسبه می‌شود؛ موقعیت‌های باز جدا هستند.",
        "این گزارش مربوط به شبیه‌سازی است و تضمین‌کننده اجرای واقعی نیست.",
    ]
    return "\n".join(lines)
