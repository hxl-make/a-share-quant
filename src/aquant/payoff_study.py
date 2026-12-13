"""#35 的预登记口径。保留原表头，供 #37 在新增列前逐表重验两个对照。"""

from collections import defaultdict
from decimal import Decimal

from aquant.payoff import PAYOFF
from aquant.strength_study import END, EXPORT as PRIOR, ZERO

EXPORT = {
    **PRIOR,
    **{k: PRIOR[k] + ["peak_close", "low5"] for k in ("orders", "trades", "squeezed")},
    "holdings": PRIOR["holdings"] + "entry_aligned peak_close low5 prior1 prior2 prior3 prior4 prior5".split(),
    "summary": PRIOR["summary"] + (
        "losses flat avg_win avg_loss payoff avg_win_days avg_loss_days positive_pnl negative_pnl "
        "closed_pnl open_pnl top5_pnl top5_positive_share top5_closed_share top5_net_share "
        "beats_return dd_multiple dd_warning").split(),
    "closed": PRIOR["closed"] + "peak_close low5 entry_aligned exit_close top5_rank band".split(),
    "open": "symbol name entry_date hold_days shares entry_cost_total dividend_income market_value net_pnl".split(),
    "ranks": "date symbol score_reclaim amount_rank rank_reclaim".split(),
    "distribution": "band count net_pnl avg_days share".split(),
}
BANDS = "lt_m10 m10_m5 m5_m3 m3_zero flat zero_3 p3_5 p5_10 ge10".split()


def return_band(rate):
    if rate == 0:
        return "flat"
    for upper, key in zip((-10, -5, -3, 0, 3, 5, 10), BANDS[:4] + BANDS[5:8], strict=True):
        if rate < Decimal(upper) / 100:
            return key
    return "ge10"


def mean(records, key):
    return sum((r[key] for r in records), ZERO) / len(records) if records else None


def distribution(closed):
    for band in BANDS:
        group = [r for r in closed if r["band"] == band]
        yield dict(band=band, count=len(group), net_pnl=sum((r["net_pnl"] for r in group), ZERO),
                   avg_days=mean(group, "hold_days"), share=Decimal(len(group)) / len(closed) if closed else None)


def payoff_metrics(closed, net_pnl):
    """按交易排前五，重复代码不合并。负分母、零分母和无定义的均值留空。"""
    wins = sorted((r for r in closed if r["net_pnl"] > 0),
                  key=lambda r: (-r["net_pnl"], r["symbol"], r["entry_date"], r["exit_date"]))
    losses = [r for r in closed if r["net_pnl"] < 0]
    for r in closed:
        r.update(band=return_band(r["net_return"]), top5_rank=None)
    for i, r in enumerate(wins[:5], 1):
        r["top5_rank"] = i
    win, loss = mean(wins, "net_pnl"), mean(losses, "net_pnl")
    pos = sum((r["net_pnl"] for r in wins), ZERO)
    neg = sum((r["net_pnl"] for r in losses), ZERO)
    top = sum((r["net_pnl"] for r in wins[:5]), ZERO)
    return dict(
        losses=len(losses), flat=len(closed) - len(wins) - len(losses), avg_win=win, avg_loss=loss,
        payoff=win / -loss if wins and losses else None, avg_win_days=mean(wins, "hold_days"),
        avg_loss_days=mean(losses, "hold_days"), positive_pnl=pos, negative_pnl=neg, closed_pnl=pos + neg,
        open_pnl=net_pnl - pos - neg, top5_pnl=top, top5_positive_share=top / pos if pos > 0 else None,
        top5_closed_share=top / (pos + neg) if pos + neg > 0 else None,
        top5_net_share=top / net_pnl if net_pnl > 0 else None,
    )


def open_positions(daily, holdings, trades, dividends):
    """按代码扣除已归属平仓的成本与股息，包括跨年仍未到账的应收款。"""
    cost, income = defaultdict(Decimal), defaultdict(Decimal)
    for t in trades:
        s = t["symbol"]
        if t["side"] == "BUY":
            cost[s] += t["amount"] + t["total_fee"]
        else:
            cost[s] -= t["entry_cost_total"]
            income[s] -= t["dividend_income"]
    for event in dividends:
        income[event["symbol"]] += event["gross_cash_amount"]
    for h in holdings:
        if h["date"] != daily[-1]["date"]:
            continue
        s = h["symbol"]
        basis, div = cost.pop(s), income.pop(s, ZERO)
        if basis <= 0 or div < 0:
            raise ValueError(f"{s} 未平仓成本或股息异常。")
        yield dict(symbol=s, name=h["name"], entry_date=h["entry_date"], hold_days=h["hold_days"],
                   shares=h["shares"], entry_cost_total=basis, dividend_income=div,
                   market_value=h["market_value"], net_pnl=h["market_value"] + div - basis)
    if any(cost.values()) or any(income.values()):
        raise ValueError("已清仓代码仍有未归属的成本或股息。")


def compare(reference, result):
    base = abs(reference["max_drawdown"])
    draw = abs(result["max_drawdown"])
    return dict(beats_return=int(result["end_equity"] > reference["end_equity"]),
                dd_multiple=draw / base if base else None, dd_warning=int(draw > Decimal("1.5") * base))


def verdict(rows, candidate):
    if candidate not in PAYOFF:
        return False
    found = [r for r in rows if r["strategy"] == candidate]
    return (len(found) == len(END) and {r["year"] for r in found} == set(END)
            and all(r["beats_return"] for r in found))
