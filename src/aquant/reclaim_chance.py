"""#33 固定已成交路径的收益归因与抽样不确定性。所有分析均在交易结束后进行。"""

from collections import defaultdict
from decimal import Decimal as D

import numpy as np

CASH = D("1000000.00")
WARMUP = 20
DRAWS = 20_000
BLOCKS = (5, 10, 20)
# 对数净值保留 15 位小数，以整数求差、累加，避免空仓及首尾相抵的路径被微差判亏。
SCALE = 10**15


def _block_sums(increments, block, draws, seed):
    """均匀有放回抽循环块。末块仅取剩下所需天数，不足整块时不补齐。"""
    n = len(increments)
    if not 1 <= block <= n or draws <= 0:
        raise ValueError("区块长度或抽样次数无效。")
    rng = np.random.Generator(np.random.PCG64(seed))
    starts = rng.integers(n, size=(draws, (n + block - 1) // block), dtype=np.int64)
    lengths = np.full(starts.shape[1], block)
    lengths[-1] = n - block * (starts.shape[1] - 1)
    prefix = np.cumsum(np.r_[0, increments, increments[:block - 1]], dtype=np.int64)
    return (prefix[starts + lengths] - prefix[starts]).sum(axis=1)


def _bootstrap(year, days):
    """保留同日多票的联动与空仓日。给出原分布分位数及零日均对数增长的单侧尾频率。"""
    equity = [D(r["equity"]) for r in days]
    if any(x <= 0 for x in equity) or any(x != CASH for x in equity[:WARMUP]):
        raise ValueError("预热期间有损益或日权益非正。")
    nav = [CASH, *equity[WARMUP:]]
    logs = [int(((x / CASH).ln() * SCALE).to_integral_value()) for x in nav]
    increments = np.diff(logs)
    observed = logs[-1]
    for block in BLOCKS:
        seed = 33_000_000 + 100 * int(year) + block
        simulated = _block_sums(increments, block, DRAWS, seed)
        q = np.quantile(np.expm1(simulated / SCALE), [.025, .5, .975], method="linear")
        losses = int((simulated < 0).sum())
        # 每条路径均为 n 日，故逐日减去观察均值等价于累计对数收益减去原累计值。
        hits = int((simulated - observed >= observed).sum())
        yield dict(year=year, days=len(increments), block=block, draws=DRAWS, seed=seed,
                   net_return=equity[-1] / CASH - 1, q025=f"{q[0]:.12f}", q50=f"{q[1]:.12f}",
                   q975=f"{q[2]:.12f}", loss_count=losses, loss_rate=D(losses) / DRAWS,
                   null_hits=hits, null_p=D(hits + 1) / (DRAWS + 1))


def _total(rows, field):
    return sum((D(r[field]) for r in rows), D("0.00"))


def _periods(year, daily, monthly, closed):
    """权益在月末和季末盯市。平仓及前四贡献按实际卖出日另列，跨期时两者会不同。"""
    dates = [r["date"] for r in daily]
    months = [r["month"] for r in monthly]
    if dates != sorted(set(dates)) or months != sorted({d[:7] for d in dates}):
        raise ValueError("每日权益有重复，或月份不连续匹配。")
    final = D(daily[-1]["equity"])
    for frequency in ("month", "quarter"):
        periods = defaultdict(list)
        for m in monthly:
            period = m["month"] if frequency == "month" else f"{year}Q{(int(m['month'][5:]) + 2) // 3}"
            periods[period].append(m)
        previous = CASH
        for period, grouped in periods.items():
            keys = {m["month"] for m in grouped}
            days = [r for r in daily if r["date"][:7] in keys]
            sales = [r for r in closed if r["exit_date"][:7] in keys]
            best = [r for r in closed[:4] if r["exit_date"][:7] in keys]
            equity = D(days[-1]["equity"])
            buys = sum(int(r["buys"]) for r in days)
            if (equity != D(grouped[-1]["end_equity"]) or equity - previous != _total(grouped, "net_pnl")
                    or buys != _total(grouped, "buys") or len(sales) != _total(grouped, "sells")
                    or len(sales) != _total(days, "sells")):
                raise ValueError(f"{period} 月表与逐日权益或成交不一致。")
            yield dict(year=year, frequency=frequency, period=period, start_date=days[0]["date"],
                       end_date=days[-1]["date"], days=len(days), start_equity=previous, end_equity=equity,
                       net_pnl=equity - previous, net_return=equity / previous - 1,
                       fees=_total(grouped, "fees"), slippage=_total(grouped, "slippage"),
                       buys=buys, sells=len(sales), wins=sum(D(r["net_pnl"]) > 0 for r in sales),
                       closed_net_pnl=_total(sales, "net_pnl"), top4_exits=len(best),
                       top4_exit_pnl=_total(best, "net_pnl"), without_return=final * previous / (CASH * equity) - 1)
            previous = equity


def _concentration(year, monthly, closed):
    """净利润与全部盈利之和分母不同。前四仅在原账本扣去，不回填资金或改变后续订单。"""
    gains = [D(r["net_pnl"]) for r in closed if D(r["net_pnl"]) > 0]
    losses = [D(r["net_pnl"]) for r in closed if D(r["net_pnl"]) < 0]
    n = len(closed)
    pos, neg = sum(gains, D("0.00")), sum(losses, D("0.00"))
    win = pos / len(gains) if gains else None
    loss = neg / len(losses) if losses else None
    top = _total(closed[:4], "net_pnl")
    other = closed[4:]
    fees, slip = _total(closed, "fees"), _total(closed, "slippage")
    net = D(monthly[-1]["end_equity"]) - CASH
    ordered = sorted(monthly, key=lambda r: -D(r["net_pnl"]))
    two = _total(ordered[:2], "net_pnl")
    return dict(
        year=year, closed=n, wins=len(gains), losses=len(losses), flat=n - len(gains) - len(losses),
        win_rate=D(len(gains)) / n if n else None, positive_pnl=pos, negative_pnl=neg, avg_win=win, avg_loss=loss,
        payoff_ratio=win / -loss if gains and losses else None, profit_factor=pos / -neg if losses else None,
        breakeven_win_rate=-loss / (win - loss) if gains and losses else None,
        expect_pnl=(pos + neg) / n if n else None, expect_return=_total(closed, "net_return") / n if n else None,
        closed_fees=fees, closed_slippage=slip, closed_gross_pnl=pos + neg + fees + slip,
        closed_net_pnl=pos + neg, open_net_pnl=net - (pos + neg), net_pnl=net, net_return=net / CASH,
        top4_pnl=top, top4_positive_share=top / pos if pos and len(gains) >= 4 else None,
        top4_net_share=top / net if net > 0 else None, other_closed=len(other),
        other_closed_pnl=pos + neg - top, other_account_pnl=net - top,
        other_expect_pnl=(pos + neg - top) / len(other) if other else None,
        positive_months=sum(D(m["net_pnl"]) > 0 for m in monthly),
        negative_months=sum(D(m["net_pnl"]) < 0 for m in monthly),
        flat_months=sum(D(m["net_pnl"]) == 0 for m in monthly),
        best_month=ordered[0]["month"], best_two_pnl=two, best_two_net_share=two / net if net > 0 else None,
    )


def build_chance(daily, monthly, closed):
    """传入反攻领先原始账户的三张表。按年份独立处理，不跨年接续。"""
    result = dict(concentration=[], periods=[], bootstrap=[], winners=[])
    years = sorted({r["year"] for r in daily})
    if not years or any(r["year"] not in years or r["strategy"] != "strong_reclaim"
                        or r.get("scenario", "r5_d3_l3_p5") != "r5_d3_l3_p5"
                        for table in (daily, monthly, closed) for r in table):
        raise ValueError("只接受反攻领先原始账户，且须有对应年度日账。")
    for year in years:
        days = [r for r in daily if r["year"] == year]
        months = [r for r in monthly if r["year"] == year]
        trades = sorted((r for r in closed if r["year"] == year),
                        key=lambda r: (-D(r["net_pnl"]), r["symbol"], r["entry_date"], r["exit_date"]))
        result["periods"].extend(_periods(year, days, months, trades))
        result["concentration"].append(_concentration(year, months, trades))
        result["bootstrap"].extend(_bootstrap(year, days))
        for rank, trade in enumerate(trades[:4], 1):
            winner = dict(profit_rank=rank, **trade)
            winner.pop("scenario", None)
            result["winners"].append(winner)
    return result
