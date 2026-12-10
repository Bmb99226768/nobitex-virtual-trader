"""Persian five-day paper-trading performance report formatter."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal


def _d(value):
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal("0")


def build_five_day_report(*, initial_capital, closed_trades, open_positions,
                          cash, equity_history=(), rejected_opportunities=(),
                          as_of=None):
    """Build auditable statistics; open P/L is never counted as realized P/L."""
    initial = _d(initial_capital)
    cash_value = _d(cash)
    trades = list(closed_trades or [])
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
        open_lines.append(
            f"- {pos.get('symbol')}: مقدار {qty}، قیمت مرجع {mark:,.2f}، "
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
            drawdown = (peak - equity) * 100 / peak
            max_drawdown = max(max_drawdown, drawdown)

    timestamp = int(as_of if as_of is not None else datetime.now(timezone.utc).timestamp())
    heading = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
    rejected = list(rejected_opportunities or [])
    lines = [
        f"گزارش پنج‌روزه معامله‌گر مجازی نوبیتکس — {heading}",
        "━━━━━━━━━━━━━━━━━━",
        f"تعداد معاملات بسته‌شده: {len(trades)}",
        f"معاملات سودده: {len(wins)} | زیان‌ده: {len(losses)}",
        f"درصد برد: {win_rate:.1f}٪",
        f"سود/زیان خالص تحقق‌یافته پس از هزینه‌ها: {realized_total:,.0f} تومان",
        f"از این مقدار، تحقق‌یافته از خروج پله‌ای موقعیت‌های باز: {partial_realized:,.0f} تومان",
        f"بازده نسبت به سرمایه اولیه: {return_pct:.2f}٪",
        f"میانگین سود معامله برنده: {average_win:,.0f} تومان",
        f"میانگین زیان معامله بازنده: {average_loss:,.0f} تومان",
        f"بهترین معامله: {best:,.0f} تومان | بدترین معامله: {worst:,.0f} تومان",
        f"بیشترین افت سرمایه ثبت‌شده: {max_drawdown:.2f}٪",
        f"موجودی نقد مجازی: {cash_value:,.0f} تومان",
        f"سود/زیان تحقق‌نیافته موقعیت‌های باز: {unrealized:,.0f} تومان",
        "موقعیت‌های باز:",
        *(open_lines or ["- ندارد"]),
        f"فرصت‌های ردشده ثبت‌شده: {len(rejected)}",
        "توجه: سود/زیان موقعیت‌های باز در سود تحقق‌یافته محاسبه نشده است.",
        "این گزارش مربوط به شبیه‌سازی است و تضمین‌کننده اجرای واقعی نیست.",
    ]
    return "\n".join(lines)
