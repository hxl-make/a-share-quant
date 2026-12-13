"""沿用 #31–#37 的组合汇总、成交配对、成本核算及全池名次导出。"""

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from statistics import median

from aquant.config import round_money
from aquant.payoff import ENTRY
from aquant.strength import BASE_PRICE, STRENGTH_FIELDS, STRONG

CASH = Decimal("1000000.00")
# 旧轮次回归测试使用的两个年度，#39 另有独立的单期裁决。
END = {2025: date(2025, 12, 31), 2026: date(2026, 11, 30)}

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


def summarize(result, symbols, trades, squeezed, capital=CASH):
    daily = result.daily
    counts = Counter((o["side"], o["status"]) for o in result.orders)
    closed = [t for t in trades if t["side"] == "SELL"]
    pnls = [t["net_pnl"] for t in closed]
    returns = [t["net_return"] for t in closed]
    wins = sum(p > 0 for p in pnls)
    final = daily[-1]
    return dict(
        symbols=symbols, days=len(daily), initial_cash=capital, end_equity=final["equity"],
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
    return (5, Decimal("0.20")) if ENTRY.get(strategy, strategy) in STRONG else (10, Decimal("0.10"))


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
                if order.get("trigger") == "add":
                    if symbol not in positions or "add_date" in positions[symbol]:
                        raise ValueError("只允许对现有首仓追加一次。")
                    positions[symbol].update(add_date=day, add_price=order["fill_price"],
                                             add_quantity=order["quantity"])
                    basis[symbol]["cost"] += order["amount"] + order["total_fee"]
                    for field in ("total_fee", "slippage"):
                        basis[symbol][field] += order[field]
                    continue
                if symbol in positions:
                    raise ValueError("重复开首仓。")
                positions[symbol] = dict(order)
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
                add_date=buy.get("add_date"), add_price=buy.get("add_price"), add_quantity=buy.get("add_quantity"),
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


def monthly_rows(daily, trades, capital=CASH):
    """按自然月对齐权益和实付成本，无交易的月份也保留。"""
    previous = capital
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
    capital = summary.get("initial_cash", CASH)
    net = summary["end_equity"] - capital
    gross = net + costs
    buys = [r for r in trades if r["side"] == "BUY"]
    return dict(**by_fee, net_pnl=net, gross_pnl=gross, gross_return=gross / capital,
                costs=costs, cost_ratio=costs / capital, fee_share=summary["fees"] / gross if gross > 0 else None,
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


def add_result(tables, year, strategy, result, names, capital=CASH):
    orders = result.orders
    for order in orders:
        order["name"] = names[order["symbol"]]
    trades = [o for o in orders if o["status"] == "filled"]
    squeezed = [o for o in orders if o["status"] == "squeezed"]
    closed = match_positions(result.daily, result.holdings, trades, names)
    if strategy in (*STRONG, 'rot_reclaim') and any(r["hold_days"] - r["delay_days"] > 3 for r in closed):
        raise ValueError("发现未按期发出退出意图的交易。")
    summary = summarize(result, len(names), trades, squeezed, capital)
    summary.update(metrics(summary, result.daily, trades, closed))
    summary.update(exposure(strategy, result.daily, closed))
    month = list(monthly_rows(result.daily, trades, capital))
    rows = dict(vars(result), trades=trades, squeezed=squeezed, closed=closed, monthly=month, summary=[summary])
    for key, group in rows.items():
        tables[key].extend(dict(year=year, strategy=strategy, **r) for r in group)
    return summary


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
