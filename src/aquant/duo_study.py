"""#43 先重放 #41 对照，再按登记规则比较 A、B、C 及贡献。"""

import argparse
import csv
import hashlib
import shutil
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant.duo_engine import ANCHOR, E, OWNERS, SHARED, shared_portfolio
from aquant.payoff_study import open_positions, payoff_metrics
from aquant.rolling import CAPITAL, NAMES, rolling_portfolio
from aquant.rolling_inputs import panel, prepare
from aquant.strength_study import ZERO, match_positions, turnover
from aquant.years_data import DATA, PERIODS, ROOT
from aquant.years_study import EXPORT, annual, combine, impact, tag_year

CONTROLS = (E, ANCHOR, "ma_cross")
PLANS = ("half", *SHARED)
DETAIL = ("orders", "trades", "closed", "open", "holdings", "dividends")
COST_FIELDS = ("commission", "transfer_fee", "stamp_tax", "slippage")
FIELDS = {
    "summary": ("strategy days initial_cash end_equity net_pnl net_return max_drawdown win_rate wins closed "
                "payoff avg_hold turnover costs empty_days empty_ratio trades lot_rejections min_commissions "
                "min_extra forced_sells cross_year commission transfer_fee stamp_tax slippage closed_pnl open_pnl "
                "end_positions beats_equity dd_ok verdict").split(),
    **{key: ["year", "strategy"] + EXPORT[key] + ["owner"] for key in DETAIL},
    "daily": ["year", "strategy"] + EXPORT["daily"] + ["e_positions", "anchor_positions"],
    "sleeves": ["year", "strategy"] + EXPORT["daily"] + ["owner"],
    "annual": ["year", "strategy"] + EXPORT["annual"],
    "components": ("strategy owner net_pnl closed_pnl open_pnl contribution commission transfer_fee stamp_tax "
                   "slippage costs trades buys wins closed win_rate payoff signals squeezed rejected "
                   "lot_rejections holding_days").split(),
    "windows": "strategy window days invested_days net_pnl anchor_pnl e_pnl".split(),
    "comparison": ("strategy signal_date symbol name control_status plan_status control_qty plan_qty "
                   "control_amount plan_amount").split(),
    "conflicts": "strategy date symbol name reason chosen blocked".split(),
    "attribution": "strategy date owner cash_flow market_value net_pnl cumulative_pnl".split(),
    "leaders": ["year", "strategy"] + EXPORT["leaders"],
    "ranks": ["year"] + EXPORT["ranks"],
}
# #41 a97022d 公开 CSV 的原字节（含 UTF-8 BOM）。在加入本轮字段前逐表核对。
ORIGINAL = {
    "daily": "2497edf851581820717f743908595b7126e8b62f489492db33c241acefc8d120",
    "holdings": "f4aa34d445e438bad65c5d4a6afdfc03d691a6f7100a271032fd1567b3b62519",
    "orders": "5fe38adb4fac2d67a94ffa5db710d3d411687712bc71f93147260be688a5fd56",
    "trades": "cdd1dedb918a506ee6f601a8e779662aebce74aedfe0c1fa185a880e5022881b",
    "dividends": "d6c4c25b893d51e55c78b91667a7ecaa958f3d3efa2010084eea49732099356d",
    "leaders": "060a8c859bc4833a69e5c17bcc2d26c198f3c1ca43d1d09f202b1c3905980123",
    "annual": "f290d57fe74e968739458f0f45eebb290f0abd7d65f6171153a7c5136348f094",
    "ranks": "8beb3e27aedab53f32d7b605eb7089c0d40316a5adbd68e55972e39af874d604",
    "closed": "9b5e40fcd237c525cbd3e6af5b022dab2ba875d863c11abac897ee84ecae7585",
    "open": "98a9b62d1363ce07bfd681486077cd1a241e8765ca7a4841530623417dbc6190",
}


def verdict(end_equity, drawdown, e_equity, e_drawdown):
    if end_equity <= e_equity:
        return "未通过"
    return "通过" if drawdown >= e_drawdown else "风险换收益"


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def verify_controls(control):
    with TemporaryDirectory() as tmp:
        for k, digest in ORIGINAL.items():
            file = Path(tmp) / f"{k}.csv"
            fields = (["year"] if k == "ranks" else ["year", "strategy"]) + EXPORT[k]
            write_csv(file, fields, control[k])
            if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
                raise ValueError(f"#41 对照 {k} 与冻结报告不一致。")


def split_daily(sleeves):
    """A 两条资金轨迹逐日相加。从合计权益计算净值和回撤。"""
    peak = CAPITAL
    for e, a in zip(*(s.daily for s in sleeves), strict=True):
        if e["date"] != a["date"] or e["pool_size"] != a["pool_size"]:
            raise ValueError("子账户日历或股票池不同。")
        row = {k: e[k] + a[k] for k in ("cash", "receivable", "market_value", "equity",
                                        "positions", "paid", "entitled", "buys", "sells", "squeezed")}
        peak = max(peak, row["equity"])
        yield dict(row, date=e["date"], pool_size=e["pool_size"], nav=row["equity"] / CAPITAL,
                   drawdown=row["equity"] / peak - 1, usage=row["market_value"] / row["equity"])


def details(result, names, owner=None):
    # A 的同股交易可能同时由两个子账持有，必须各自匹配后才能合并。
    for row in result.orders:
        row["name"] = names[row["symbol"]]
    if owner:
        for row in (*result.orders, *result.holdings, *result.dividends):
            row["owner"] = owner
    trades = [r for r in result.orders if r["status"] == "filled"]
    sales = {(r["trade_date"], r["symbol"]): r for r in trades if r["side"] == "SELL"}
    buys = {(r["trade_date"], r["symbol"]): r["owner"] for r in trades if r["side"] == "BUY"}
    closed = match_positions(result.daily, result.holdings, trades, names)
    opened = list(open_positions(result.daily, result.holdings, trades, result.dividends))
    for r in closed:
        t = sales.pop((r["exit_date"], r["symbol"]))
        r.update(peak_close=t.get("peak_close"), low5=t.get("low5"), entry_aligned=t.get("entry_aligned"),
                 exit_close=t.get("close_t"), owner=t["owner"])
    for r in opened:
        r["owner"] = buys[r["entry_date"], r["symbol"]]
    for r in (*closed, *result.holdings):
        if r["owner"] != buys[r["entry_date"], r["symbol"]]:
            raise ValueError("持仓或卖出时归属发生变化。")
    if sales:
        raise ValueError("未匹配卖单。")
    return dict(orders=result.orders, trades=trades, closed=closed, open=opened,
                holdings=result.holdings, dividends=result.dividends)


def grouped_plan(name, results, names, sizes, days, tables):
    group = {k: [] for k in DETAIL}
    for idx, result in enumerate(results):
        if [r["date"] for r in result.daily] != days:
            raise ValueError("组合日历不一致。")
        for row in result.daily:
            row["pool_size"] = sizes[row["date"]]
            if name == "half":
                tables["sleeves"].append(dict(year=row["date"].year, strategy=name, owner=OWNERS[idx], **row))
        for key, records in details(result, names, OWNERS[idx] if name == "half" else None).items():
            group[key].extend(dict(year=tag_year(key, r), strategy=name, **r) for r in records)
    if name == "half":
        # 同日的两个子账各自保持原始撮合顺序，不按代码重新排序。
        for k in ("orders", "trades", "holdings", "closed", "dividends"):
            field = {"holdings": "date", "closed": "exit_date", "dividends": "ex_date"}.get(k, "trade_date")
            group[k].sort(key=lambda r: r[field] or days[-1])
    daily = split_daily(results) if name == "half" else results[0].daily
    group["daily"] = [dict(year=r["date"].year, strategy=name, **r) for r in daily]
    return group


def performance(group):
    fills, orders, closed = (group[k] for k in ("trades", "orders", "closed"))
    by_fee = {k: sum((r[k] for r in fills), ZERO) for k in COST_FIELDS}
    realized = sum((r["net_pnl"] for r in closed), ZERO)
    unrealized = sum((r["net_pnl"] for r in group["open"]), ZERO)
    pnl = realized + unrealized
    stats = payoff_metrics(closed, pnl)
    winning = sum(r["net_pnl"] > 0 for r in closed)
    return dict(net_pnl=pnl, closed_pnl=realized, open_pnl=unrealized, **by_fee, costs=sum(by_fee.values()),
                trades=len(fills), wins=winning, closed=len(closed),
                win_rate=Decimal(winning) / len(closed) if closed else None, payoff=stats["payoff"],
                lot_rejections=impact(orders, closed)["lot_rejections"])


def summarize(name, group, reference):
    stats = performance(group)
    rows, closed = group["daily"], group["closed"]
    end, dd = rows[-1]["equity"], min(r["drawdown"] for r in rows)
    if end != CAPITAL + stats["net_pnl"] or rows[-1]["positions"] != len(group["open"]):
        raise ValueError(f"{name} 已平、未平与总权益不符。")
    empty = sum(not r["positions"] for r in rows)
    if name in PLANS:
        base, risk = reference["end_equity"], reference["max_drawdown"]
        stats.update(beats_equity=int(end > base), dd_ok=int(dd >= risk), verdict=verdict(end, dd, base, risk))
    stats.update(impact(group["orders"], closed))
    return dict(strategy=name, days=len(rows), initial_cash=CAPITAL, end_equity=end,
                net_return=end / CAPITAL - 1, max_drawdown=dd, turnover=turnover(group["trades"], rows),
                avg_hold=Decimal(sum(r["hold_days"] for r in closed)) / len(closed) if closed else None,
                empty_days=empty, empty_ratio=Decimal(empty) / len(rows), end_positions=len(group["open"]), **stats)


def attribution(name, group, tables, idle):
    # 股息在除权日计入应收。转入可用现金时不能重复计收入。
    changes = defaultdict(dict)
    for owner in OWNERS:
        part = {k: [r for r in group[k] if r["owner"] == owner] for k in DETAIL}
        stats = performance(part)
        flow, value = defaultdict(Decimal), defaultdict(Decimal)
        for t in part["trades"]:
            flow[t["trade_date"]] += (t["amount"] if t["side"] == "SELL" else -t["amount"]) - t["total_fee"]
        for d in part["dividends"]:
            flow[d["ex_date"]] += d["gross_cash_amount"]
        for h in part["holdings"]:
            value[h["date"]] += h["market_value"]
        total, previous_value = ZERO, ZERO
        for r in group["daily"]:
            day = r["date"]
            change = flow[day] + value[day] - previous_value
            changes[day][owner] = change
            total += change
            previous_value = value[day]
            tables["attribution"].append(dict(strategy=name, date=day, owner=owner, cash_flow=flow[day],
                                              market_value=value[day], net_pnl=change, cumulative_pnl=total))
        if total != stats["net_pnl"]:
            raise ValueError(f"{name} {owner} 每日归属不能对回已平和未平损益。")
        count = Counter(r["status"] for r in part["orders"] if r["side"] == "BUY")
        tables["components"].append(dict(
            strategy=name, owner=owner, contribution=total / CAPITAL, **stats,
            buys=count["filled"], signals=sum(count.values()), squeezed=count["squeezed"],
            rejected=count["rejected"], holding_days=sum(v > 0 for v in value.values())))
    previous = CAPITAL
    for r in group["daily"]:
        if sum(changes[r["date"]].values()) != r["equity"] - previous:
            raise ValueError(f"{name} {r['date']} 两个组件的贡献与当日损益不平。")
        previous = r["equity"]
    for window in ("idle", "sep2024"):
        selected = [r for r in group["daily"] if (r["date"] in idle if window == "idle"
                                                  else str(r["date"]).startswith("2024-09"))]
        e, anchor = (sum(changes[r["date"]][k] for r in selected) for k in OWNERS)
        tables["windows"].append(dict(strategy=name, window=window, days=len(selected),
                                      invested_days=sum(r["positions"] > 0 for r in selected),
                                      net_pnl=e + anchor, anchor_pnl=anchor, e_pnl=e))


def compare_entries(orders, conflicts):
    """逐笔对应 E 单独运行时的买入与组合 E 的买入。只要有一边成交，就保留。"""
    by_plan = defaultdict(dict)
    for row in orders:
        if row["owner"] != E or row["side"] != "BUY":
            continue
        key = row["signal_date"], row["symbol"]
        book = by_plan[row["strategy"]]
        if key in book:
            raise ValueError("E 同一日同一证券出现重复买单。")
        book[key] = row
    for row in conflicts:
        if row["blocked"] == E:
            book = by_plan[row["strategy"]]
            key = row["date"], row["symbol"]
            if key in book:
                raise ValueError("被挡住的 E 信号仍进入了队列。")
            book[key] = dict(status=row["reason"], name=row["name"])
    ref = by_plan[E]
    for plan in PLANS:
        actual = by_plan[plan]
        for key in sorted(ref.keys() | actual.keys()):
            a, b = ref.get(key, {}), actual.get(key, {})
            if "filled" not in (a.get("status"), b.get("status")):
                continue
            yield dict(strategy=plan, signal_date=key[0], symbol=key[1], name=(a or b)["name"],
                       control_status=a.get("status", "absent"), plan_status=b.get("status", "absent"),
                       control_qty=a.get("quantity"), plan_qty=b.get("quantity"),
                       control_amount=a.get("amount"), plan_amount=b.get("amount"))


def assemble(results, metadata):
    eligible, names, days, ranks, leaders = metadata
    reference = combine({k: results[k] for k in NAMES}, metadata)
    verify_controls(reference)
    print("已对齐 #41 十份原始结果表。", flush=True)
    tables = {k: [] for k in FIELDS}
    tables["leaders"], tables["ranks"] = reference["leaders"], ranks
    sizes = Counter(r["date"] for r in ranks)
    idle = {r["date"] for r in results[E].daily if not r["positions"]}
    for k in (*CONTROLS, *PLANS):
        if k in CONTROLS:
            group = {tab: [r for r in reference[tab] if r["strategy"] == k] for tab in (*DETAIL, "daily")}
            for tab in DETAIL:
                for r in group[tab]:
                    r["owner"] = k
        else:
            if k == "half":
                portfolios = [results["half_" + name] for name in OWNERS]
            else:
                result, conflicts = results[k]
                portfolios = [result]
                for conflict in conflicts:
                    tables["conflicts"].append(dict(strategy=k, name=names[conflict["symbol"]], **conflict))
            group = grouped_plan(k, portfolios, names, sizes, days, tables)
        positions = Counter((h["date"], h["owner"]) for h in group["holdings"])
        for d in group["daily"]:
            d.update(e_positions=positions[d["date"], E], anchor_positions=positions[d["date"], ANCHOR])
        row = summarize(k, group, tables["summary"][0] if tables["summary"] else None)
        years = list(annual(k, group, eligible))
        if sum(r["net_pnl"] for r in years) != row["net_pnl"]:
            raise ValueError("年度权益变化之和与全程不符。")
        if k in PLANS:
            # 在按组件归集后恢复全组合前五的标记。
            attribution(k, group, tables, idle)
            payoff_metrics(group["closed"], row["net_pnl"])
            print(k, row["end_equity"], row["max_drawdown"], row["verdict"], flush=True)
        tables["summary"].append(row)
        tables["annual"].extend(years)
        for key, records in group.items():
            tables[key].extend(records)
    tables["comparison"].extend(compare_entries(tables["orders"], tables["conflicts"]))
    return tables


def publish(output, tables):
    from aquant.report.duo_html import write_html

    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        shutil.copytree(ROOT / "inputs", stage / "inputs")
        for name, fields in FIELDS.items():
            write_csv(stage / f"{name}.csv", fields, tables[name])
        write_html(stage)
        (output / "inputs").mkdir(exist_ok=True)
        for path in stage.rglob("*"):
            if path.is_file():
                path.replace(output / path.relative_to(stage))


def run(data, workers):
    spans, eligible, names, days = prepare(data)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {s: pool.submit(rolling_portfolio, spans, eligible, s) for s in ("ma_cross", ANCHOR)}
        futures["half_" + ANCHOR] = pool.submit(rolling_portfolio, spans, eligible, ANCHOR,
                                                initial_cash=CAPITAL / 2)
        ranks, leaders = panel(spans, eligible, days)
        for k in SHARED:
            futures[k] = pool.submit(shared_portfolio, spans, eligible, k, leaders)
        futures[E] = pool.submit(rolling_portfolio, spans, eligible, E, leaders)
        futures["half_" + E] = pool.submit(rolling_portfolio, spans, eligible, E, leaders,
                                           initial_cash=CAPITAL / 2)
        results = {k: job.result() for k, job in futures.items()}
    return assemble(results, (eligible, names, days, ranks, leaders))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue43"))
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=3)
    args = parser.parse_args()
    publish(args.output_dir, run(args.data, args.workers))


if __name__ == "__main__":
    main()
