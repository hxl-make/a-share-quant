"""#35 预登记 7668082611。只用两期净收益裁决，胜率和回撤单列。"""

import argparse
import csv
import hashlib
import io
import shutil
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant.engine.portfolio import run_portfolio
from aquant.payoff import ENTRY, PAYOFF
from aquant.strength import build_panel
from aquant.strength_study import (
    CASH, END, EXPORT as PRIOR, ROOT, ZERO, add_result, allocation, load_instruments, load_pool, rank_evidence,
)

CONTROLS = ("ma_anchor_break", "strong_reclaim")
NAMES = (*CONTROLS, *PAYOFF)
RANKED = tuple(k for k in NAMES if ENTRY.get(k, k) == "strong_reclaim")
# #31 提交 1063f08，取两个对照全部原列，保留原行序，UTF-8 无 BOM 及 LF。
CONTROL_SHA = {
    "closed": "a1211c0c47161fe15fcdc1d4ebf91152ce34beb0159db9253fb47507e6a88160",
    "daily": "e7174fca8708b3e5157125d97de37c2702f59f1ef32a22be5a3a0540b6bcf6df",
    "dividends": "964cbf7935a9fd0849a6b80e79b10e6821cde163bfce12fa0a0b697e7ceb4096",
    "holdings": "f03ef6f86cdd03ce75f79e324086e4b58014099ddcaf206ab2ebbc9ecb6764b1",
    "monthly": "c80906cc2c7f1588f0b24f91f6089cf587f1bf8a46d9bfd680c8fc5b6319bbc4",
    "orders": "7cc5b2fcd77747f73e367ca9db1d2e32be16bd671a55efc8960f9f05ea6af46b",
    "squeezed": "8723388cf82819534efb21c725e1d3d536eca94761c553077428a71df4f4391f",
    "summary": "0ae26398225b3f786db9a6ce3229dff42bd3670d7a46ae60c090aea0e0d75424",
    "trades": "16bc4eda4b87588cf0a6cb44fdca1144eae312ca1a75089e3956c37388ffd4b2",
}
EXTERNAL = {
    "portfolio21.csv": "7932a2b1a2f3b995c90b98c562b060baa726963711999341564e75c687182b52",
    "strength31.csv": "db2cd424c322414aed82c1f1abe92a2aa4901f046477b742795ea560391753b4",
}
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


def account(tables, year, name, result, names, reference):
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
    row.update(payoff_metrics(closed, row["net_pnl"]), **compare(reference or row, row))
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
        fields = ["year", "strategy", *PRIOR[name]]
        writer = csv.DictWriter(stream, fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(r for r in tables[name] if r["strategy"] in CONTROLS)
        if hashlib.sha256(stream.getvalue().encode()).hexdigest() != expected:
            raise ValueError(f"#21 或 #31 对照与原始 {name}.csv 不符。")


def trace_leaders(year, leaders, results, names):
    for name in RANKED:
        held = {(h["date"], h["symbol"]) for h in results[name].holdings}
        queued = Counter((o["signal_date"], o["symbol"]) for o in results[name].orders if o["side"] == "BUY")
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
        reference = None
        for name in NAMES:
            for day in results[name].daily:
                day["pool_size"] = sizes[day["date"]]
            row = account(tables, year, name, results[name], names, reference)
            if name == CONTROLS[0]:
                reference = row
            print(year, name, row["end_equity"], f"{row['wins']}/{row['closed']}",
                  "回撤超过警戒线" if row["dd_warning"] else "", flush=True)
    verify_controls(tables)
    for name in PAYOFF:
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
            from aquant.report.payoff_html import write_html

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
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue35"))
    parser.add_argument("--fetch-missing", action="store_true", help="允许用免费源补取缺失行情，仍必须通过冻结摘要校验")
    args = parser.parse_args()
    databases = {year: getattr(args, f"db_{year}") for year in END}
    publish(args.output_dir, build_tables(simulate(databases, args.fetch_missing)))


if __name__ == "__main__":
    main()
