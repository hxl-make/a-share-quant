"""#41 以三个 10 万元账户在年度时点池上连续运行。"""

import argparse
import csv
import shutil
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant.config import round_money
from aquant.payoff_study import EXPORT as PRIOR, distribution, open_positions, payoff_metrics
from aquant.rolling import CAPITAL, NAMES, rolling_portfolio
from aquant.rolling_inputs import LEGACY, panel, prepare
from aquant.strength_study import ZERO, add_result, turnover
from aquant.years_data import DATA, ROOT, PERIODS

EXTRA = "lot_rejections min_commissions min_extra forced_sells cross_year".split()
EXPORT = {
    **PRIOR,
    **{k: PRIOR[k] + ["target_weight"] for k in ("orders", "trades", "squeezed")},
    "holdings": PRIOR["holdings"] + ["is_st"],
    "summary": [k for k in PRIOR["summary"] if k not in ("beats_return", "dd_multiple", "dd_warning")]
               + "initial_buys add_signals add_fills add_rejected add_end".split() + EXTRA,
    "annual": ("symbols days initial_cash end_equity net_pnl net_return max_drawdown win_rate wins closed "
               "payoff avg_hold turnover costs empty_ratio trades").split() + EXTRA,
    "closed": PRIOR["closed"] + ["add_date", "add_price", "add_quantity"],
}


def impact(orders, closed):
    fills = [r for r in orders if r["status"] == "filled"]
    uplift = [r["commission"] - round_money(r["amount"] * Decimal("0.0003")) for r in fills]
    if any(n < 0 for n in uplift):
        raise ValueError("佣金低于比例佣金。")
    return dict(
        lot_rejections=sum(r["side"] == "BUY" and r["status"] == "rejected"
                           and r["detail"].startswith("INSUFFICIENT_CASH") for r in orders),
        min_commissions=sum(n > 0 for n in uplift), min_extra=sum(uplift, ZERO),
        forced_sells=sum(r.get("exit_type") == "rebalance" for r in fills),
        cross_year=sum(r["entry_date"].year != r["exit_date"].year for r in closed),
    )


def tag_year(key, r):
    if key in ("orders", "trades", "squeezed"):
        return (r["trade_date"] or r["signal_date"]).year
    if key == "monthly":
        return int(r["month"][:4])
    if key in ("daily", "holdings", "closed", "dividends"):
        field = {"closed": "exit_date", "dividends": "ex_date"}.get(key, "date")
        return r[field].year
    return max(PERIODS) if key == "open" else "all"


def annual(name, group, eligible):
    """按上期实际权益切分。期内最大回撤单列，全期回撤不重置。"""
    previous = CAPITAL
    for year, tickers in sorted(eligible.items()):
        days, orders, closed = ([r for r in group[k] if r["year"] == year] for k in ("daily", "orders", "closed"))
        trades = [r for r in orders if r["status"] == "filled"]
        peak, dd = previous, ZERO
        for day in days:
            peak = max(peak, day["equity"])
            dd = min(dd, day["equity"] / peak - 1)
        equity = days[-1]["equity"]
        wins = sum(r["net_pnl"] > 0 for r in closed)
        # 在副本上分组，避免覆盖全程的前五笔标记。
        detail = payoff_metrics([dict(r) for r in closed], equity - previous)
        yield dict(year=year, strategy=name, symbols=len(tickers), days=len(days),
                   initial_cash=previous, end_equity=equity, net_pnl=equity - previous,
                   net_return=equity / previous - 1, max_drawdown=dd, wins=wins, closed=len(closed),
                   win_rate=Decimal(wins) / len(closed) if closed else None, payoff=detail["payoff"],
                   avg_hold=Decimal(sum(r["hold_days"] for r in closed)) / len(closed) if closed else None,
                   turnover=turnover(trades, days), costs=sum((r["total_fee"] + r["slippage"] for r in trades), ZERO),
                   empty_ratio=Decimal(sum(not r["positions"] for r in days)) / len(days), trades=len(trades),
                   **impact(orders, closed))
        previous = equity


def account(name, result, names, eligible):
    year = "all"
    tables = {k: [] for k in EXPORT}
    add_result(tables, year, name, result, names, CAPITAL)
    row = tables["summary"][-1]
    trades = tables["trades"]
    closed = tables["closed"]
    exits = {(r["symbol"], r["trade_date"]): r for r in trades if r["side"] == "SELL"}
    for sale in closed:
        t = exits.pop((sale["symbol"], sale["exit_date"]))
        sale.update(peak_close=t.get("peak_close"), low5=t.get("low5"),
                    entry_aligned=t.get("entry_aligned"), exit_close=t.get("close_t"))
    row.update(payoff_metrics(closed, row["net_pnl"]))
    adds = Counter(o["status"] for o in result.orders if o["trigger"] == "add")
    if adds:
        raise ValueError("冻结的三组策略均禁止加仓。")
    row.update(initial_buys=row["buys"] - adds["filled"], add_signals=sum(adds.values()),
               add_fills=adds["filled"], add_rejected=adds["rejected"], add_end=adds["end"])
    opened = list(open_positions(result.daily, result.holdings, trades, result.dividends))
    if (exits or len(opened) != row["end_positions"]
            or sum((h["net_pnl"] for h in opened), ZERO) != row["open_pnl"]):
        raise ValueError(f"{year} {name} 平仓、未平仓与账户净损益不一致。")
    for k, records in (("open", opened), ("distribution", distribution(closed))):
        tables[k].extend(dict(year=year, strategy=name, **r) for r in records)
    row.update(impact(result.orders, closed))
    row["scanned"] = sum(len(eligible[r["date"].year]) for r in result.daily)
    for key, rows in tables.items():
        for item in rows:
            item["year"] = tag_year(key, item)
    tables["annual"].extend(annual(name, tables, eligible))
    if (sum(r["net_pnl"] for r in tables["annual"]) != row["net_pnl"]
            or any(sum(r[k] for r in tables["annual"]) != row[k] for k in EXTRA)):
        raise ValueError("年度损益或费用统计不等于全程。")
    return tables


def trace_leaders(leaders, result, names, days, eligible):
    held = {(h["date"], h["symbol"]) for h in result.holdings}
    queued = Counter((o["signal_date"], o["symbol"]) for o in result.orders if o["side"] == "BUY")
    switches = {d: eligible[n.year] for d, n in zip(days, days[1:]) if d.year != n.year}
    for r in leaders:
        d, s = key = r["date"], r["symbol"]
        drops = d in switches and s not in switches[d]
        expected = int(r["qualified"] and key not in held and not drops)
        if queued.pop(key, 0) != expected:
            raise ValueError(f"{key} 前五名与实际排队不符。")
        yield {**r, "year": d.year, "strategy": "c_weight", "name": names[s],
               "held": int(key in held), "queued": expected}
    if queued:
        raise ValueError("存在榜外买单。")


def combine(results, metadata):
    eligible, names, days, ranks, leaders = metadata
    sizes = Counter(r["date"] for r in ranks)
    tables = {k: [] for k in EXPORT}
    tables["ranks"] = ranks
    tables["leaders"].extend(trace_leaders(leaders, results["c_weight"], names, days, eligible))
    for name in NAMES:
        result = results[name]
        if [d["date"] for d in result.daily] != days:
            raise ValueError("组合交易日与四期日历不符。")
        for day in result.daily:
            day["pool_size"] = sizes[day["date"]]
        for key, rows in account(name, result, names, eligible).items():
            tables[key].extend(rows)
        print(name, result.daily[-1]["equity"], flush=True)
    return tables


def publish(output, tables):
    from aquant.report.years_html import write_html

    output.mkdir(parents=True, exist_ok=True)
    inputs = ROOT / "inputs"
    with TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        (stage / "inputs").mkdir()
        for year in PERIODS:
            for name in (f"hs300_{year}.csv", f"{year}.csv"):
                shutil.copyfile(inputs / name, stage / "inputs" / name)
        shutil.copyfile(LEGACY, stage / "legacy.csv")
        for name, fields in EXPORT.items():
            with (stage / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
                keys = ["year"] if name == "ranks" else ["year", "strategy"]
                writer = csv.DictWriter(f, keys + fields, lineterminator="\n")
                writer.writeheader()
                writer.writerows(tables[name])
        write_html(stage)
        if (output / "inputs").resolve() != inputs.resolve():
            (output / "inputs").mkdir(exist_ok=True)
            for path in (stage / "inputs").iterdir():
                path.replace(output / "inputs" / path.name)
        for path in stage.iterdir():
            if path.is_file():
                path.replace(output / path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue41"))
    parser.add_argument("--workers", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    spans, eligible, names, days = prepare(args.data)
    # 排名只依赖每日可见行情。两组均线不读排名，可独立并行。
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        futures = {k: workers.submit(rolling_portfolio, spans, eligible, k) for k in NAMES[:2]}
        ranks, leaders = panel(spans, eligible, days)
        futures["c_weight"] = workers.submit(rolling_portfolio, spans, eligible, "c_weight", leaders)
        results = {k: future.result() for k, future in futures.items()}
    publish(args.output_dir, combine(results, (eligible, names, days, ranks, leaders)))


if __name__ == "__main__":
    main()
