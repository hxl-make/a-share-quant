"""#33 按原版买入信号日做描述性归因，任何市场及行业数据均不参与模拟决策。

market33.csv 的日收益来自 BaoStock 日线 sh.000300，按 close / preclose - 1 计算。
其余四列为 #17 的 market.csv 同日上落和封板家数，原表 UTF-8 无 BOM、LF 摘要
835d40684478a2e300c09e2604bfd98774a5318544a513bf906bb82d319194b5。
industry33.csv 按买单代码和信号日期查询 BaoStock query_stock_industry(code, date)。
只保留证监会行业分类和 updateDate，不能据此断言历史资料从未修订。
"""

import csv
import hashlib
import io
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from statistics import stdev


CONTEXT_SHA = {
    "market33.csv": "4923e1e095a8645ece9c1274f987d30da1b5362b4a889d7f8891970aed5a1d99",
    "industry33.csv": "de735d74d6157be94293ee91045747c0f8895584866888c152d46a2b7e9000af",
}


def _read(inputs, name):
    text = (inputs / name).read_text(encoding="utf-8-sig")
    if hashlib.sha256(text.encode()).hexdigest() != CONTEXT_SHA[name]:
        raise ValueError(f"市场或行业输入已变化 {name}")
    return list(csv.DictReader(io.StringIO(text)))


def _unique(rows, *keys):
    indexed = {tuple(r[k] for k in keys): r for r in rows}
    if len(indexed) != len(rows):
        raise ValueError(f"重复的记录 {keys}")
    return indexed


def _market(rows):
    result = {}
    for row in rows:
        day = row["date"]
        up, down, upper, lower = (int(row[k]) for k in ("up", "down", "limit_up", "limit_down"))
        if day in result or not (0 <= upper <= up and 0 <= lower <= down and up + down > 0):
            raise ValueError(f"市场计数有误或日期重复 {day}")
        result[day] = dict(index_return=Decimal(row["index_return"]), breadth=Decimal(up) / (up + down),
                           limit_up=upper, limit_down=lower)
    return result


def _link(market, tags, closed, orders):
    industries = _unique(tags, "signal_date", "symbol")
    sales = _unique(closed, "entry_signal", "symbol")
    records = []
    for order in orders:
        if order["side"] != "BUY":
            continue
        day, symbol = order["signal_date"], order["symbol"]
        tag = industries.pop((day, symbol), None)
        sale = sales.pop((day, symbol), None)
        if (not tag or not tag["industry"] or not tag["update_date"] or tag["update_date"] > day
                or day not in market or order["year"] != day[:4]):
            raise ValueError(f"{day} {symbol} 缺少当日市场或有效行业记录")
        entry = order["trade_date"] if order["status"] == "filled" else ""
        if sale and (not entry or entry != sale["entry_date"]):
            raise ValueError(f"{day} {symbol} 平仓未匹配到原始买入")
        records.append(dict(
            year=order["year"], signal_date=day, symbol=symbol, name=order["name"], status=order["status"],
            industry=tag["industry"], update_date=tag["update_date"], **market[day], entry_date=entry,
            exit_date=sale["exit_date"] if sale else "", net_pnl=sale["net_pnl"] if sale else "",
            net_return=sale["net_return"] if sale else "",
        ))
    if industries or sales:
        raise ValueError("存在未使用的行业记录或未匹配的平仓")
    return records


def _mean(rows, field):
    return sum(Decimal(row[field]) for row in rows) / len(rows) if rows else None


def _results(records):
    done = [r for r in records if r["exit_date"]]
    return dict(signals=len(records), buys=sum(bool(r["entry_date"]) for r in records), closed=len(done),
                wins=sum(Decimal(r["net_pnl"]) > 0 for r in done),
                net_pnl=sum((Decimal(r["net_pnl"]) for r in done), Decimal("0.00")),
                mean_return=_mean(done, "net_return"))


def _period(year, days, records):
    """市场统计按日等权，组合已平仓统计按买单等权。分组依据全是信号当日。"""
    signal_dates = {r["signal_date"] for r in records}
    rising = {d for d, m in days.items() if m["index_return"] > 0}
    broad = {d for d, m in days.items() if m["breadth"] > Decimal("0.5")}
    cumulative = Decimal(1)
    for day in sorted(days):
        cumulative *= 1 + days[day]["index_return"]
    for scope, selected in [
        ("all", set(days)), ("signal_days", signal_dates),
        ("index_up", rising), ("index_other", set(days) - rising),
        ("advancers", broad), ("others", set(days) - broad),
    ]:
        group = [days[d] for d in sorted(selected)]
        trades = [r for r in records if r["signal_date"] in selected]
        yield dict(
            year=year, scope=scope, days=len(group), index_return=cumulative - 1 if scope == "all" else None,
            index_mean=_mean(group, "index_return"),
            index_volatility=stdev(r["index_return"] for r in group) if len(group) > 1 else None,
            mean_breadth=_mean(group, "breadth"), mean_limit_up=_mean(group, "limit_up"),
            mean_limit_down=_mean(group, "limit_down"), **_results(trades),
        )


def build_context(inputs: Path, closed: list[dict], orders: list[dict]) -> dict[str, list[dict]]:
    """输入仅含反攻领先原版的 #31 字符串行。行业股票数按成交买入去重。"""
    market = _market(_read(inputs, "market33.csv"))
    linked = _link(market, _read(inputs, "industry33.csv"), closed, orders)
    summaries, industries = [], []
    for year in sorted({day[:4] for day in market}):
        days = {day: m for day, m in market.items() if day[:4] == year}
        records = [r for r in linked if r["year"] == year]
        summaries.extend(_period(year, days, records))
        groups = defaultdict(list)
        for row in records:
            groups[row["industry"]].append(row)
        for kind in sorted(groups, key=lambda k: (-len(groups[k]), k)):
            group = groups[kind]
            bought = {r["symbol"] for r in group if r["entry_date"]}
            industries.append(dict(year=year, industry=kind, stocks=len(bought), **_results(group)))
    return {"market_context": summaries, "industries": industries, "signal_context": linked}
