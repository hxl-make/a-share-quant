"""#31 横截面选择。只从每个交易日当时的视图构造特征，先全池排名再筛选。"""

from collections import defaultdict
from decimal import Decimal

from aquant.engine.ledger import DailyLedgerEngine
from aquant.strategies import Strategy
from aquant.strategies.behavior import observe
from aquant.strategies.rotation import ExitRules, _Rotation


BASE_PRICE = {"strong_break": "high20", "strong_trend": "c5", "strong_reclaim": "c1"}
STRONG = tuple(BASE_PRICE)
LABEL = dict(zip(STRONG, ("突破领先", "多日领涨", "反攻领先"), strict=True))
STRENGTH_FIELDS = ["strength", "pool_rank", "pool_size", "up5"]
RANK_INPUT = "date symbol close_t c1 c5 high20 signal_amount".split()


class _Observer(Strategy):
    """用单股账本生成带公司行为的 T 日价格，不发单，也不读取账户。"""

    def __init__(self, days):
        self.days = days

    def on_close(self, view, portfolio):
        c = view.aligned_closes
        if len(c) < 21:
            return []
        p = observe(view)
        if p.valid_window:
            self.days[view.as_of].append(dict(
                date=view.as_of, symbol=view.symbol, close_t=p.close_t, c1=p.c1, c2=p.c2,
                c5=c[-6], high20=p.high20, avg_amount=p.avg_amount, signal_amount=p.amount,
                prev_amount=p.prev_amount, up5=sum(c[-i] > c[-i-1] for i in range(1, 6)),
            ))
        return []


def qualifies(name, row):
    c, a = row["close_t"], row["signal_amount"]
    if name == "strong_break":
        return c > row["high20"] and a >= Decimal("1.5") * row["avg_amount"]
    if name == "strong_trend":
        return (c > row["c5"] and row["up5"] >= 3 and c > row["high20"]
                and a > row["avg_amount"])
    if name == "strong_reclaim":
        return row["c1"] <= Decimal("0.97") * row["c2"] and c > row["c2"] and a > row["prev_amount"]
    raise ValueError(f"未登记的强信号 {name}")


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


class StrongRotation(_Rotation):
    """不注册为单股策略。买入须查当日榜单，止损、止盈、走弱和到期沿用 #29。"""

    def __init__(self, name, leaders, top=5, exits=ExitRules()):
        super().__init__(exits)
        self.top = top
        self.name, self.leaders = name, leaders

    def params(self):
        return {**super().params(), "registration": 7667879873, "top": self.top, "position_weight": "0.20"}

    def on_close(self, view, portfolio):
        self.leader = self.leaders.get((view.as_of, view.symbol))
        if not portfolio.has_position and not self.leader:
            return []
        orders = super().on_close(view, portfolio)
        if orders and not portfolio.has_position:
            self.evidence.update({k: self.leader[k] for k in STRENGTH_FIELDS})
        return orders

    def entry(self, p, ma5, ma20, y5, y20):
        r = self.leader
        if r["close_t"] != p.close_t or r["signal_amount"] != p.amount:
            raise ValueError("排名输入与当日行情不符。")
        return (f"{LABEL[self.name]}。强度 {r['strength']:.4%}，全池 {r['pool_rank']}/{r['pool_size']}，"
                f"近五日上涨 {r['up5']} 日")
