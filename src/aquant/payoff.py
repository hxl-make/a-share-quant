"""#35 预登记 7668082611，#37 预登记 7668911592。两轮共用原始入场和退出判断。"""

from decimal import Decimal

from aquant.models import OrderIntent, Side


ENTRY = {"pay_anchor": "ma_anchor_break", "pay_reclaim": "strong_reclaim", "pay_floor": "strong_reclaim"}
PAYOFF = tuple(ENTRY)
REFINE = ("c_add", "c_weight", "c_trail")
ENTRY.update(dict.fromkeys(REFINE, "strong_reclaim"))
WEIGHTS = tuple(Decimal(x) / 100 for x in (24, 22, 20, 18, 16))
REASONS = {
    "stop": "止损，收盘不高于实际买价的 97%",
    "stalled": "从第 3 日起未保住盈利",
    "trail": "从持仓最高收盘回撤至少 8%",
    "scratch": "收盘不高于实际买价",
    "floor": "跌破此前五日最低收盘",
}


def exit_rule(name, prices, entry, days):
    """prices 和 entry 均由账本在当日对齐。停牌也算持有日，P 不含入场前的收盘。"""
    if name not in ENTRY or not 1 <= days <= len(prices) or entry is None or entry <= 0:
        raise ValueError("候选、持有期或可比入场价无效。")
    c = prices[-1]
    if name in ("pay_floor", *REFINE):
        if len(prices) < 6:
            raise ValueError("缺少此前五日收盘。")
        if c <= entry:
            return "scratch"
        if c < min(prices[-6:-1]):
            return "floor"
        if name == "c_trail" and c <= Decimal("0.92") * max(prices[-days:]):
            return "trail"
        return ""
    if c <= Decimal("0.97") * entry:
        return "stop"
    if days >= 3 and c <= entry:
        return "stalled"
    return "trail" if c <= Decimal("0.92") * max(prices[-days:]) else ""


def exit_signal(name, view, portfolio):
    """只记录首次退出收盘的条件，重试由原账本执行。"""
    if portfolio.has_pending_exit:
        return [], {}
    prices, entry, days = view.aligned_closes, portfolio.entry_price_aligned, portfolio.holding_trading_days
    rule = exit_rule(name, prices, entry, days)
    if not rule:
        return [], {}
    peak, low = max(prices[-days:]), min(prices[-6:-1])
    info = dict(close_t=prices[-1], entry_aligned=entry, held_at_signal=days, exit_type=rule,
                peak_close=peak, low5=low)
    intent = OrderIntent(
        symbol=view.symbol, side=Side.SELL, signal_date=view.as_of, sell_all=True,
        reason=(f"{REASONS[rule]}。持有第 {days} 日，今收 {prices[-1]:.4f}，买价 {entry:.4f}，"
                f"持仓最高收盘 {peak:.4f}，前五日最低收盘 {low:.4f}"),
    )
    return [intent], info
