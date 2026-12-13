"""#33 先对全池排名，再在指定名次内筛选。仅持仓退出规则随网格变化。"""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import OrderIntent, Side
from aquant.strategies.behavior import observe
from aquant.strategies.ma_cross import _mean_decimal
from aquant.strength import BASE_PRICE, RANK_INPUT, StrongRotation, _Observer, qualifies


def rank_day(rows, top=5):
    """给当天所有有效股标明三种名次。先截取指定数量，再看形态，禁止向下递补。"""
    leaders = []
    if len({r["symbol"] for r in rows}) != len(rows) or len({r["date"] for r in rows}) > 1:
        raise ValueError("全池排名要求同一交易日且每股唯一。")
    for name, base in BASE_PRICE.items():
        field = name.replace("strong_", "rank_")
        ranked = sorted(rows, key=lambda r: (-(r["close_t"] / r[base]), -r["signal_amount"], r["symbol"]))
        for i, r in enumerate(ranked, 1):
            r[field] = i
            if i <= top:
                leaders.append(dict(
                    strategy=name, pool_rank=i, pool_size=len(rows), strength=r["close_t"] / r[base] - 1,
                    qualified=int(qualifies(name, r)), c2=r["c2"], avg_amount=r["avg_amount"],
                    prev_amount=r["prev_amount"], up5=r["up5"], **{key: r[key] for key in RANK_INPUT},
                ))
    return leaders


def build_panel(instruments, top=5):
    by_day = defaultdict(list)
    for symbol in sorted(instruments):
        x = instruments[symbol]
        DailyLedgerEngine().run(x.config, _Observer(by_day), x.bars, x.corp_actions,
                                x.security_info, x.trading_calendar)
    ranks, leaders = [], []
    for day in sorted(by_day):
        rows = by_day[day]
        leaders.extend(rank_day(rows, top))
        for r in rows:
            for key in ("c2", "avg_amount", "prev_amount", "up5"):
                del r[key]
        ranks.extend(rows)
    return ranks, leaders


@dataclass(frozen=True)
class ExitRules:
    days: int = 3
    loss: int = 3
    profit: int = 5


class GridRotation(StrongRotation):
    def __init__(self, name, leaders, top, exits):
        super().__init__(name, leaders)
        self.top = top
        self.exits = exits

    def params(self):
        return dict(super().params(), registration=7667879873, top=self.top,
                    loss=str(Decimal(self.exits.loss) / 100), profit=str(Decimal(self.exits.profit) / 100),
                    holding_limit=self.exits.days)

    def on_close(self, view, portfolio):
        if not portfolio.has_position:
            return super().on_close(view, portfolio)
        self.evidence = {}
        self.exit_type = ""
        prices = view.aligned_closes
        if portfolio.has_pending_exit or len(prices) < 21:
            return []
        p = observe(view)
        ma5, ma20 = _mean_decimal(prices[-5:]), _mean_decimal(prices[-20:])
        y5, y20 = _mean_decimal(prices[-6:-1]), _mean_decimal(prices[-21:-1])
        days, entry = portfolio.holding_trading_days, portfolio.entry_price_aligned
        if entry is None or entry <= 0:
            raise ValueError("缺少可比入场价")
        low, high = 100 - self.exits.loss, 100 + self.exits.profit
        if p.close_t <= (Decimal(low) / 100) * entry:
            self.exit_type, why = "stop", f"止损，收盘不高于成本的 {low}%"
        elif p.close_t >= (Decimal(high) / 100) * entry:
            self.exit_type, why = "take", f"止盈，收盘不低于成本的 {high}%"
        elif p.close_t < p.c1 and p.close_t < ma5:
            self.exit_type, why = "weak", f"走弱，低于昨收 {p.c1:.4f} 和 MA5 {ma5:.4f}"
        elif days >= self.exits.days:
            self.exit_type, why = "timeout", f"到期，已持有 {self.exits.days} 个交易日"
        else:
            return []
        order = OrderIntent(symbol=view.symbol, signal_date=view.as_of, side=Side.SELL, sell_all=True,
                            reason=f"{why}。第 {days} 日，今收 {p.close_t:.4f}，可比成交价 {entry:.4f}")
        self.evidence = dict(close_t=p.close_t, c1=p.c1, c2=p.c2, ma5=ma5, ma20=ma20,
                             prev_ma5=y5, prev_ma20=y20, prev_amount=p.prev_amount, high20=p.high20,
                             avg_amount=p.avg_amount, valid_window=p.valid_window,
                             entry_aligned=entry, held_at_signal=days, exit_type=self.exit_type)
        return [order]
