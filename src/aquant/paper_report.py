"""#47 只根据本次收盘前的账本与沪深 300 收盘值生成模拟日报。"""

from datetime import date
from decimal import Decimal
from html import escape

from aquant.config import round_money
from aquant.engine.ledger import ZERO
from aquant.engine.portfolio import PortfolioResult
from aquant.paper_engine import pending_orders
from aquant.payoff_study import open_positions
from aquant.rolling import CAPITAL
from aquant.strength_study import match_positions


def _positions(result, trades, names):
    # 沿用 #41 对分批卖出、送转与归属股息的成本分摊。match_positions 会补充持有期。
    holdings = [h.copy() for h in result.holdings]
    closed = match_positions(result.daily, holdings, trades, names)
    by_symbol = {h["symbol"]: h for h in holdings if h["date"] == result.daily[-1]["date"]}
    rows = []
    for p in open_positions(result.daily, holdings, trades, result.dividends):
        h = by_symbol[p["symbol"]]
        rows.append(dict(h, **p, cost_price=p["entry_cost_total"] / h["shares"]))
    realized = sum((t["net_pnl"] for t in closed), ZERO)
    outstanding = sum((p["net_pnl"] for p in rows), ZERO)
    latest = result.daily[-1]
    if (realized + outstanding != latest["equity"] - CAPITAL
            or sum((p["market_value"] for p in rows), ZERO) != latest["market_value"]
            or latest["cash"] + latest["receivable"] + latest["market_value"] != latest["equity"]):
        raise ValueError("当日持仓、平仓损益或现金与总权益不符。")
    return rows


def build_report(result: PortfolioResult, leaders, names: dict[str, str], index: dict[date, Decimal],
                 dry_run: bool, last_day: bool = False) -> tuple[dict, str]:
    """首日收盘定基。之前一日的指数收盘只用于首日单日涨跌。"""
    daily = result.daily
    if not daily:
        raise ValueError("无账户交易日，无法出具日报。")
    first, today = daily[0]["date"], daily[-1]["date"]
    prior = max((d for d in index if d < first), default=None)
    for d in [prior, *(r["date"] for r in daily)]:
        if d is None or d not in index or not index[d].is_finite() or index[d] <= 0:
            raise ValueError(f"沪深 300 指数收盘缺失或无效，{d or '首个信号日前一交易日'}。")
    previous = daily[-2]["date"] if len(daily) > 1 else prior
    previous_equity = daily[-2]["equity"] if len(daily) > 1 else CAPITAL
    equity = daily[-1]["equity"]
    trades = [o for o in result.orders if o["status"] == "filled"]
    holdings = _positions(result, trades, names)

    def named(rows):
        return [dict(r, name=names[r["symbol"]]) for r in rows]

    orders = named(pending_orders(result))
    for o in orders:
        if o["side"] == "BUY":
            o["budget"] = round_money(equity * o["target_weight"])
        if last_day:
            o.update(status="expired", detail="验证期结束，保留信号但不再执行")
    fills = named(t for t in trades if t["trade_date"] == today)
    unfilled = named(o for o in result.orders if o["trade_date"] == today
                     and o["status"] in ("squeezed", "rejected"))
    top = named(r for r in leaders if r["date"] == today and r["strategy"] == "strong_reclaim")
    data = dict(
        daily[-1], dry_run=dry_run, last_day=last_day, start_date=first,
        initial_cash=CAPITAL, daily_pnl=equity - previous_equity, daily_return=equity / previous_equity - 1,
        net_pnl=equity - CAPITAL, net_return=equity / CAPITAL - 1,
        max_drawdown=min(r["drawdown"] for r in daily),
        fees=sum((t["total_fee"] for t in fills), ZERO),
        total_fees=sum((t["total_fee"] for t in trades), ZERO),
        slippage=sum((t["slippage"] for t in fills), ZERO),
        total_slippage=sum((t["slippage"] for t in trades), ZERO),
        index_close=index[today], index_daily_return=index[today] / index[previous] - 1,
        index_return=index[today] / index[first] - 1,
        holdings=holdings, trades=fills, unfilled=unfilled, leaders=top,
        pending=[] if last_day else orders, expired=orders if last_day else [],
    )
    return data, _markdown(data)


def _safe(value):
    return escape(" ".join(str(value).split())).replace("|", r"\|").replace("[", r"\[")


def _stock(row):
    label = _safe(row['name'])
    return row['symbol'] if label == row['symbol'] else f"{row['symbol']} {label}"


def _side(order):
    return "买入" if order["side"] == "BUY" else "卖出"


def _markdown(r):
    mode = "干跑 · 不计入正式账本" if r["dry_run"] else "正式模拟 · 无实盘下单"
    lines = [
        f"# {r['date']} · E 名次预算模拟日报", "", f"**{mode}**", "",
        f"总权益 **{r['equity']:,.2f} 元**，今日盈亏 {r['daily_pnl']:+,.2f} 元，累计盈亏 {r['net_pnl']:+,.2f} 元。",
        f"现金 {r['cash']:,.2f} 元，股票市值 {r['market_value']:,.2f} 元，应收股息 {r['receivable']:,.2f} 元。", "",
        "|项目|当日涨跌|累计收益|", "|---|---:|---:|",
        f"|模拟账户|{r['daily_return']:+.2%}|{r['net_return']:+.2%}|",
        f"|沪深 300（{r['index_close']:,.2f} 点）|{r['index_daily_return']:+.2%}|{r['index_return']:+.2%}|",
        "", f"累计从 {r['start_date']} 收盘起算。当前回撤 {r['drawdown']:.2%}，最大回撤 {r['max_drawdown']:.2%}。",
        f"税费今日 {r['fees']:,.2f} 元，累计 {r['total_fees']:,.2f} 元。"
        f"滑点今日 {r['slippage']:,.2f} 元，累计 {r['total_slippage']:,.2f} 元，已计入成交价。", "",
        "## 收盘持仓", "",
    ]
    if r["holdings"]:
        lines += ["|股票|股数|每股成本|现价|市值|浮动盈亏|", "|---|---:|---:|---:|---:|---:|"]
        for h in r["holdings"]:
            flag = "（停牌估值）" if h["suspended"] else ""
            lines.append(f"|{_stock(h)}{flag}|{h['shares']}|{h['cost_price']:.4f}|{h['close']:.2f}|"
                         f"{h['market_value']:,.2f}|{h['net_pnl']:+,.2f}|")
        lines += ["", "金额单位为元。成本含买入费用，浮动盈亏含已归属股息，未扣未来卖出费用。"]
    else:
        lines.append("空仓。")

    lines += ["", "## 当日成交", ""]
    for t in r["trades"]:
        lines.append(f"- {_side(t)} {_stock(t)}，{t['quantity']} 股 × {t['fill_price']:.2f} 元，"
                     f"成交额 {t['amount']:,.2f} 元，税费 {t['total_fee']:,.2f} 元。")
    if not r["trades"]:
        lines.append("无成交。")
    for o in r["unfilled"]:
        lines.append(f"- 未成交 · {_side(o)} {_stock(o)}，{_safe(o['detail']).rstrip('。')}。")

    lines += ["", "## 次日待执行订单", ""]
    if r["last_day"]:
        lines.append("验证期结束，保留期末市值，不再执行新订单。")
        if r["expired"]:
            lines += ["", "### 到期信号", ""]
    elif not r["pending"]:
        lines.append("无待执行订单。")
    for o in r["pending"] + r["expired"]:
        action = ("重试卖出" if o["retry"] else "清仓") if o["side"] == "SELL" else (
            f"买入 · 全池第 {o['pool_rank']} 名 · 预算 {o['target_weight']:.0%}（{o['budget']:,.2f} 元）")
        lines.append(f"- {action} · {_stock(o)} · 信号日 {o['signal_date']} · {_safe(o['reason'])}")
    if r["leaders"]:
        lines += ["", "## 收盘全池前五", ""]
        for h in r["leaders"]:
            status = "满足反攻条件" if h["qualified"] else "未满足反攻条件"
            lines.append(f"{h['pool_rank']}. {_stock(h)} · {h['strength']:+.2%} · {status}")
    return "\n".join(lines) + "\n"
