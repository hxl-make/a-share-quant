"""按实际买入日对齐两组已平仓交易。未平仓、未成交和部分清仓单独标记。"""

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction


REFERENCE = "ma_anchor_break"
ZERO = Decimal("0.00")


def category(ref, cur):
    outcome = {"win": "盈", "loss": "亏", "flat": "平"}
    if ref in outcome and cur in outcome:
        return "同买均" + outcome[ref] if ref == cur else "同买" + outcome[ref] + "转" + outcome[cur]
    if ref in outcome:
        return {"absent": "仅参照", "open": "候选未平·参照", "partial": "参照多笔·"}[cur] + outcome[ref]
    return {"absent": "仅候选", "open": "参照未平·候选", "partial": "候选多笔·"}[ref] + outcome[cur]


class TradeIndex:
    def __init__(self, period):
        self.closed = defaultdict(list)
        self.filled = {}
        self.attempts = {}
        for order in period.signals:
            key = order["strategy"], order["code"]
            if order["status"] == "filled":
                self.filled[(*key, order["trade_date"], order["side"])] = order
            if order["side"] == "BUY":
                self.attempts[(*key, order["signal_date"])] = order
        for trade in period.closed:
            k = trade["strategy"], trade["code"], str(trade["entry_date"])
            if (*k, "BUY") not in self.filled:
                raise ValueError(f"{k} 没有可核对的实际买入。")
            self.closed[k].append(trade)
        for parts in self.closed.values():
            parts.sort(key=lambda t: t["exit_date"])

    def side(self, strategy, code, entry, part, signal_date):
        key = strategy, code, entry
        rows = self.closed.get(key, [])
        if part < len(rows):
            trade = rows[part]
            pnl = trade["net_pnl"]
            state = "win" if pnl > 0 else "loss" if pnl < 0 else "flat"
            day = str(trade["exit_date"])
            reason = self.filled[strategy, code, day, "SELL"]["reason"]
            return state, day, pnl, reason
        if rows:
            return "partial", "", None, "同日买入，另一侧多出分批平仓记录"
        if (*key, "BUY") in self.filled:
            return "open", "", None, "同日买入，至期末仍未平仓"
        event = self.attempts.get((strategy, code, signal_date))
        if not event:
            reason = "该策略未发买单，可能无相应信号或已有持仓"
        elif event["status"] == "rejected":
            reason = "买入拒单 · " + event["reject_detail"]
        else:
            reason = event["reason"]
        return "absent", "", None, reason

    def matched(self, year, strategy):
        keys = sorted({(code, day) for name, code, day in self.closed if name in (REFERENCE, strategy)})
        for code, day in keys:
            order = (self.filled.get((REFERENCE, code, day, "BUY"))
                     or self.filled[strategy, code, day, "BUY"])
            parts = max(len(self.closed.get((s, code, day), [])) for s in (REFERENCE, strategy))
            for i in range(parts):
                row = dict(year=year, strategy=strategy, code=code, name=order["name"], entry_date=day, part=i + 1)
                for prefix, key in (("ref", REFERENCE), ("cur", strategy)):
                    values = self.side(key, code, day, i, order["signal_date"])
                    for field, value in zip(("state", "exit", "pnl", "reason"), values, strict=True):
                        row[f"{prefix}_{field}"] = value
                row["category"] = category(row["ref_state"], row["cur_state"])
                row["delta_pnl"] = (row["cur_pnl"] or ZERO) - (row["ref_pnl"] or ZERO)
                yield row


def attribute(pairs, ref, cur):
    """分子和分母同时变化时按分类拆分，精确到有理数后才把贡献换为显示值。"""
    groups = {}
    for pair in pairs:
        key = pair["category"]
        group = groups.setdefault(key, dict(
            year=pair["year"], strategy=pair["strategy"], category=key, pairs=0, ref_closed=0,
            cur_closed=0, ref_wins=0, cur_wins=0, delta_pnl=ZERO,
        ))
        group["pairs"] += 1
        for prefix in ("ref", "cur"):
            group[prefix + "_closed"] += pair[prefix + "_pnl"] is not None
            group[prefix + "_wins"] += pair[prefix + "_state"] == "win"
        group["delta_pnl"] += pair["delta_pnl"]

    for prefix, summary in (("ref", ref), ("cur", cur)):
        for label, column in (("closed", "closed_trade_count"), ("wins", "closed_trade_wins")):
            if sum(r[prefix + "_" + label] for r in groups.values()) != summary[column]:
                raise ValueError("配对平仓笔数或盈利笔数不平。")
    if sum((r["delta_pnl"] for r in groups.values()), ZERO) != cur["delta_closed_pnl"]:
        raise ValueError("已平仓损益差额不平。")

    n, m = ref["closed_trade_count"], cur["closed_trade_count"]
    wins = ref["closed_trade_wins"]
    total = Fraction()
    for group in groups.values():
        if not n or not m:
            group["contribution"] = None
            continue
        change = group["cur_wins"] - group["ref_wins"]
        count = group["cur_closed"] - group["ref_closed"]
        share = Fraction(change * n - wins * count, n * m)
        total += share
        group["contribution"] = Decimal(share.numerator) / share.denominator
    if n and m and total != Fraction(cur["closed_trade_wins"], m) - Fraction(wins, n):
        raise ValueError("分类贡献和胜率差不平。")
    return list(groups.values())


def decompose(period, candidates):
    index = TradeIndex(period)
    summaries = {r["strategy"]: r for r in period.summary}
    ref = summaries[REFERENCE]
    realized = defaultdict(lambda: ZERO)
    for trade in period.closed:
        realized[trade["strategy"]] += trade["net_pnl"]
    for key, row in summaries.items():
        row["closed_pnl"] = realized[key]
        row["delta_closed_pnl"] = realized[key] - realized[REFERENCE]
        row["delta_open_pnl"] = row["end_equity"] - ref["end_equity"] - row["delta_closed_pnl"]
    for key in candidates:
        pairs = list(index.matched(period.year, key))
        period.pairs.extend(pairs)
        period.attribution.extend(attribute(pairs, ref, summaries[key]))
