"""#39 仅在冻结的 2024 时点样本上比较 #21、C 和 E。"""

import argparse
import csv
import hashlib
import shutil
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant.engine.portfolio import run_portfolio
from aquant.oos_data import DATA, FIRST, ROOT, as_csv, calendar, file_digest, inventory
from aquant.payoff_study import EXPORT as PRIOR, compare, distribution, open_positions, payoff_metrics
from aquant.strength import build_panel
from aquant.strength_study import CASH, ZERO, add_result, allocation, rank_evidence

RANKED = ("pay_floor", "c_weight")
NAMES = ("ma_anchor_break", *RANKED)
INVENTORY_SHA = "dff7e342121be378cd273c3bb3efd9177025cec04277ef64013754640484451f"
EXPORT = {
    **PRIOR,
    **{k: PRIOR[k] + ["target_weight"] for k in ("orders", "trades", "squeezed")},
    "holdings": PRIOR["holdings"] + ["is_st"],
    "summary": PRIOR["summary"] + "beats_c initial_buys add_signals add_fills add_rejected add_end".split(),
    "closed": PRIOR["closed"] + ["add_date", "add_price", "add_quantity"],
}


def verdict(rows):
    """以分比较。任一对照持平也不通过，要求每个账户只出现一次。"""
    if Counter(r["strategy"] for r in rows) != Counter(NAMES) or any(r["year"] != 2024 for r in rows):
        raise ValueError("须有且仅有三组 2024 账户。")
    end = {r["strategy"]: r["end_equity"] for r in rows}
    return end["c_weight"] > max(end["ma_anchor_break"], end["pay_floor"])


def without_warmup(result, days):
    """只剔除预热日账户快照。2023 年有任何资金变动或意图，立即报错。"""
    if tuple(r["date"] for r in result.daily) != tuple(days) or len(days) != 262 or days[20] != FIRST:
        raise ValueError("账户交易日历有误。")
    if (any(r["cash"] != CASH or r["equity"] != CASH or r["positions"] or r["receivable"]
            or r["buys"] or r["sells"] or r["paid"] or r["entitled"] for r in result.daily[:20])
            or any(r["signal_date"] < FIRST for r in result.orders)
            or any(r["date"] < FIRST for r in result.holdings)
            or any(r["ex_date"] < FIRST for r in result.dividends)):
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


def build_tables(pool, days):
    ranks, leaders = build_panel(pool)
    if any(r["date"] < FIRST for r in ranks):
        raise ValueError("预热期间已经产生榜单。")
    names = {s: x.security_info.name for s, x in pool.items()}
    results = {}
    for name in NAMES:
        result = run_portfolio(pool, name, CASH, *allocation(name), leaders=leaders)
        results[name] = without_warmup(result, days)
    tables = {k: [] for k in EXPORT}
    sizes = Counter(r["date"] for r in ranks)
    tables["ranks"].extend({k: r[k] for k in ("year", *EXPORT["ranks"])} for r in rank_evidence(2024, ranks))
    tables["leaders"].extend(trace_leaders(2024, leaders, results, names))
    rows = {}
    for name, result in results.items():
        for day in result.daily:
            day["pool_size"] = sizes[day["date"]]
        rows[name] = account(tables, 2024, name, result, names)
    for name, row in rows.items():
        reference = compare(rows["pay_floor"], row)
        row.update(beats_c=reference.pop("beats_return"), **reference)
        row["beats_return"] = int(row["end_equity"] > rows["ma_anchor_break"]["end_equity"])
        print(name, row["end_equity"], f"{row['wins']}/{row['closed']}", flush=True)
    print("E 的 2024 样本外检验", "通过" if verdict(tables["summary"]) else "未通过")
    return tables


def publish(output, tables):
    from aquant.report.oos_html import write_html

    output.mkdir(parents=True, exist_ok=True)
    inputs = ROOT / "inputs"
    with TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        (stage / "inputs").mkdir()
        for name in ("hs300.csv", "2024.csv"):
            shutil.copyfile(inputs / name, stage / "inputs" / name)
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
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue39"))
    parser.add_argument("--inventory-only", action="store_true", help="仅生成样本审计表，不运行任何交易策略")
    args = parser.parse_args()
    rows, pool = inventory(args.data)
    content = as_csv(rows)
    digest = hashlib.sha256(content.encode()).hexdigest()
    print(Counter(r["status"] for r in rows), digest, flush=True)
    if args.inventory_only:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        path = args.output_dir / "2024.csv"
        with path.open("x", encoding="utf-8-sig", newline="") as stream:
            stream.write(content)
        return
    inputs = ROOT / "inputs"
    if (digest != INVENTORY_SHA or file_digest(inputs / "2024.csv") != INVENTORY_SHA
            or file_digest(inputs / "hs300.csv") != file_digest(args.data / "hs300.csv")):
        raise ValueError("原始成分、清单或行情摘要与已冻结样本不符，停止回测。")
    publish(args.output_dir, build_tables(pool, calendar(args.data)))


if __name__ == "__main__":
    main()
