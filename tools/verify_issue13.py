"""离线核对 Issue #13 的八份 CSV。只用 Python 标准库，不加载数据库或项目代码。"""
import csv
import hashlib
import statistics as st
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D
from pathlib import Path

KEYS = ("ma_cross", "first_limit_follow", "n_limit_reseal", "broken_limit_rebound")
# 逐年固定股票池（代码、状态、原因码）和独立重放的日账本（ISO 日期、四策略总权益分值）。
# 两种摘要均以逗号分隔，每行包括末行使用 LF。池按代码升序，净值按交易日和 KEYS 顺序。
CHECKS = {
    "2025": (351, "be128e0fb14d9724df551eadf88eb687cba11d89938d409f61cdd0cbea498057",
             "e69117a061acdc0fbb3ba597fc537d800ef799907f047a6c367c57e6e48cb433"),
    "2026": (242, "8cbd5ad234ae2a40ddd1d6e4035cf47f9954c24cea34fe52eadabf7bd2b1f6c9",
             "d3ec7e050d5b84c0d3ab5172681f972cf6ac1b7492c51893eaee29547e05101a"),
}


def grouped(folder, name, *fields):
    groups = defaultdict(list)
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f, strict=True):
            assert None not in row and None not in row.values(), (name, "列数错误")
            groups[tuple(row[k] for k in fields)].append(row)
    return groups


def check(row, **expected):
    for key, ref in expected.items():
        value = D(row[key]) if isinstance(ref, (int, D)) else row[key]
        valid = abs(float(value) - ref) < 1e-12 if isinstance(ref, float) else value == ("" if ref is None else ref)
        assert valid, (row.get("year"), row.get("strategy"), row.get("code"), key, value, ref)


def account(row, events, trades, days):
    if row["status"] != "success":
        assert row["reason_detail"] and not events and not trades
        assert not any(v for k, v in row.items() if k not in
                       ("year", "strategy", "name", "code", "status", "reason_code", "reason_detail"))
        return
    signals, filled, rejected, sells = Counter(), Counter(), Counter(), []
    attempts, fees = defaultdict(list), D(0)
    for e in events:
        side, day, status = e["side"], e["signal_date"], e["status"]
        assert side in ("BUY", "SELL") and e["reason"] and e["name"] == row["name"]
        prev = attempts[day, side]
        if prev:
            assert side == "SELL" and prev[-1]["status"] == "rejected" and prev[-1]["reason"] == e["reason"]
        else:
            signals[side] += 1
            if side == "BUY" and signals[side] == 1:
                check(row, first_signal=day, first_reason=e["reason"])
        prev.append(e)
        pos = days.index(day) + len(prev)
        check(e, attempt=len(prev), trade_date=days[pos] if pos < len(days) else "")
        assert (status == "end") == (pos == len(days))
        assert bool(e["reject_code"]) == bool(e["reject_detail"]) == (status == "rejected")
        if status == "filled":
            assert int(e["quantity"]) > 0 and D(e["price"]) > 0 and D(e["fee"]) >= 0
            filled[side] += 1
            fees += D(e["fee"])
            if side == "SELL":
                sells.append(e)
        else:
            assert status in ("rejected", "end") and not any(e[k] for k in ("price", "fee", "quantity"))
            rejected[e["reject_code"]] += int(status == "rejected")
    wins = 0
    for t, sale in zip(trades, sells, strict=True):
        check(t, symbol=row["code"], exit_date=sale["trade_date"], quantity=sale["quantity"])
        proceeds = D(sale["quantity"]) * D(sale["price"]) - D(sale["fee"])
        cost = D(t["entry_cost_total"])
        pnl = proceeds + D(t["dividend_income"]) - cost
        assert t["entry_date"] < t["exit_date"] and cost > 0
        check(t, exit_proceeds_net=proceeds, net_pnl=pnl, net_return=float(pnl / cost))
        wins += pnl > 0
    check(row, buy_signals=signals["BUY"], sell_signals=signals["SELL"], trade_count=filled.total(),
          buy_count=filled["BUY"], sell_count=filled["SELL"], total_fees=fees, rejection_count=rejected.total(),
          limit_up_rejects=rejected["LIMIT_UP_OPEN"], limit_down_rejects=rejected["LIMIT_DOWN_OPEN"],
          closed_trade_count=len(trades), closed_trade_wins=wins, win_rate=wins / len(trades) if trades else None,
          net_return=float(D(row["final_equity"]) / 100000 - 1))
    if not signals["BUY"]:
        check(row, first_signal="", buy_count=0)
    if not filled:
        check(row, final_equity=D(100000), max_drawdown=0.0, final_shares=0)


def verify(folder):
    if not __debug__:
        raise RuntimeError("请移除 Python 的 -O 参数后核验。")
    pair = ("year", "strategy")
    summary, accounts = (grouped(folder, f, *pair) for f in ("summary", "accounts"))
    signals, closed = (grouped(folder, f, *pair, "code") for f in ("signals", "closed_trades"))
    for year, (n, pool_hash, nav_hash) in CHECKS.items():
        nav = grouped(folder, year + "_nav")[()]
        days, dist = [r["trade_date"] for r in nav], grouped(folder, year + "_distribution", "strategy")
        digest = hashlib.sha256()
        for day in nav:
            cents = [D(day[k]) * n * 10000000 for k in KEYS]
            assert all(abs(v - round(v)) < D(".001") for v in cents)
            digest.update((day["trade_date"] + "," + ",".join(str(round(v)) for v in cents) + "\n").encode())
        assert digest.hexdigest() == nav_hash, (year, "逐日总权益与独立重放不符")
        for key in KEYS:
            s, = summary.pop((year, key))
            rows = sorted(accounts.pop((year, key)), key=lambda r: r["code"])
            pool = "".join(f"{r['code']},{r['status']},{r['reason_code']}\n" for r in rows)
            assert hashlib.sha256(pool.encode()).hexdigest() == pool_hash, (year, key, "股票池不符")
            for r in rows:
                identity = (year, key, r["code"])
                account(r, signals.pop(identity, []), closed.pop(identity, []), days)
            ok = [r for r in rows if r["status"] == "success"]
            rets = [float(r["net_return"]) for r in ok]
            dd = [float(r["max_drawdown"]) for r in ok]
            order = sorted(zip(rets, (r["code"] for r in ok)))
            for i, (p, (value, code)) in enumerate(zip(dist.pop((key,)), order, strict=True)):
                check(p, code=code, percentile=i/(n-1), net_return=value)
            fields = ("trade_count buy_count sell_count closed_trade_count closed_trade_wins buy_signals "
                      "sell_signals rejection_count limit_up_rejects limit_down_rejects").split()
            sums = {k: sum(int(r[k]) for r in ok) for k in fields}
            count, profit = sums["closed_trade_count"], sum(v > 0 for v in rets)
            states = Counter(r["status"] for r in rows)
            check(s, **sums, pool_total=len(rows), success=n, skipped=states["skipped"], failed=states["failed"],
                  pending=0, running=0, profitable_count=profit, profitable_ratio=profit/n,
                  win_rate=sums["closed_trade_wins"]/count if count else None, mean_net_return=st.mean(rets),
                  median_net_return=st.median(rets), median_max_drawdown=st.median(dd),
                  p90_max_drawdown=st.quantiles(dd, n=10, method="inclusive")[-1],
                  triggered_accounts=sum(int(r["buy_signals"]) > 0 for r in ok),
                  zero_trades=sum(r["trade_count"] == "0" for r in ok),
                  final_positions=sum(int(r["final_shares"]) > 0 for r in ok),
                  total_fees=sum(D(r["total_fees"]) for r in ok))
            assert abs(float(nav[-1][key]) - 1 - st.mean(rets)) < 1e-12
        assert not dist
        print(year, len(days), "个交易日，四套策略均核对通过")
    assert not (summary or accounts or signals or closed), "发现未知分组或孤立交易"
    print("PASS")


if __name__ == "__main__":
    verify(Path(sys.argv[1] if len(sys.argv) > 1 else "docs/reports/issue13_daily_patterns"))
