"""Issue #21 组合对照。使用与 #11、#19 完全相同的市场快照，并复核原单股账本。"""

import argparse
import csv
import hashlib
import json
import shutil
from collections import Counter
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from aquant.data.store import DataStore
from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig
from aquant.runner import filter_bundle_window, run_single_backtest
from aquant.strategies import get_strategy

ROOT = Path("docs/reports/issue21_portfolio")
CASH = Decimal("1000000.00")
NAMES = ("ma_cross", "ma_anchor_break")
END = {2025: date(2025, 12, 31), 2026: date(2026, 11, 30)}
COUNTS = {2025: {"success": 351}, 2026: {"success": 242, "skipped": 55, "failed": 3}}
INPUT_SHA = {
    2025: "57abdcc6b941224b237fc650f101ef4e32b012f0bd006148dc96e7156e77bed6",
    2026: "43bf25d4f7e55338d0755e548709995e7ece95ca730ad5ec1c355510656597b2",
}


def digest(records):
    data = json.dumps(records, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def market_digest(bundle):
    """核对全部原始行情、交易日历、公司行为和证券信息。"""
    return digest({
        "bars": [asdict(b) for b in bundle.bars], "calendar": bundle.trading_calendar,
        "actions": [asdict(a) for a in bundle.corp_actions], "security": asdict(bundle.security_info),
    })


def ledger_digest(result):
    return digest({key: [asdict(v) for v in getattr(result, key)]
                   for key in ("trades", "closed_trades", "daily_equity", "dividends", "rejections")})


def load_pool(folder, year):
    path = Path(folder) / f"{year}.csv"
    # 忽略 BOM 和 Git 在 Windows 上自动转换的行尾。
    content = path.read_text(encoding="utf-8-sig")
    if hashlib.sha256(content.encode()).hexdigest() != INPUT_SHA[year]:
        raise ValueError(f"{year} 年 #11 输入清单校验失败。")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (Counter(r["status"] for r in rows) != COUNTS[year]
            or len({r["code"] for r in rows}) != len(rows)):
        raise ValueError(f"{year} 年样本计数或代码不符。")
    return rows


def read_market(store, record, start, end, fetch_missing=False):
    code = record["code"]
    sid = record["snapshot_id"]
    if not store.has_snapshot(sid):
        # 其他机器可以使用内容完全相同的快照，不依赖本机路径或抓取时间。
        cached = store.find_latest_snapshot(code, start, end, require_valid=True)
        if cached and market_digest(store.load_snapshot(cached.snapshot_id)) == record["market_sha256"]:
            sid = cached.snapshot_id
        elif fetch_missing:
            from aquant.data.baostock_src import fetch_from_baostock

            raw = fetch_from_baostock(code, start, end)
            if raw.warnings:
                raise ValueError(f"{code} 免费源数据不完整，停止复现。{raw.warnings}")
            meta = store.write_snapshot(
                code, start, end, raw.bars, raw.trading_calendar, raw.corp_actions, raw.security_info,
                "baostock", has_independent_calendar=True, has_corp_actions=True, has_security_status=True,
            )
            sid = meta.snapshot_id
        else:
            raise ValueError(f"{code} 缺少匹配的本地快照 {sid}，请使用冻结数据库或显式指定 --fetch-missing。")
    bundle = store.load_snapshot(sid)
    if market_digest(bundle) != record["market_sha256"]:
        raise ValueError(f"{code} 的行情、日历、证券资料或公司行为与冻结数据不符，不能替换原样本。")
    return bundle


def load_instruments(year, db, fetch_missing=False):
    start, end = date(year, 1, 1), END[year]
    store = DataStore(db)
    pool = {}
    for source in load_pool(ROOT / "inputs", year):
        if source["status"] != "success":
            continue
        code = source["code"]
        bundle = read_market(store, source, start, end, fetch_missing)
        baseline, _, _ = run_single_backtest(
            bundle, code, start, end, get_strategy("ma_cross"), Decimal("100000.00"), 1, write_reports=False,
        )
        if ledger_digest(baseline) != source["ledger_sha256"]:
            raise ValueError(f"{year} {code} 的单股基线与 #11 不符。")
        bars, cal, actions = filter_bundle_window(bundle, start, end)
        pool[code] = Instrument(BacktestConfig(code, start, end, CASH), bars, actions, bundle.security_info, cal)
    print(f"{year} 年 {len(pool)} 份行情及单股基线账本摘要核对通过。", flush=True)
    return pool


ORDER_FIELDS = (
    "signal_date,trade_date,symbol,side,rank,signal_amount,trigger,reason,status,detail,"
    "quantity,fill_price,amount,commission,transfer_fee,stamp_tax,total_fee,cash_after,position_after,"
    "net_pnl,net_return"
).split(",")
FIELDS = {
    "summary": ("symbols,days,initial_cash,end_equity,net_return,max_drawdown,win_rate,wins,closed,trades,"
                "buys,sells,fees,avg_positions,avg_usage,best_pnl,worst_pnl,best_return,worst_return,"
                "buy_signals,squeezed,rejected_buys,rejected_sells,end_buys,end_sells,end_positions").split(","),
    "daily": ("date,cash,receivable,market_value,equity,nav,drawdown,positions,usage,paid,entitled,"
              "buys,sells,squeezed").split(","),
    "orders": ORDER_FIELDS,
    "trades": ORDER_FIELDS,
    "squeezed": ORDER_FIELDS,
    "holdings": "date,symbol,shares,sellable,close,market_value,suspended".split(","),
    "dividends": ("symbol,record_date,ex_date,pay_date,shares_entitled,cash_div_per_share,gross_cash_amount,"
                  "bonus_shares,settled_date,bonus_ratio,share_listing_date").split(","),
}


def summarize(result, symbols, trades, squeezed):
    daily = result.daily
    counts = Counter((o["side"], o["status"]) for o in result.orders)
    closed = [t for t in trades if t["side"] == "SELL"]
    pnls = [t["net_pnl"] for t in closed]
    returns = [t["net_return"] for t in closed]
    wins = sum(p > 0 for p in pnls)
    final = daily[-1]
    return dict(
        symbols=symbols, days=len(daily), initial_cash=CASH, end_equity=final["equity"],
        net_return=final["nav"] - 1, max_drawdown=min(d["drawdown"] for d in daily),
        win_rate=Decimal(wins) / len(closed) if closed else None, wins=wins, closed=len(closed),
        trades=len(trades), buys=counts["BUY", "filled"], sells=len(closed),
        fees=sum(t["total_fee"] for t in trades),
        avg_positions=Decimal(sum(d["positions"] for d in daily)) / len(daily),
        avg_usage=sum(d["usage"] for d in daily) / len(daily),
        best_pnl=max(pnls, default=None), worst_pnl=min(pnls, default=None),
        best_return=max(returns, default=None), worst_return=min(returns, default=None),
        buy_signals=sum(o["side"] == "BUY" for o in result.orders), squeezed=len(squeezed),
        rejected_buys=counts["BUY", "rejected"], rejected_sells=counts["SELL", "rejected"],
        end_buys=counts["BUY", "end"], end_sells=counts["SELL", "end"], end_positions=final["positions"],
    )


def improves(base, candidate):
    # 总本金固定，用分和交叉乘法裁决，不用四舍五入的百分数。
    return (candidate["end_equity"] > base["end_equity"] and min(base["closed"], candidate["closed"]) > 0
            and candidate["wins"] * base["closed"] > base["wins"] * candidate["closed"])


def study(databases, output, fetch_missing=False):
    tables = {key: [] for key in FIELDS}
    passed = []
    for year in END:
        pool = load_instruments(year, databases[year], fetch_missing)
        summaries = []
        for name in NAMES:
            result = run_portfolio(pool, name, CASH)
            trades = [o for o in result.orders if o["status"] == "filled"]
            squeezed = [o for o in result.orders if o["status"] == "squeezed"]
            summary = summarize(result, len(pool), trades, squeezed)
            summaries.append(summary)
            for key, rows in dict(vars(result), trades=trades, squeezed=squeezed, summary=[summary]).items():
                tables[key].extend(dict(year=year, strategy=name, **r) for r in rows)
            print(year, name, summary, flush=True)
        passed.append(improves(*summaries))
    output.mkdir(parents=True, exist_ok=True)
    if output.resolve() != ROOT.resolve():
        (output / "inputs").mkdir(exist_ok=True)
        for year in END:
            shutil.copyfile(ROOT / "inputs" / f"{year}.csv", output / "inputs" / f"{year}.csv")
    for name, fields in FIELDS.items():
        with (output / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            # 组合引擎后来扩展了订单证据列，#21 的三张订单表仍按原列导出。
            extras = "ignore" if name in ("orders", "trades", "squeezed") else "raise"
            writer = csv.DictWriter(f, ["year", "strategy", *fields], lineterminator="\n", extrasaction=extras)
            writer.writeheader()
            writer.writerows(tables[name])
    print("两期组合相对改善" + ("成立" if all(passed) else "未成立"), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for year in END:
        parser.add_argument(f"--db-{year}", type=Path, default=Path(f"data/{year}.duckdb"))
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue21"))
    parser.add_argument("--fetch-missing", action="store_true", help="允许从免费 BaoStock 补取，仍须与原快照一致")
    args = parser.parse_args()
    study({year: getattr(args, f"db_{year}") for year in END}, args.output_dir, args.fetch_missing)
    from aquant.report.portfolio_html import write_html

    write_html(args.output_dir)


if __name__ == "__main__":
    main()
