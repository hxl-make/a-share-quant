"""#37 预登记 7668911592。两期分别严格胜过 #21 和 C，回撤另按 C 警告。"""

import argparse
import csv
import hashlib
import io
import shutil
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant.engine.portfolio import run_portfolio
from aquant.payoff import REFINE
from aquant.payoff_study import EXPORT as PRIOR, compare, distribution, open_positions, payoff_metrics
from aquant.strength import build_panel
from aquant.strength_study import (
    CASH, END, ROOT, ZERO, add_result, allocation, load_instruments, load_pool, rank_evidence,
)

CONTROLS = ("ma_anchor_break", "pay_floor")
RANKED = ("pay_floor", *REFINE)
NAMES = (*CONTROLS, *REFINE)
# #35 提交 53fbe71。保留原行序与原列，唯独排除已改用 C 作分母的两个回撤比较字段。
CONTROL_SHA = {
    "closed": "8a92559a4c70a2175c803e21645cfe3527a9b4ee442c975f986082601c17163a",
    "daily": "c79ff4592f536639806da172ac0b9382f5b56aa99b677e2161aec56271ae859e",
    "dividends": "3782e695e8a16769eec056a578e3bd27731d7f84f50985a58bd741647d2b2148",
    "holdings": "9cc031ac43991ac2fbb80add6ff124a272d4b986e0b91c13bee1de4169eb6fdb",
    "monthly": "34d004a5f86600d33e2d8b28362d0676d4668defd8ebe5e8bf79b04322b0fa17",
    "orders": "d860ec997d5be203e835afb71d21cfeb0346c8afc19c81a30052ab3cc87b76bd",
    "squeezed": "a74ad0f556696ced0407fe93982b07344a03215fa765d7a8d22346f3931541ed",
    "summary": "2da74f7abc08362a0e56a8d1af1e57e382e23f8c80342ee7077a48571f91b220",
    "trades": "7c15cc1dc79af99a7e05e60b8dd831b20dd7e58cfce8387b6e3c609580247507",
    "distribution": "cd62d7267473bfdd55c047303368ce4055153b1a193eed90e1ac9485b5cb0c7b",
    "open": "76be1c7c5d42da48ea963dc3a9dfcf6759fdbb9c6e633d2da546b16ffeb52cd6",
    "leaders": "d180dc35b550d2a7a145e02027c3d4205d612e2c22fbfc29fa7b80227a724829",
}
EXTERNAL = {
    "portfolio21.csv": "7932a2b1a2f3b995c90b98c562b060baa726963711999341564e75c687182b52",
    "payoff35.csv": "8327dff61ae91bf194ee41161bf042ea93c2c8ac3842bd26c1459eba60199eca",
}
EXPORT = {
    **PRIOR,
    **{k: PRIOR[k] + ["target_weight"] for k in ("orders", "trades", "squeezed")},
    "holdings": PRIOR["holdings"] + ["is_st"],
    "summary": PRIOR["summary"] + "beats_c initial_buys add_signals add_fills add_rejected add_end".split(),
    "closed": PRIOR["closed"] + ["add_date", "add_price", "add_quantity"],
}


def verdict(rows, candidate):
    if candidate not in REFINE:
        return False
    found = [r for r in rows if r["strategy"] == candidate]
    return (len(found) == len(END) and {r["year"] for r in found} == set(END)
            and all(r["beats_return"] == 1 and r["beats_c"] == 1 for r in found))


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
    if adds["squeezed"] or (name != "c_add" and adds):
        raise ValueError("加仓占用新名额或非 D 发生加仓。")
    row.update(initial_buys=row["buys"] - adds["filled"], add_signals=sum(adds.values()),
               add_fills=adds["filled"], add_rejected=adds["rejected"], add_end=adds["end"])
    opened = list(open_positions(result.daily, result.holdings, trades, result.dividends))
    if (exits or len(opened) != row["end_positions"]
            or sum((h["net_pnl"] for h in opened), ZERO) != row["open_pnl"]):
        raise ValueError(f"{year} {name} 平仓、未平仓与账户净损益不一致。")
    for k, records in (("open", opened), ("distribution", distribution(closed))):
        tables[k].extend(dict(year=year, strategy=name, **r) for r in records)
    return row


def verify_controls(tables):
    for name, expected in CONTROL_SHA.items():
        stream = io.StringIO(newline="")
        fields = ["year", "strategy"] + [k for k in PRIOR[name] if k not in ("dd_multiple", "dd_warning")]
        writer = csv.DictWriter(stream, fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(r for r in tables[name] if r["strategy"] in CONTROLS)
        if hashlib.sha256(stream.getvalue().encode()).hexdigest() != expected:
            raise ValueError(f"#21 或 C 对照与原始 {name}.csv 不符。")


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


def build_tables(yearly):
    tables = {k: [] for k in EXPORT}
    for year, results, ranks, leaders in yearly:
        names = {r["code"]: r["name"] for r in load_pool(ROOT / "inputs", year) if r["status"] == "success"}
        sizes = Counter(r["date"] for r in ranks)
        tables["ranks"].extend({k: r[k] for k in ("year", *EXPORT["ranks"])} for r in rank_evidence(year, ranks))
        tables["leaders"].extend(trace_leaders(year, leaders, results, names))
        rows = {}
        for name in NAMES:
            for day in results[name].daily:
                day["pool_size"] = sizes[day["date"]]
            rows[name] = account(tables, year, name, results[name], names)
        for name, row in rows.items():
            reference = compare(rows["pay_floor"], row)
            row.update(beats_c=reference.pop("beats_return"), **reference)
            row["beats_return"] = int(row["end_equity"] > rows["ma_anchor_break"]["end_equity"])
            print(year, name, row["end_equity"], f"{row['wins']}/{row['closed']}",
                  "回撤超过警戒线" if row["dd_warning"] else "", flush=True)
    verify_controls(tables)
    for name in REFINE:
        print(name, "通过" if verdict(tables["summary"], name) else "未通过")
    return tables


def publish(output, tables, render=True):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    inputs = ROOT / "inputs"
    for name, digest in EXTERNAL.items():
        if hashlib.sha256((inputs / name).read_text(encoding="utf-8-sig").encode()).hexdigest() != digest:
            raise ValueError(f"原始对照数据有变动 {name}")
    with TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        (stage / "inputs").mkdir()
        for name in [*(f"{year}.csv" for year in END), *EXTERNAL]:
            shutil.copyfile(inputs / name, stage / "inputs" / name)
        for name, fields in EXPORT.items():
            with (stage / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
                keys = ["year"] if name == "ranks" else ["year", "strategy"]
                writer = csv.DictWriter(f, keys + fields, lineterminator="\n")
                writer.writeheader()
                writer.writerows(tables[name])
        if render:
            from aquant.report.refine_html import write_html

            write_html(stage)
        if (output / "inputs").resolve() != inputs.resolve():
            (output / "inputs").mkdir(exist_ok=True)
            for path in (stage / "inputs").iterdir():
                path.replace(output / "inputs" / path.name)
        for path in stage.iterdir():
            if path.is_file():
                path.replace(output / path.name)


def simulate(databases, fetch_missing):
    for year in END:
        pool = load_instruments(year, databases[year], fetch_missing)
        ranks, leaders = build_panel(pool)
        runs = {name: run_portfolio(pool, name, CASH, *allocation(name), leaders=leaders) for name in NAMES}
        yield year, runs, ranks, leaders


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for year in END:
        parser.add_argument(f"--db-{year}", type=Path, default=Path(f"data/{year}.duckdb"))
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue37"))
    parser.add_argument("--fetch-missing", action="store_true", help="允许用免费源补取缺失行情，仍必须通过冻结摘要校验")
    args = parser.parse_args()
    databases = {year: getattr(args, f"db_{year}") for year in END}
    publish(args.output_dir, build_tables(simulate(databases, args.fetch_missing)))


if __name__ == "__main__":
    main()
