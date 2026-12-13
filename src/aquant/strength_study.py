"""Issue #31 短线强信号轮动。使用与 #11、#19 完全相同的市场快照，并复核原单股账本。"""

import argparse
import csv
import hashlib
import io
import json
import shutil
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from aquant.data.store import DataStore
from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig
from aquant.runner import filter_bundle_window, run_single_backtest
from aquant.strategies import get_strategy
from aquant.strength import BASE_PRICE, STRENGTH_FIELDS, STRONG, build_panel
from aquant.config import round_money

ROOT = Path("docs/reports/issue31_strength")
CASH = Decimal("1000000.00")
CONTROLS = ("ma_anchor_break", "rot_reclaim")
NAMES = (*CONTROLS, *STRONG)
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


# 对 #29 固定提交的九张表只保留两对照，列序与原始值完全不变，统一为 UTF-8 无 BOM、LF。
CONTROL_SHA = {
    "closed": "de85c2a9eaa99073afb192be2cae44d86f8ed473d5617259026c507f1e509cf3",
    "daily": "b44123c7e8f4936fba88e56c89edbac0fc0a0d0faca99228631f9b724dceea62",
    "dividends": "89362a05639b9afe85360653ae3aba654ea5c2039e804591cac1de022bb6a0c4",
    "holdings": "6b40e80806b444ea256cd54fa864e76e0fe0a6f79c15f13f26cc222cdf9ab157",
    "monthly": "fc673e103fda31653d7b112cbeafb8d8d1ac8315a107ac5dabfe0701f911d6ea",
    "orders": "2022dae0c3d3150df62212bb4d5887315453dca4c582a35bfc8c57a8cad28331",
    "squeezed": "ecae060244166e2d3f4c24dfc737be51ce5872289a01213939aeab658cc888b8",
    "summary": "1872a682f2133a5a22cd724b1571ddb8bfd57f72309623a547ae1df605653f28",
    "trades": "7f23097c5d1f0860eb259d424b79de775911d608d78abe3339e6748810ac30fb",
}
EXTERNAL = {
    "portfolio21.csv": "7932a2b1a2f3b995c90b98c562b060baa726963711999341564e75c687182b52",
    "rotation29.csv": "0205680f79acd9c3d0968f86733735ff27f9e491688f5de8e001b11baea30653",
    "prior29.csv": "1a36c79e76d327e028683a72da896ee33e5e2a29a255e0abc00da00011cc4c59",
}
EXTRA = ("name raw_open slippage exit_type close_t c1 c2 ma5 ma20 prev_ma5 prev_ma20 prev_amount high20 "
         "avg_amount valid_window entry_aligned held_at_signal entry_cost_total dividend_income exit_proceeds_net").split()
REFERENCE = {
    **FIELDS,
    **{k: ORDER_FIELDS + EXTRA for k in ("orders", "trades", "squeezed")},
    "holdings": FIELDS["holdings"] + ["name", "entry_date", "hold_days"],
    "summary": FIELDS["summary"] + (
        "gross_pnl gross_return net_pnl commission transfer_fee stamp_tax slippage costs cost_ratio fee_share "
        "cost_share turnover avg_hold median_hold max_hold overnight overdue unique_buys scan_days scanned "
        "buy_amount sell_amount").split(),
    "closed": ("symbol name entry_signal entry_date entry_rank entry_price entry_quantity entry_reason "
               "exit_signal exit_date exit_price quantity exit_type exit_reason hold_days delay_days "
               "entry_cost_total exit_proceeds_net dividend_income net_pnl net_return").split(),
    "monthly": "month buys sells unique_buys fees slippage net_pnl net_return turnover end_equity".split(),
}
EXPORT = {
    **REFERENCE,
    **{k: REFERENCE[k] + STRENGTH_FIELDS for k in ("orders", "trades", "squeezed")},
    "daily": REFERENCE["daily"] + ["pool_size"],
    "summary": REFERENCE["summary"] + (
        "slots weight valid_days empty_days empty_ratio empty_valid_days empty_valid_ratio "
        "expect_pnl expect_return mean_cost_rate mean_gross_rate").split(),
    "closed": REFERENCE["closed"] + STRENGTH_FIELDS + "fees slippage cost_rate gross_rate".split(),
    "ranks": ("date symbol score_break score_trend score_reclaim amount_rank "
              "rank_break rank_trend rank_reclaim").split(),
    "leaders": ("date symbol name pool_size pool_rank strength close_t c1 c2 c5 high20 avg_amount "
                "signal_amount prev_amount up5 qualified held queued").split(),
}
ZERO = Decimal("0.00")


def allocation(strategy):
    return (5, Decimal("0.20")) if strategy in STRONG else (10, Decimal("0.10"))


def paired_cost(basis, order):
    """按归属成本分摊买入费用和滑点。若分批退出，末次消化分币尾差。"""
    cost = order["entry_cost_total"]
    if cost <= 0 or cost > basis["cost"]:
        raise ValueError("平仓归属成本超出剩余成本。")
    values = {}
    for field in ("total_fee", "slippage"):
        part = basis[field] if not order["position_after"] else round_money(basis[field] * cost / basis["cost"])
        values[field] = part + order[field]
        basis[field] -= part
    basis["cost"] -= cost
    if bool(basis["cost"]) != bool(order["position_after"]):
        raise ValueError("剩余成本与实际持仓不匹配。")
    rate = (values["total_fee"] + values["slippage"]) / cost
    return dict(fees=values["total_fee"], slippage=values["slippage"], cost_rate=rate,
                gross_rate=order["net_return"] + rate)


def match_positions(daily, holdings, trades, names):
    """按一次开仓到实际归零追踪。送转解锁后分批退出时也保留原始买入日。"""
    index = {r["date"]: i for i, r in enumerate(daily)}
    positions, closed, basis = {}, [], {}
    portfolio = defaultdict(list)
    for h in holdings:
        portfolio[h["date"]].append(h)
    execution = defaultdict(list)
    for order in trades:
        execution[order["trade_date"]].append(order)
    for day, i in index.items():
        for order in execution[day]:
            symbol = order["symbol"]
            if order["side"] == "BUY":
                if symbol in positions:
                    raise ValueError("本实验不允许加仓。")
                positions[symbol] = order
                basis[symbol] = dict(cost=order['amount'] + order['total_fee'], total_fee=order['total_fee'],
                                     slippage=order['slippage'])
                continue
            buy = positions[symbol]
            holding = i - index[buy["trade_date"]]
            delay = i - index[order["signal_date"]] - 1
            if holding < 1 or delay < 0:
                raise ValueError(f"{day} {symbol} 出现当日卖出或提前成交。")
            closed.append(dict(
                symbol=symbol, name=names[symbol], entry_signal=buy["signal_date"], entry_date=buy["trade_date"],
                entry_rank=buy["rank"], entry_price=buy["fill_price"], entry_quantity=buy["quantity"],
                entry_reason=buy["reason"], exit_signal=order["signal_date"], exit_date=day,
                exit_price=order["fill_price"], exit_reason=order["reason"], exit_type=order.get("exit_type", ""),
                hold_days=holding, delay_days=delay, **paired_cost(basis[symbol], order),
                **{k: buy.get(k) for k in STRENGTH_FIELDS},
                **{k: order[k] for k in ("quantity", "entry_cost_total", "exit_proceeds_net", "dividend_income",
                                         "net_pnl", "net_return")},
            ))
            if order["position_after"] == 0:
                del positions[symbol]
        if set(positions) != {h["symbol"] for h in portfolio[day]}:
            raise ValueError(f"{day} 订单和持仓不符。")
        for h in portfolio[day]:
            symbol = h["symbol"]
            entry = positions[symbol]["trade_date"]
            h.update(name=names[symbol], entry_date=entry, hold_days=i - index[entry] + 1)
    return closed


def turnover(trades, daily):
    return sum((t["amount"] for t in trades), ZERO) / 2 / (sum(d["equity"] for d in daily) / len(daily))


def monthly_rows(daily, trades):
    """按自然月对齐权益和实付成本，无交易的月份也保留。"""
    previous = CASH
    for month in dict.fromkeys(d["date"].strftime("%Y-%m") for d in daily):
        days = [d for d in daily if str(d["date"])[:7] == month]
        fills = [t for t in trades if str(t["trade_date"])[:7] == month]
        buys = [t for t in fills if t["side"] == "BUY"]
        equity = days[-1]["equity"]
        yield dict(month=month, buys=len(buys), sells=len(fills)-len(buys),
                   unique_buys=len({t["symbol"] for t in buys}), fees=sum((t["total_fee"] for t in fills), ZERO),
                   slippage=sum((t["slippage"] for t in fills), ZERO), net_pnl=equity - previous,
                   net_return=equity / previous - 1, turnover=turnover(fills, days), end_equity=equity)
        previous = equity


def metrics(summary, daily, trades, closed):
    duration = [r["hold_days"] for r in closed]
    by_fee = {name: sum((r[name] for r in trades), ZERO)
              for name in ("commission", "transfer_fee", "stamp_tax", "slippage")}
    costs = sum(by_fee.values(), ZERO)
    if summary["fees"] != costs - by_fee["slippage"]:
        raise ValueError("显性费用分项不平。")
    net = summary["end_equity"] - CASH
    gross = net + costs
    buys = [r for r in trades if r["side"] == "BUY"]
    return dict(**by_fee, net_pnl=net, gross_pnl=gross, gross_return=gross / CASH,
                costs=costs, cost_ratio=costs / CASH, fee_share=summary["fees"] / gross if gross > 0 else None,
                cost_share=costs / gross if gross > 0 else None, turnover=turnover(trades, daily),
                avg_hold=Decimal(sum(duration)) / len(duration) if duration else None,
                median_hold=median(duration) if duration else None, max_hold=max(duration, default=None),
                overnight=duration.count(1), overdue=sum(n > 3 for n in duration),
                unique_buys=len({t["symbol"] for t in buys}), scan_days=len(daily), scanned=len(daily)*summary["symbols"],
                buy_amount=sum((t["amount"] for t in buys), ZERO),
                sell_amount=sum((t["amount"] for t in trades if t["side"] == "SELL"), ZERO))


def exposure(strategy, daily, closed):
    slots, weight = allocation(strategy)
    valid = [r for r in daily if r["pool_size"]]
    empty = sum(not r["positions"] for r in daily)
    empty_valid = sum(not r["positions"] for r in valid)

    def mean(key):
        return sum(r[key] for r in closed) / len(closed) if closed else None

    return dict(slots=slots, weight=weight, valid_days=len(valid), empty_days=empty,
                empty_ratio=Decimal(empty) / len(daily), empty_valid_days=empty_valid,
                empty_valid_ratio=Decimal(empty_valid) / len(valid) if valid else None,
                expect_pnl=mean("net_pnl"), expect_return=mean("net_return"),
                mean_cost_rate=mean("cost_rate"), mean_gross_rate=mean("gross_rate"))


def add_result(tables, year, strategy, result, names):
    orders = result.orders
    for order in orders:
        order["name"] = names[order["symbol"]]
    trades = [o for o in orders if o["status"] == "filled"]
    squeezed = [o for o in orders if o["status"] == "squeezed"]
    closed = match_positions(result.daily, result.holdings, trades, names)
    if strategy in (*STRONG, 'rot_reclaim') and any(r["hold_days"] - r["delay_days"] > 3 for r in closed):
        raise ValueError("发现未按期发出退出意图的交易。")
    summary = summarize(result, len(names), trades, squeezed)
    summary.update(metrics(summary, result.daily, trades, closed))
    summary.update(exposure(strategy, result.daily, closed))
    month = list(monthly_rows(result.daily, trades))
    rows = dict(vars(result), trades=trades, squeezed=squeezed, closed=closed, monthly=month, summary=[summary])
    for key, group in rows.items():
        tables[key].extend(dict(year=year, strategy=strategy, **r) for r in group)
    return summary


def verify_controls(tables):
    for name, fields in REFERENCE.items():
        stream = io.StringIO(newline="")
        w = csv.DictWriter(stream, ["year", "strategy", *fields], lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(r for r in tables[name] if r["strategy"] in CONTROLS)
        if hashlib.sha256(stream.getvalue().encode()).hexdigest() != CONTROL_SHA[name]:
            raise ValueError(f"#21 或 #29 对照与原始 {name}.csv 不符。")


def verdict(summary, candidate):
    if candidate not in STRONG:
        return False
    for year in END:
        rows = {r["strategy"]: r for r in summary if r["year"] == year}
        if candidate not in rows or "ma_anchor_break" not in rows:
            return False
        if not improves(rows["ma_anchor_break"], rows[candidate]):
            return False
    return True


def trace_leaders(year, leaders, results, names):
    held = {(s, h["date"], h["symbol"]) for s in STRONG for h in results[s].holdings}
    queued = Counter((s, o["signal_date"], o["symbol"]) for s in STRONG
                     for o in results[s].orders if o["side"] == "BUY")
    for r in leaders:
        key = r["strategy"], r["date"], r["symbol"]
        expected = int(r["qualified"] and key not in held)
        if queued.pop(key, 0) != expected:
            raise ValueError(f"{key} 前五名与决策不符。")
        yield dict(year=year, **r, name=names[r["symbol"]], held=int(key in held), queued=expected)
    if queued:
        raise ValueError("出现未入榜的买单。")


def rank_evidence(year, ranks):
    """全池只导出强度与名次，避免随报告分发完整的逐股日线。成交额相同者同名次。"""
    by_day = defaultdict(list)
    for r in ranks:
        by_day[r["date"]].append(r)
    for day, group in by_day.items():
        amounts = sorted((r["signal_amount"] for r in group), reverse=True)
        places = {}
        for i, a in enumerate(amounts, 1):
            places.setdefault(a, i)
        for r in group:
            item = dict(year=year, date=day, symbol=r["symbol"], amount_rank=places[r["signal_amount"]])
            for name, base in BASE_PRICE.items():
                key = name.removeprefix("strong_")
                item["score_" + key] = r["close_t"] / r[base] - 1
                item["rank_" + key] = r["rank_" + key]
            yield item


def build_tables(yearly):
    tables = {k: [] for k in EXPORT}
    for year, results, ranks, leaders in yearly:
        names = {r["code"]: r["name"] for r in load_pool(ROOT / "inputs", year) if r["status"] == "success"}
        sizes = Counter(r["date"] for r in ranks)
        tables["ranks"].extend(rank_evidence(year, ranks))
        tables["leaders"].extend(trace_leaders(year, leaders, results, names))
        for name in NAMES:
            for day in results[name].daily:
                day["pool_size"] = sizes[day["date"]]
            row = add_result(tables, year, name, results[name], names)
            print(year, name, row["end_equity"], f"{row['wins']}/{row['closed']}", flush=True)
    verify_controls(tables)
    for name in STRONG:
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
            from aquant.report.strength_html import write_html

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
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue31"))
    parser.add_argument("--fetch-missing", action="store_true", help="允许用免费源补取缺失行情，仍必须通过冻结摘要校验")
    args = parser.parse_args()
    databases = {year: getattr(args, f"db_{year}") for year in END}
    publish(args.output_dir, build_tables(simulate(databases, args.fetch_missing)))


if __name__ == "__main__":
    main()
