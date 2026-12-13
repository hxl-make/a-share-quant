"""#41 统一时点、预热与账本，逐期独立回测 #21 两种组合和 #37 E。"""

import argparse
import csv
import hashlib
import shutil
from collections import Counter
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant.engine.portfolio import run_portfolio
from aquant.years_data import DATA, PERIODS, ROOT, as_csv, calendar, file_digest, inventory
from aquant.payoff_study import EXPORT as PRIOR, distribution, open_positions, payoff_metrics
from aquant.strength import build_panel
from aquant.strength_study import CASH, ZERO, add_result, allocation, rank_evidence

RANKED = ("c_weight",)
NAMES = ("ma_cross", "ma_anchor_break", *RANKED)
INVENTORY_SHA = {
    2023: "e93e79166e3d96e562e6f4404b08b13579051c70f5eb58eac3fe60baa1f7c5f4",
    2024: "0d639b86489dce3a3dc1a1e81998409a6335fa2c38eefe89851c9b01d07698b0",
    2025: "96dac5330b862c844a2bed61e70faf41e1a29e47d2606d996eb0b3a4f13df4c7",
    2026: "648b3ffb8bb87eb6d913bcb95a29f3a7b382a4f69e827d07714bcc300c886b2e",
}
LEGACY = Path("docs/issue41_sources/legacy.csv")
LEGACY_SHA = "189f3242fea8cd48449ae6b4b9a4b5ce2dd47df5a083f3d64323c7f28a4d18cc"
EXPORT = {
    **PRIOR,
    **{k: PRIOR[k] + ["target_weight"] for k in ("orders", "trades", "squeezed")},
    "holdings": PRIOR["holdings"] + ["is_st"],
    "summary": [k for k in PRIOR["summary"] if k not in ("beats_return", "dd_multiple", "dd_warning")]
               + "initial_buys add_signals add_fills add_rejected add_end".split(),
    "closed": PRIOR["closed"] + ["add_date", "add_price", "add_quantity"],
}


def aggregate(rows):
    """总收益额按四笔独立本金相加。分母为一笔本金及四笔本金的收益率分别披露。"""
    if Counter((int(r["year"]), r["strategy"]) for r in rows) != Counter(
            (year, name) for year in PERIODS for name in NAMES):
        raise ValueError("每个年度必须各有三个不同的策略账户。")
    results = []
    for name in NAMES:
        accounts = [r for r in rows if r["strategy"] == name]
        rates = [Decimal(r["net_return"]) for r in accounts]
        if any(Decimal(r["initial_cash"]) != CASH or Decimal(r["end_equity"]) != CASH * (1 + rate)
               for r, rate in zip(accounts, rates)):
            raise ValueError("本金、期末权益和收益率不匹配。")
        n = len(accounts)
        end = sum(Decimal(r["end_equity"]) for r in accounts)
        mean = sum(rates) / n
        results.append(dict(
            strategy=name, periods=n, positive_periods=sum(r > 0 for r in rates),
            total_capital=CASH * n, total_end_equity=end, total_pnl=end - CASH * n,
            sum_return=sum(rates), mean_return=mean, worst_return=min(rates),
            worst_drawdown=min(Decimal(r["max_drawdown"]) for r in accounts),
            best_return=max(rates), stdev_return=(sum((r - mean) ** 2 for r in rates) / n).sqrt(),
        ))
    return results


def without_warmup(result, days, year):
    """仅剔除预热日账户快照。预热期间有任何资金变动或意图，立即报错。"""
    if len(days) != PERIODS[year][4] + 20 or str(days[20]) != PERIODS[year][2]:
        raise ValueError("预热区间或起点有误。")
    first = days[20]
    if tuple(r["date"] for r in result.daily) != tuple(days):
        raise ValueError("账户交易日历有误。")
    if (any(r["cash"] != CASH or r["equity"] != CASH or r["positions"] or r["receivable"]
            or r["buys"] or r["sells"] or r["paid"] or r["entitled"] for r in result.daily[:20])
            or any(r["signal_date"] < first for r in result.orders)
            or any(r["date"] < first for r in result.holdings)
            or any(r["ex_date"] < first for r in result.dividends)):
        raise ValueError("预热时发生了交易、意图、持仓或资金变动。")
    result.daily = result.daily[20:]
    return result


def account(tables, year, name, result, names):
    start = {k: len(tables[k]) for k in ("closed", "trades")}
    add_result(tables, year, name, result, names)
    row = tables["summary"][-1]
    trades = tables["trades"][start["trades"]:]
    closed = tables["closed"][start["closed"]:]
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
    return row


def trace_leaders(year, leaders, results, names):
    for name in RANKED:
        held = {(h["date"], h["symbol"]) for h in results[name].holdings}
        queued = Counter((o["signal_date"], o["symbol"]) for o in results[name].orders
                         if o["side"] == "BUY" and o["trigger"] != "add")
        for r in leaders:
            if r["strategy"] != "strong_reclaim":
                continue
            key = r["date"], r["symbol"]
            expected = int(r["qualified"] and key not in held)
            if queued.pop(key, 0) != expected:
                raise ValueError(f"{name} {key} 前五名与实际排队不符。")
            yield {**r, "year": year, "strategy": name, "name": names[r["symbol"]],
                   "held": int(key in held), "queued": expected}
        if queued:
            raise ValueError("存在榜外买单。")


def build_year(pool, days, year):
    first = days[20]
    ranks, leaders = build_panel(pool)
    if any(r["date"] < first for r in ranks):
        raise ValueError("预热期间已经产生榜单。")
    names = {s: x.security_info.name for s, x in pool.items()}
    results = {}
    for name in NAMES:
        result = run_portfolio(pool, name, CASH, *allocation(name), leaders=leaders)
        results[name] = without_warmup(result, days, year)
    tables = {k: [] for k in EXPORT}
    sizes = Counter(r["date"] for r in ranks)
    tables["ranks"].extend({k: r[k] for k in ("year", *EXPORT["ranks"])} for r in rank_evidence(year, ranks))
    tables["leaders"].extend(trace_leaders(year, leaders, results, names))
    for name, result in results.items():
        for day in result.daily:
            day["pool_size"] = sizes[day["date"]]
        row = account(tables, year, name, result, names)
        print(year, name, row["end_equity"], f"{row['wins']}/{row['closed']}", flush=True)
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
        totals = aggregate(tables["summary"])
        with (stage / "aggregate.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, list(totals[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(totals)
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
    parser.add_argument("--inventory-only", action="store_true", help="仅生成样本审计表，不运行任何交易策略")
    args = parser.parse_args()
    if file_digest(LEGACY) != LEGACY_SHA:
        raise ValueError("历史对照表已变化。")
    tables = {k: [] for k in EXPORT}
    for year in PERIODS:
        rows, pool = inventory(args.data, year)
        content = as_csv(rows)
        digest = hashlib.sha256(content.encode()).hexdigest()
        print(year, Counter(r["status"] for r in rows), digest, flush=True)
        if args.inventory_only:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            with (args.output_dir / f"{year}.csv").open("x", encoding="utf-8-sig", newline="") as stream:
                stream.write(content)
            continue
        if digest != INVENTORY_SHA[year] or file_digest(ROOT / "inputs" / f"{year}.csv") != digest:
            raise ValueError(f"{year} 清单或行情摘要与已冻结样本不符，停止回测。")
        for name, records in build_year(pool, calendar(args.data, year), year).items():
            tables[name].extend(records)
    if not args.inventory_only:
        publish(args.output_dir, tables)


if __name__ == "__main__":
    main()
