"""用 #33 CSV 独立核对两期 81 格与去四笔重播，复算集中度和时段归因。仅依赖 Python 标准库。

以披露的有效池、分数、成交额名次、公司行为和订单为复算起点。原始日线、
有效股遗漏、未披露的价量和拒单行情仍须用冻结快照复跑。仅核对区块抽样的
参数、计数、分位数顺序和频率，自助法的随机路径本身须用试验程序重建。
"""

import csv
import hashlib
import io
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_HALF_UP
from fractions import Fraction
from itertools import product
from statistics import median, stdev
from pathlib import Path


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue33_reclaim"
INITIAL = D("1000000.00")
# 冻结 #11 的输入清单（去 BOM、统一 LF）和原交易日历（每日 ISO 日期加一个 LF）。
SAMPLES = {
    "2025": ("57abdcc6b941224b237fc650f101ef4e32b012f0bd006148dc96e7156e77bed6",
             "d430486d2ef8e0e61914bc4f65a528f5934276fd60fe1e359b6dc48122f42b77"),
    "2026": ("43bf25d4f7e55338d0755e548709995e7ece95ca730ad5ec1c355510656597b2",
             "663288a4be93855eca4a3ba948b6a97dde571ea774302425cf0129d909d2b8df"),
}
FILL_FIELDS = ("quantity fill_price amount commission transfer_fee stamp_tax total_fee "
               "cash_after position_after net_pnl net_return raw_open slippage entry_cost_total exit_proceeds_net dividend_income").split()


def require(ok, *context):
    if not ok:
        raise ValueError(" | ".join(map(str, context)))


def check(row, **expected):
    for field, ref in expected.items():
        value = row[field]
        if isinstance(ref, (int, D)):
            # 比例可能因除法与减法次序在 Decimal 末位不同；金额、数量一律精确比较。
            ok = D(value) == ref
            if field in {"net_return", "turnover", "avg_hold", "gross_return", "fee_share", "cost_share",
                         "gross_rate", "mean_gross_rate", "expect_return", "without_return",
                         "payoff_ratio", "breakeven_win_rate", "index_return", "index_volatility", "mean_return",
                         "contribution"}:
                ok = ok or abs(D(value) - ref) < D("1e-22")
        else:
            ok = value == ref
        require(ok, row.get("year", ""), row.get("scenario", row.get("strategy", "全池")), row.get("date") or row.get("trade_date") or row.get("ex_date", ""),
                row.get("symbol", ""), field, f"报表 {value!r}，重算 {ref}")


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        header = reader.fieldnames
        require(header and len(header) == len(set(header)), path, "表头缺失或重复")
        for row in reader:
            require(None not in row and None not in row.values(), path, reader.line_num, "列数错误")
            yield row


def group(records, *fields):
    result = defaultdict(list)
    for row in records:
        result[tuple(row[k] for k in fields)].append(row)
    return result


def money(x):
    return x.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def fees(amount, selling):
    # 固定样本仅覆盖 2025、2026 年，按分项四舍五入后相加。
    commission = max(D(5), money(amount * D("0.0003")))
    transfer = money(amount * D("0.00001"))
    stamp = money(amount * D("0.0005")) if selling else D(0)
    return commission, transfer, stamp


def size(cash, equity, price, slots):
    # 限制买入本金，双边费用另计。只在现金容纳不了买方费用时逐手缩量。
    lots = int(min(cash, money(equity / slots)) // (100 * price))
    while lots > 0:
        amount = 100 * lots * price
        if amount + sum(fees(amount, False)) <= cash:
            break
        lots -= 1
    return lots * 100


RULE = "strong_reclaim"
BASE = "r5_d3_l3_p5"
PARAMS = ("top", "days_limit", "loss_pct", "profit_pct")
GRID = {f"r{t}_d{d}_l{l}_p{p}": (t, d, l, p)
        for t, d, l, p in product((3, 5, 7), (2, 3, 4), (2, 3, 4), (4, 5, 6))}
SCENARIOS = {**GRID, "drop4": GRID[BASE]}
SCORING = ("strength", "pool_rank", "pool_size", "up5")

INPUT_HASH = {
    "portfolio21": "7932a2b1a2f3b995c90b98c562b060baa726963711999341564e75c687182b52",
    "market33": "4923e1e095a8645ece9c1274f987d30da1b5362b4a889d7f8891970aed5a1d99",
    "industry33": "de735d74d6157be94293ee91045747c0f8895584866888c152d46a2b7e9000af",
    "strength31": "db2cd424c322414aed82c1f1abe92a2aa4901f046477b742795ea560391753b4",
}
# #31 固定提交 1063f08 的两组原表（不含本轮新列，统一 UTF-8 无 BOM、LF）。
REFERENCE = {
    "summary": "0444d006ac852601bdc294a1e9b1847e75889c92ab9d1d3f9bbec43dd732eebf",
    "daily": "6a230989455f2e255358ec30176aba4eaa084629db6e1e841d9a519fdecec8d9",
    "orders": "8869d6d8a5f432d216445f54e19564c6bbedd0e3f3816167566783e63ada0979",
    "trades": "381c3bad3f6818a63b968e1af8325cb294629c064e57f0e3fa0eb067c14df7db",
    "squeezed": "9a021c8a1ac898df0a4278f8edd8bf1e41bd0d0fd9601e91a6204d7e976bfc2e",
    "holdings": "bd5e28fcabc10e00b8ca09cf396824f37938878d440fe04fd2e6f3133d180f14",
    "dividends": "0f57ac6796eb10cf7481fc2d7afe932b4fb4f8d24cdabdf562cef1b4a5e394eb",
    "closed": "096181f70ff3e456c7045a342ba09bb12b5991fd6b245a793d227132aa558f10",
    "monthly": "23089c7f41b00ff0a6f4afd0bdb4c4aa7c2600d79db885d92f8d852a49009474",
}
BENCHMARK = "9d4651fabc2fa85bc00c31ad7e95828d2e4329a0ce603388ddf6da9b0f42385d"
RANKS = "9189c63908ac002dcd0f38efacf5c908d2e14d66251b033a96ed1633fcb01ce9"
EVIDENCE = ("exit_type close_t c1 c2 ma5 ma20 prev_ma5 prev_ma20 prev_amount high20 avg_amount "
            "valid_window entry_aligned held_at_signal").split()


def rotation_rule(order, params):
    """独立判定买入门槛和卖出优先级。原始窗口是否遗漏仍需对照冻结行情。"""
    c, yesterday, ma5 = (D(order[k]) for k in ("close_t", "c1", "ma5"))
    amount = D(order["signal_amount"])
    require(c > 0 and yesterday > 0 and ma5 > 0, order, "价格非正")
    if order["side"] == "BUY":
        check(order, trigger=RULE, held_at_signal=0,
              exit_type="", entry_aligned="")
        require(order["valid_window"] in ("1", "True"), order, "窗口无效")
        before, ma20, p5, p20, prev, high, avg = (
            D(order[k]) for k in ("c2", "ma20", "prev_ma5", "prev_ma20", "prev_amount", "high20", "avg_amount")
        )
        require(min(amount, before, ma20, p5, p20, prev, high, avg) > 0 and high >= max(yesterday, before),
                order, "价量窗口不符")
        require(yesterday <= D("0.97") * before and c > before and amount > prev, order, "放量收复不符")
        return
    _, days_limit, loss, profit = params
    entry, held = D(order["entry_aligned"]), int(order["held_at_signal"])
    require(entry > 0 and 1 <= held <= days_limit, order, "退出时点不符")
    if 100 * c <= (100 - loss) * entry:
        why = "stop"
    elif 100 * c >= (100 + profit) * entry:
        why = "take"
    elif c < yesterday and c < ma5:
        why = "weak"
    else:
        require(held == days_limit, order, "未到期且未触发退出")
        why = "timeout"
    check(order, exit_type=why, trigger="exit")


def audit_orders(orders, days, pool, scenario):
    """按发出日复算候选顺序，按实际尝试日检查先卖后买和退出重试。"""
    attempts = group(orders, "trade_date")
    require(orders == [o for d in [*days, ""] for o in attempts.get((d,), [])], scenario, "尝试日顺序错误")
    by_signal = group(orders, "signal_date", "symbol")
    for (signal, symbol), events in by_signal.items():
        require(signal in days and symbol in pool, signal, symbol, "交易日或股票池外信号")
        i = days.index(signal)
        require(i >= 20, signal, symbol, "未满 21 个交易日")
        first = events[0]
        side = first["side"]
        require(side in ("BUY", "SELL"), first)
        rotation_rule(first, SCENARIOS[scenario])
        if side == "BUY":
            require(len(events) == 1, first)
        else:
            check(first, trigger="exit", rank="", **dict.fromkeys(SCORING, ""))
        for j, e in enumerate(events):
            check(e, side=side, name=pool[symbol], signal_amount=first["signal_amount"], trigger=first["trigger"],
                  **{k: first[k] for k in (*EVIDENCE, *SCORING)},
                  rank=first["rank"], reason=first["reason"])
            require(D(e["signal_amount"]) >= 0, e)
            if i == len(days) - 1:
                require(j == 0, e)
                check(e, trade_date="", status="end")
            else:
                check(e, trade_date=days[i + j + 1])
                require(e["status"] in ("rejected", "filled", "squeezed"), e)
            if e["status"] != "filled":
                check(e, **dict.fromkeys(FILL_FIELDS, ""))
            if j:
                require(events[j - 1]["status"] in ("filled", "rejected"), e)
                require(events[j - 1]["position_after"] != "0", e, "已清仓仍重试")
        last = events[-1]
        if side == "SELL" and last["trade_date"] and last["trade_date"] != days[-1]:
            check(last, status="filled", position_after=0)
    for (day,), events in attempts.items():
        buys = [e for e in events if e["side"] == "BUY"]
        ranked = sorted(buys, key=lambda e: int(e["pool_rank"]))
        for rank, e in enumerate(ranked, 1):
            check(e, rank=rank)
        sells = sorted((e for e in events if e["side"] == "SELL"), key=lambda e: e["symbol"])
        require(events == sells + ranked, day, "不是先按代码卖出再按名次买入")
        require(len(events) == len({e["symbol"] for e in events}), day, "同票同日重复委托")
    return attempts


@dataclass
class Lot:
    acquired: str
    unlock: str
    shares: int
    cost: D
    income: D = D(0)


def schedule(events, days):
    """非开市日生效的事件在下一开市日处理，同一笔股息只入现金一次。"""
    actions, payments = defaultdict(list), Counter()
    for e in events:
        date = next(d for d in days if d >= e["ex_date"])
        require(e["record_date"] < e["ex_date"], e)
        actions[date].append(e)
        gross = D(e["gross_cash_amount"])
        settled = ""
        if gross:
            require(e["pay_date"] >= e["ex_date"], e)
            settled = next((d for d in days if d >= e["pay_date"]), "")
            if settled:
                payments[settled] += gross
        check(e, settled_date=settled)
    return actions, payments


def entitle(e, book, history):
    symbol = e["symbol"]
    shares = history[e["record_date"]][symbol]
    ratio = D(e["bonus_ratio"])
    gross = money(shares * D(e["cash_div_per_share"]))
    bonus = int(shares * ratio)
    require(shares > 0 and ratio >= 0 and gross >= 0 and (gross or bonus), e)
    check(e, shares_entitled=shares, gross_cash_amount=gross, bonus_shares=bonus)
    # 按登记日的老股分配股息，最后一批吸收舍入尾差。送转只转移成本和股息归属。
    eligible = [lot for lot in book.get(symbol, []) if lot.acquired <= e["record_date"]]
    remaining, cost, income = gross, D(0), D(0)
    total = sum(lot.shares for lot in eligible)
    for i, lot in enumerate(eligible):
        part = remaining if i == len(eligible) - 1 else money(gross * lot.shares / total)
        lot.income += part
        remaining -= part
        if bonus:
            keep_cost = money(lot.cost / (1 + ratio))
            keep_income = money(lot.income / (1 + ratio))
            cost += lot.cost - keep_cost
            income += lot.income - keep_income
            lot.cost, lot.income = keep_cost, keep_income
    if bonus:
        require(e["share_listing_date"] >= e["ex_date"], e)
        book.setdefault(symbol, []).append(Lot(e["ex_date"], e["share_listing_date"], bonus, cost, income))
    return gross


def execute(order, book, cash, equity, tomorrow, slots):
    symbol, day = order["symbol"], order["trade_date"]
    sell = order["side"] == "SELL"
    require((symbol in book) == sell, order, "空仓卖出或重复建仓")
    if not sell and len(book) == slots:
        check(order, status="squeezed")
        return cash
    if order["status"] == "rejected":
        reason = order["detail"].split(" · ")[0]
        allowed = ("SUSPENDED", "INVALID_OPEN_PRICE", "LIMIT_DOWN_OPEN", "T_PLUS_1_LOCKED") if sell else (
            "SUSPENDED", "INVALID_OPEN_PRICE", "LIMIT_UP_OPEN", "INSUFFICIENT_CASH")
        require(reason in allowed, order, "拒单原因与方向不符")
        if sell:
            locked = all(lot.unlock > day for lot in book[symbol])
            require(locked == (reason == "T_PLUS_1_LOCKED"), order, "拒单与可卖数量不符")
        return cash
    check(order, status="filled")
    price = D(order["fill_price"])
    require(price > 0 and price == money(price), order, "成交价异常")
    if sell:
        sold = [lot for lot in book[symbol] if lot.unlock <= day]
        quantity = sum(lot.shares for lot in sold)
    else:
        quantity = size(cash, equity, price, slots)
    require(quantity > 0, order, "无可成交股数")
    raw = D(order["raw_open"])
    delta = (raw - price) if sell else (price - raw)
    require(raw > 0 and D(0) <= delta <= D("0.01"), order, "开盘或滑点异常")
    check(order, slippage=quantity * delta)
    amount = price * quantity
    commission, transfer, stamp = fees(amount, sell)
    fee = commission + transfer + stamp
    cash += (amount if sell else -amount) - fee
    require(cash >= 0, order, "现金透支")
    if sell:
        cost = sum(lot.cost for lot in sold)
        pnl = amount - fee - cost + sum(lot.income for lot in sold)
        check(order, net_pnl=pnl, net_return=pnl / cost if cost else D(0),
              entry_cost_total=cost, dividend_income=sum(lot.income for lot in sold), exit_proceeds_net=amount - fee)
        book[symbol] = [lot for lot in book[symbol] if lot.unlock > day]
        if not book[symbol]:
            del book[symbol]
    else:
        check(order, net_pnl="", net_return="", entry_cost_total="", dividend_income="", exit_proceeds_net="")
        book[symbol] = [Lot(day, tomorrow, quantity, amount + fee)]
    check(order, quantity=quantity, amount=amount, commission=commission, transfer_fee=transfer,
          stamp_tax=stamp, total_fee=fee, cash_after=cash,
          position_after=sum(lot.shares for lot in book.get(symbol, [])))
    return cash


def mark(day, book, holdings, slots):
    require(len(book) == len(holdings) <= slots, day, "持仓数量异常")
    by_symbol = {h["symbol"]: h for h in holdings}
    require(by_symbol.keys() == book.keys(), day, "日末持仓代码不符")
    positions = {}
    value = D(0)
    for symbol, lots in book.items():
        row = by_symbol[symbol]
        shares = sum(lot.shares for lot in lots)
        sellable = sum(lot.shares for lot in lots if lot.unlock <= day)
        close = D(row["close"])
        require(shares > 0 and close > 0, row)
        market = money(close * shares)
        check(row, shares=shares, sellable=sellable, market_value=market)
        positions[symbol] = shares
        value += market
    return value, positions


def audit_holds(days, orders, holdings, closed, dividends, pool, params, ranks):
    """按实际买入重建持有时钟。送转股分批退出时，直到余股归零才释放名额。"""
    index = {day: i for i, day in enumerate(days)}
    _, limit, loss, profit = params
    inventory, residual = {}, {}
    by_day = group(orders, "trade_date")
    marks = group(holdings, "date")
    signals = {(o["signal_date"], o["symbol"]): o for o in orders if o["side"] == "SELL"}
    actions = group(dividends, "symbol")
    periods = []
    for i, day in enumerate(days):
        for order in by_day[day,]:
            if order["status"] != "filled":
                continue
            code = order["symbol"]
            if order["side"] == "BUY":
                inventory[code] = order
                residual[code] = (D(order["amount"]) + D(order["total_fee"]),
                                  D(order["total_fee"]), D(order["slippage"]))
                continue
            buy = inventory[code]
            signal = order["signal_date"]
            elapsed, delay = i - index[buy["trade_date"]], i - index[signal] - 1
            require(elapsed > delay >= 0, order, "T+1 或延迟错误")
            require(elapsed == int(order["held_at_signal"]) + delay, order, "持仓与重试计日不符")
            row = closed[len(periods)]
            check(row, symbol=code, name=pool[code], entry_signal=buy["signal_date"],
                  entry_date=buy["trade_date"], entry_rank=buy["rank"], entry_price=buy["fill_price"],
                  entry_quantity=buy["quantity"], entry_reason=buy["reason"], exit_signal=signal, exit_date=day,
                  exit_price=order["fill_price"], exit_reason=order["reason"], hold_days=elapsed, delay_days=delay,
                  **{k: order[k] for k in ("quantity", "exit_type", "entry_cost_total", "exit_proceeds_net",
                                          "dividend_income", "net_pnl", "net_return")})
            # 送转导致拆单时，按卖出批次的入场成本分摊买方费用和滑点。末次吸收尾差。
            basis, commission, slip = residual[code]
            cost = D(order["entry_cost_total"])
            require(0 < cost <= basis and (cost == basis) == (order["position_after"] == "0"), row, "归属成本不符")
            fee_paid = commission if cost == basis else money(commission * cost / basis)
            slip_paid = slip if cost == basis else money(slip * cost / basis)
            residual[code] = (basis - cost, commission - fee_paid, slip - slip_paid)
            fees_total = fee_paid + D(order["total_fee"])
            slippage = slip_paid + D(order["slippage"])
            check(row, **{k: buy[k] for k in SCORING}, fees=fees_total, slippage=slippage,
                  cost_rate=(fees_total + slippage) / cost,
                  gross_rate=(D(order["net_pnl"]) + fees_total + slippage) / cost)
            periods.append(elapsed)
            if order["position_after"] == "0":
                del inventory[code]
        for row in marks[day,]:
            symbol = row["symbol"]
            buy = inventory[symbol]
            start = buy["trade_date"]
            held = i - index[start] + 1
            check(row, name=pool[symbol], entry_date=start, hold_days=held)
            order = signals.get((day, symbol))
            if order:
                check(order, held_at_signal=held, close_t=D(row["close"]))
                if not any(start < a["ex_date"] <= day for a in actions[symbol,]):
                    require(abs(D(order["entry_aligned"]) - D(buy["fill_price"])) < D("1e-20"),
                            order, "未跨除权的可比买入价与实付不符")
            if any((d, symbol) in signals for d in days[index[start]:i + 1]):
                continue
            # 每个尚未发出退出意图的收盘均应未到期，且不满足可独立还原的退出条件。
            require(held < limit, row, "到期却未提交退出")
            if not any(start < a["ex_date"] <= day for a in actions[symbol,]):
                entry, close = D(buy["fill_price"]), D(row["close"])
                require(entry * (100 - loss) < close * 100 < entry * (100 + profit), row, "遗漏止损或止盈")
            window = [ranks.get((d, symbol)) for d in days[i - 3:i + 1]]
            if all(window) and D(window[-1]["score_reclaim"]) < 0:
                # 用当日收盘为单位，以四个相邻比值复原 MA5。保留因子换算的末位容差。
                relative, total = D(1), D(1)
                for item in reversed(window):
                    relative /= 1 + D(item["score_reclaim"])
                    total += relative
                require(total <= D("5.00000000000000000001"), row, "遗漏走弱退出")
    require(len(periods) == len(closed), "平仓记录数量不符")
    return periods


def period_totals(daily, trades, initial):
    end = D(daily[-1]["equity"])
    buy = [t for t in trades if t["side"] == "BUY"]
    amount = sum((D(t["amount"]) for t in trades), D(0))
    avg_equity = sum(D(d["equity"]) for d in daily) / len(daily)
    return dict(buys=len(buy), sells=len(trades) - len(buy), unique_buys=len({t["symbol"] for t in buy}),
                fees=sum(D(t["total_fee"]) for t in trades), slippage=sum(D(t["slippage"]) for t in trades),
                turnover=amount / 2 / avg_equity, net_pnl=end - initial,
                net_return=(end - initial) / initial, end_equity=end)


def audit_totals(summary, daily, monthly, trades, periods, symbols):
    by_month = defaultdict(list)
    for d in daily:
        by_month[d["date"][:7]].append(d)
    grouped = defaultdict(list)
    for t in trades:
        grouped[t["trade_date"][:7]].append(t)
    require([r["month"] for r in monthly] == list(by_month), "月份不全或错序")
    initial = INITIAL
    for row in monthly:
        month = row["month"]
        expected = period_totals(by_month[month], grouped[month], initial)
        check(row, **expected)
        initial = expected["end_equity"]
    totals = period_totals(daily, trades, INITIAL)
    charge = totals["fees"] + totals["slippage"]
    gross = totals["net_pnl"] + charge
    check(summary, **totals, **{key: sum(D(t[key]) for t in trades)
                                for key in ("commission", "transfer_fee", "stamp_tax")},
          buy_amount=sum(D(t["amount"]) for t in trades if t["side"] == "BUY"),
          sell_amount=sum(D(t["amount"]) for t in trades if t["side"] == "SELL"),
          gross_pnl=gross, gross_return=gross / INITIAL, costs=charge, cost_ratio=charge / INITIAL,
          fee_share=totals["fees"] / gross if gross > 0 else "", cost_share=charge / gross if gross > 0 else "",
          avg_hold=D(sum(periods)) / len(periods) if periods else "",
          median_hold=D(median(periods)) if periods else "", max_hold=max(periods, default=""),
          overnight=periods.count(1), overdue=sum(t > int(summary['days_limit']) for t in periods),
          scan_days=len(daily), scanned=len(daily) * symbols)


def audit(summary, daily, holdings, orders, trades, squeezed, dividends, monthly, closed, pool, calendar, ranks):
    year, scenario = summary["year"], summary["scenario"]
    slots = 5
    days = [r["date"] for r in daily]
    digest = hashlib.sha256("".join(d + "\n" for d in days).encode()).hexdigest()
    require(digest == calendar, year, scenario, "交易日历不符")
    require(trades == [o for o in orders if o["status"] == "filled"], year, scenario, "成交明细不符")
    require(squeezed == [o for o in orders if o["status"] == "squeezed"], year, scenario, "挤出明细不符")
    attempts = audit_orders(orders, days, pool, scenario)
    marks = group(holdings, "date")
    actions, payments = schedule(dividends, days)
    cash = equity = peak = INITIAL
    receivable = realized = max_dd = usage_sum = D(0)
    book, history = {}, {}
    position_sum = 0
    for i, row in enumerate(daily):
        day = days[i]
        # 最后一天买入的股份在本期内不可卖。
        tomorrow = days[i + 1] if i + 1 < len(days) else "9999-12-31"
        entitled = sum((entitle(e, book, history) for e in actions[day]), D(0))
        paid = payments[day]
        cash += paid
        receivable += entitled - paid
        require(receivable >= 0, day, "派息超过应收")
        count = Counter()
        for order in attempts.pop((day,), []):
            held = order["symbol"] in history[order["signal_date"]]
            require(held == (order["side"] == "SELL"), order, "信号日持仓不符")
            cash = execute(order, book, cash, equity, tomorrow, slots)
            count[order["side"], order["status"]] += 1
            if order["net_pnl"]:
                realized += D(order["net_pnl"])
        market, history[day] = mark(day, book, marks.pop((day,), []), slots)
        equity = cash + receivable + market
        # 用累计已平仓损益与剩余批次的含息浮盈再独立核对权益。
        floating = market + sum(lot.income - lot.cost for lots in book.values() for lot in lots)
        require(equity == INITIAL + realized + floating, day, scenario, "损益和权益变动不符")
        peak = max(peak, equity)
        dd, usage = equity / peak - 1, market / equity
        max_dd = min(max_dd, dd)
        usage_sum += usage
        position_sum += len(book)
        check(row, cash=cash, receivable=receivable, market_value=market, equity=equity, nav=equity / INITIAL,
              drawdown=dd, positions=len(book), usage=usage, paid=paid, entitled=entitled,
              buys=count["BUY", "filled"], sells=count["SELL", "filled"], squeezed=count["BUY", "squeezed"])
    for order in attempts.pop(("",), []):
        require((order["symbol"] in book) == (order["side"] == "SELL"), order, "期末信号与持仓不符")
    require(not marks and not attempts, year, scenario, "发现游离持仓或委托")
    pnls = [D(o["net_pnl"]) for o in trades if o["side"] == "SELL"]
    returns = [D(o["net_return"]) for o in trades if o["side"] == "SELL"]
    wins, n = sum(p > 0 for p in pnls), len(pnls)
    counts = Counter((o["side"], o["status"]) for o in orders)
    check(summary, symbols=len(pool), days=len(days), initial_cash=INITIAL, end_equity=equity,
          net_return=equity / INITIAL - 1, max_drawdown=max_dd,
          win_rate=D(wins) / n if n else "", wins=wins, closed=n, trades=len(trades),
          buys=len(trades) - n, sells=n, fees=sum(D(t["total_fee"]) for t in trades),
          avg_positions=D(position_sum) / len(days), avg_usage=usage_sum / len(days),
          best_pnl=max(pnls, default=""), worst_pnl=min(pnls, default=""),
          best_return=max(returns, default=""), worst_return=min(returns, default=""),
          buy_signals=sum(o["side"] == "BUY" for o in orders), squeezed=len(squeezed),
          rejected_buys=counts["BUY", "rejected"], rejected_sells=counts["SELL", "rejected"],
          end_buys=counts["BUY", "end"], end_sells=counts["SELL", "end"], end_positions=len(book))
    periods = audit_holds(days, orders, holdings, closed, dividends, pool, SCENARIOS[scenario], ranks)
    valid = [r for r in daily if int(r["pool_size"]) > 0]
    empty = sum(int(r["positions"]) == 0 for r in daily)
    idle = sum(int(r["positions"]) == 0 for r in valid)
    check(summary, slots=slots, weight=D(1) / slots, valid_days=len(valid), empty_days=empty,
          empty_ratio=D(empty) / len(days), empty_valid_days=idle, empty_valid_ratio=D(idle) / len(valid) if valid else "",
          expect_pnl=sum(pnls) / n if n else "", expect_return=sum(returns) / n if n else "",
          mean_cost_rate=sum(D(r["cost_rate"]) for r in closed) / n if n else "",
          mean_gross_rate=sum(D(r["gross_rate"]) for r in closed) / n if n else "")
    audit_totals(summary, daily, monthly, trades, periods, len(pool))
    return equity, Fraction(wins, n) if n else None


def historical_checks(folder):
    """不只核对原点收益。将整组原点逐笔等投影回 #31，防止重放变更。"""
    for source, expected in INPUT_HASH.items():
        path = folder / "inputs" / f"{source}.csv"
        require(hashlib.sha256(path.read_text(encoding="utf-8-sig").encode()).hexdigest() == expected,
                path, "冻结来源已更改")
    for key, expected in (("ranks", RANKS), ("benchmark", BENCHMARK)):
        data = (folder / f"{key}.csv").read_text(encoding="utf-8-sig").encode()
        require(hashlib.sha256(data).hexdigest() == expected, key, "全池数据或 #21 基准曲线有变动")
    for key, expected in REFERENCE.items():
        with (folder / f"{key}.csv").open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            columns = [k for k in reader.fieldnames if k not in (*PARAMS, "scenario", "beats_return", "beats_win")]
            data = io.StringIO(newline="")
            writer = csv.DictWriter(data, columns, extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            writer.writerows(r for r in reader if r["scenario"] == BASE)
            require(hashlib.sha256(data.getvalue().encode()).hexdigest() == expected, key, "原点与 #31 不同")


def unique(records, *keys):
    index = {}
    for r in records:
        key = tuple(r[k] for k in keys)
        require(key not in index, key, "重复记录")
        index[key] = r
    return index


def audit_panel(year, pool, days, panels, leaders):
    """所有格共用同一全池，先检查前七的名次，再重算形态。"""
    ranks = unique(panels, "date", "symbol")
    candidates = unique(leaders, "date", "symbol")
    by_day = group(panels, "date")
    require(set(by_day) == {(d,) for d in days[20:]}, year, "有效池缺日或预热不足")
    qualified = {}
    for index, day in enumerate(days[20:], 20):
        stocks = by_day[day,]
        place = 1
        for rank, count in sorted(Counter(int(r["amount_rank"]) for r in stocks).items()):
            require(rank == place, day, "成交额并列名次不符")
            place += count
        ordered = sorted(stocks, key=lambda r: (-D(r["score_reclaim"]), int(r["amount_rank"]), r["symbol"]))
        for place, row in enumerate(ordered, 1):
            symbol = row["symbol"]
            require(symbol in pool and D(row["score_reclaim"]) > -1, row, "不属于有效股票池")
            check(row, rank_reclaim=place)
            if place > 7:
                continue
            key = day, symbol
            item = candidates.pop(key)
            price, prev, before, high, five = (D(item[k]) for k in ("close_t", "c1", "c2", "high20", "c5"))
            volume, last = D(item["signal_amount"]), D(item["prev_amount"])
            require(high >= max(before, prev, five) and min(price, prev, before, five, volume, last) > 0,
                    item, "前七价量不符")
            is_valid = prev * 100 <= before * 97 and price > before and volume > last
            check(row, score_reclaim=price / prev - 1)
            check(item, strategy=RULE, name=pool[symbol], pool_size=len(stocks), pool_rank=place,
                  strength=D(row["score_reclaim"]), qualified=int(is_valid))
            require(0 <= int(item["up5"]) <= 5, item)
            window = [ranks.get((d, symbol)) for d in days[index - 4:index + 1]]
            if window[-2]:
                require(abs(prev / before - 1 - D(window[-2]["score_reclaim"])) < D("1e-22"),
                        item, "昨日涨幅与前一日分数冲突")
            if all(window):
                check(item, up5=sum(D(r["score_reclaim"]) > 0 for r in window))
            if is_valid:
                qualified[key] = item
    require(not candidates, year, "多余的前七记录")
    return ranks, qualified, Counter(r["date"] for r in panels)


def audit_candidates(name, records, qualified, skip, sizes):
    cutoff = SCENARIOS[name][0]
    held = {(r["date"], r["symbol"]) for r in records["holdings"]}
    buys = unique((r for r in records["orders"] if r["side"] == "BUY"), "signal_date", "symbol")
    for row in records["daily"]:
        check(row, pool_size=sizes[row["date"]])
    for key, leader in qualified.items():
        if int(leader["pool_rank"]) > cutoff or key in held or (name == "drop4" and key in skip):
            continue
        require(key in buys, name, key, "缺少应提交的买单")
        check(buys.pop(key), **{k: leader[k] for k in (
            "signal_amount", "close_t", "c1", "c2", "prev_amount", "high20", "avg_amount", *SCORING
        )})
    require(not buys, name, "存在递补、重复建仓或漏屏蔽的买单", list(buys)[:3])


def compare_quotes(ranks, leaders, records):
    """相同日期和代码的收盘、开盘和同向成交不得因参数不同而改变。"""
    seen = {}

    def agree(field, key, value):
        require(seen.setdefault((field, key), value) == value, field, key, "账户间行情不一致")

    for r in leaders:
        key = r["date"], r["symbol"]
        agree("收盘", key, D(r["close_t"]))
        agree("成交额", key, D(r["signal_amount"]))
    for record in records.values():
        for h in record["holdings"]:
            key = h["date"], h["symbol"]
            agree("收盘", key, D(h["close"]))
            agree("停牌", key, h["suspended"])
        for o in record["orders"]:
            key = o["signal_date"], o["symbol"]
            agree("成交额", key, D(o["signal_amount"]))
            agree("指标", key, tuple(o[k] for k in EVIDENCE[1:-2]))
            agree("收盘", key, D(o["close_t"]))
            require((key in ranks) == (o["valid_window"] in ("1", "True")), key, "有效池与信号不符")
            if key in ranks:
                check(ranks[key], score_reclaim=D(o["close_t"]) / D(o["c1"]) - 1)
            if o["status"] == "filled":
                agree("开盘", (o["trade_date"], o["symbol"]), D(o["raw_open"]))
                agree(o["side"], (o["trade_date"], o["symbol"]), D(o["fill_price"]))
    amounts = defaultdict(dict)
    for key, row in ranks.items():
        amount = seen.get(("成交额", key))
        if amount is not None:
            rank = int(row["amount_rank"])
            require(amounts[key[0]].setdefault(rank, amount) == amount, key, "同名次成交额不一致")
    for day, observed in amounts.items():
        require([observed[i] for i in sorted(observed)] == sorted(set(observed.values()), reverse=True),
                day, "成交额名次与已披露金额冲突")


def total(rows, key):
    return sum((D(r[key]) for r in rows), D(0))


def audit_chance(year, original, winners, extra):
    """从原点每日权益和逐笔净利复算月份、季度、贡献和成本，核验抽样口径。"""
    daily, monthly, closed = (original[k] for k in ("daily", "monthly", "closed"))
    top = unique(extra["winners"], "profit_rank")
    for i, sale in enumerate(winners, 1):
        check(top.pop((str(i),)), **{k: v for k, v in sale.items() if k != "scenario"})
    require(not top, year, "多余的前四记录")
    pnls = [D(r["net_pnl"]) for r in closed]
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p < 0]
    profit, loss = sum(wins), sum(losses)
    win, lost = profit / len(wins), loss / len(losses)
    gross = sum(pnls) + total(closed, "fees") + total(closed, "slippage")
    net, top4 = D(daily[-1]["equity"]) - INITIAL, total(winners, "net_pnl")
    months = sorted(monthly, key=lambda r: -D(r["net_pnl"]))
    top2 = total(months[:2], "net_pnl")
    n = len(closed)
    concentration, = extra["concentration"]
    check(concentration, closed=n, wins=len(wins), losses=len(losses), flat=pnls.count(0),
          win_rate=D(len(wins)) / n, positive_pnl=profit, negative_pnl=loss, avg_win=win, avg_loss=lost,
          payoff_ratio=win / -lost, profit_factor=profit / -loss, breakeven_win_rate=-lost / (win - lost),
          expect_pnl=sum(pnls) / n, expect_return=total(closed, "net_return") / n, closed_fees=total(closed, "fees"),
          closed_slippage=total(closed, "slippage"), closed_gross_pnl=gross, closed_net_pnl=sum(pnls),
          open_net_pnl=net - sum(pnls), net_pnl=net, net_return=net / INITIAL,
          top4_pnl=top4, top4_positive_share=top4 / profit, top4_net_share=top4 / net if net > 0 else "",
          other_closed=n - 4, other_closed_pnl=sum(pnls) - top4, other_account_pnl=net - top4,
          other_expect_pnl=(sum(pnls) - top4) / (n - 4), best_month=months[0]["month"],
          positive_months=sum(D(m["net_pnl"]) > 0 for m in months),
          negative_months=sum(D(m["net_pnl"]) < 0 for m in months),
          flat_months=sum(D(m["net_pnl"]) == 0 for m in months),
          best_two_pnl=top2, best_two_net_share=top2 / net if net > 0 else "")

    periods = unique(extra["periods"], "frequency", "period")
    for frequency in ("month", "quarter"):
        groups = defaultdict(list)
        for row in daily:
            date = row["date"]
            period = date[:7] if frequency == "month" else f"{year}Q{1 + (int(date[5:7]) - 1) // 3}"
            groups[period].append(row)
        start = INITIAL
        for period, days in groups.items():
            first, last = days[0]["date"], days[-1]["date"]
            sales = [r for r in closed if first <= r["exit_date"] <= last]
            big = [r for r in sales if r in winners]
            fills = [r for r in original["trades"] if first <= r["trade_date"] <= last]
            end = D(days[-1]["equity"])
            check(periods.pop((frequency, period)), start_date=first, end_date=last, days=len(days),
                  start_equity=start, end_equity=end, net_pnl=end - start, net_return=end / start - 1,
                  fees=total(fills, "total_fee"), slippage=total(fills, "slippage"), buys=total(days, "buys"),
                  sells=len(sales), wins=sum(D(r["net_pnl"]) > 0 for r in sales), closed_net_pnl=total(sales, "net_pnl"),
                  top4_exits=len(big), top4_exit_pnl=total(big, "net_pnl"),
                  without_return=(1 + net / INITIAL) * (start / end) - 1)
            start = end
    require(not periods, year, "多余的月季记录")
    bootstrap = unique(extra["bootstrap"], "block")
    for size in (5, 10, 20):
        r = bootstrap.pop((str(size),))
        missing, hits = int(r["loss_count"]), int(r["null_hits"])
        require(0 <= missing <= 20000 and 0 <= hits <= 20000, r, "抽样计数越界")
        require(-1 < D(r["q025"]) <= D(r["q50"]) <= D(r["q975"]), r, "抽样分位数错误")
        check(r, days=len(daily) - 20, draws=20000, seed=33000000 + int(year) * 100 + size,
              net_return=net / INITIAL, loss_rate=D(missing) / 20000, null_p=D(hits + 1) / 20001)
    require(not bootstrap, year, "多余的抽样记录")


def audit_context(original, extra, market, tags):
    """按原点买入信号日连接冻结快照，检查日期、行业分布及按市场状态分组的收益。"""
    days = [r["date"] for r in original["daily"]]
    indices = {day: D(market[day,]["index_return"]) for day in days}
    breadth = {}
    index_nav = D(1)
    for day in days:
        r = market[day,]
        breadth[day] = D(r["up"]) / (D(r["up"]) + D(r["down"]))
        index_nav *= 1 + indices[day]
    linked = unique(extra["signal_context"], "signal_date", "symbol")
    buys = [r for r in original["orders"] if r["side"] == "BUY"]
    sales = unique(original["closed"], "entry_signal", "symbol")
    for b in buys:
        day, symbol = b["signal_date"], b["symbol"]
        tag = tags.pop((day, symbol))
        require(tag["update_date"] and tag["update_date"] <= day and tag["industry"], tag)
        sale = sales.pop((day, symbol), {})
        check(linked.pop((day, symbol)), name=b["name"], status=b["status"],
              industry=tag["industry"], update_date=tag["update_date"], index_return=indices[day],
              breadth=breadth[day], limit_up=market[day,]["limit_up"], limit_down=market[day,]["limit_down"],
              entry_date=b["trade_date"] if b["status"] == "filled" else "", exit_date=sale.get("exit_date", ""),
              net_pnl=sale.get("net_pnl", ""), net_return=sale.get("net_return", ""))
    require(not linked and not sales, "存在多余信号或未配对的平仓")

    def results(records):
        sold = [r for r in records if r["exit_date"]]
        return dict(signals=len(records), buys=sum(r["status"] == "filled" for r in records),
                    closed=len(sold), wins=sum(D(r["net_pnl"]) > 0 for r in sold), net_pnl=total(sold, "net_pnl"),
                    mean_return=total(sold, "net_return") / len(sold) if sold else "")

    detail = extra["signal_context"]
    industries = unique(extra["industries"], "industry")
    for key, entries in group(detail, "industry").items():
        stocks = {r["symbol"] for r in entries if r["status"] == "filled"}
        check(industries.pop(key), stocks=len(stocks), **results(entries))
    require(not industries, "行业分组多余")
    scopes = unique(extra["market_context"], "scope")
    flags = {r["signal_date"] for r in buys}
    filters = {
        "all": days, "signal_days": [d for d in days if d in flags],
        "index_up": [d for d in days if indices[d] > 0], "index_other": [d for d in days if indices[d] <= 0],
        "advancers": [d for d in days if breadth[d] > D("0.5")], "others": [d for d in days if breadth[d] <= D("0.5")],
    }
    for key, dates in filters.items():
        group_size = len(dates)
        entries = [r for r in detail if r["signal_date"] in dates]
        check(scopes.pop((key,)), days=group_size, index_return=index_nav - 1 if key == "all" else "",
              index_mean=sum(indices[d] for d in dates) / group_size,
              index_volatility=stdev(indices[d] for d in dates),
              mean_breadth=sum(breadth[d] for d in dates) / group_size,
              mean_limit_up=sum(D(market[d,]["limit_up"]) for d in dates) / group_size,
              mean_limit_down=sum(D(market[d,]["limit_down"]) for d in dates) / group_size, **results(entries))
    require(not scopes, "市场分组多余")
    for day in days:
        market.pop((day,))


def audit_attribution(folder):
    """以先换胜率和后换胜率两种顺序分别分解，取两次的均值。"""
    source = unique(rows(folder / "concentration.csv"), "year")
    before, after = (source[year,] for year in SAMPLES)
    require(before["flat"] == after["flat"] == "0", "存在保本单，不能沿用二分归因")
    terms = unique(rows(folder / "attribution.csv"), "component")
    contributions = []
    for field in ("win_rate", "avg_win", "avg_loss"):
        low, high = D(before[field]), D(after[field])
        slopes = []
        for row in (before, after):
            if field == "win_rate":
                slope = D(row["avg_win"]) - D(row["avg_loss"])
            elif field == "avg_win":
                slope = D(row["win_rate"])
            else:
                slope = 1 - D(row["win_rate"])
            slopes.append((high - low) * slope)
        contribution = sum(slopes) / 2
        check(terms.pop((field,)), value_2025=low, value_2026=high, contribution=contribution)
        contributions.append(contribution)
    improvement = D(after["expect_pnl"]) - D(before["expect_pnl"])
    require(not terms and abs(sum(contributions) - improvement) < D("1e-20"), "平仓期望差额不平")


def audit_grid(folder, scores):
    rows_by_name = unique(rows(folder / "grid.csv"), "scenario")
    passed = neighbors = 0
    for name, params in GRID.items():
        values = {}
        hits = 0
        for year in SAMPLES:
            r = scores[year, name]
            hits += int(r["beats_return"]) + int(r["beats_win"])
            values["net_" + year] = D(r["net_return"])
            values["win_" + year] = D(r["win_rate"])
        near = int(sum(a != b for a, b in zip(params, GRID[BASE])) == 1)
        check(rows_by_name.pop((name,)), **dict(zip(PARAMS, params)), adjacent=near, hits=hits,
              passed=int(hits == 4), **values)
        neighbors += near
        passed += hits == 4
    require(not rows_by_name and neighbors == 8, "网格含额外记录或八邻格不符")
    print(f"81 格及八邻格核对通过，四项均严格超过 #21 的有 {passed} 格。去四笔重播不计作候选。")


def verify(folder=DEFAULT):
    folder = Path(folder)
    historical_checks(folder)
    inputs = folder / "inputs"
    anchors = {r["year"]: r for r in rows(inputs / "portfolio21.csv") if r["strategy"] == "ma_anchor_break"}
    reference = {r["year"]: r for r in rows(inputs / "strength31.csv") if r["strategy"] == RULE}
    market = unique(rows(inputs / "market33.csv"), "date")
    tags = unique(rows(inputs / "industry33.csv"), "signal_date", "symbol")
    extras = {k: group(rows(folder / f"{k}.csv"), "year")
              for k in ("leaders", "ranks", "bootstrap", "winners", "periods", "concentration",
                        "industries", "signal_context", "market_context")}
    tables = {k: group(rows(folder / f"{k}.csv"), "year", "scenario") for k in REFERENCE}
    summaries = tables.pop("summary")
    scores = {}
    for year, (digest, calendar) in SAMPLES.items():
        path = inputs / f"{year}.csv"
        require(hashlib.sha256(path.read_text(encoding="utf-8-sig").encode()).hexdigest() == digest, year, "样本不符")
        pool = {r["code"]: r["name"] for r in rows(path) if r["status"] == "success"}
        extra = {k: groups.pop((year,)) for k, groups in extras.items()}
        records = {name: {k: groups.pop((year, name), []) for k, groups in tables.items()} for name in SCENARIOS}
        original = records[BASE]
        days = [r["date"] for r in original["daily"]]
        ranks, qualified, sizes = audit_panel(year, pool, days, extra["ranks"], extra["leaders"])
        compare_quotes(ranks, extra["leaders"], records)
        winners = sorted(original["closed"], key=lambda r: (-D(r["net_pnl"]), r["symbol"], r["entry_date"]))[:4]
        skip = {(r["entry_signal"], r["symbol"]) for r in winners}
        require(len(skip) == 4 and skip <= qualified.keys(), year, "去四笔所需信号不全")
        anchor = anchors[year]
        baseline = D(anchor["end_equity"]), Fraction(int(anchor["wins"]), int(anchor["closed"]))
        count = 0
        for name, params in SCENARIOS.items():
            key = year, name
            summary, = summaries.pop(key)
            rec = records[name]
            require(all(r["strategy"] == RULE for table in rec.values() for r in table), key, "出现其他策略")
            check(summary, strategy=RULE, **dict(zip(PARAMS, params)))
            if name == BASE:
                check(summary, **reference[year])
            audit_candidates(name, rec, qualified, skip, sizes)
            end, rate = audit(summary, **rec, pool=pool, calendar=calendar, ranks=ranks)
            check(summary, beats_return=int(end > baseline[0]), beats_win=int(rate is not None and rate > baseline[1]))
            scores[key] = summary
            count += len(rec["trades"])
        audit_chance(year, original, winners, extra)
        audit_context(original, extra, market, tags)
        print(f"{year} 年 {len(ranks):,} 条全池记录、前七判定、{len(records)} 个账户、{count:,} 笔成交"
              "及原点月季、集中度、市场和行业归因核对通过。")
    require(not any((market, tags, summaries, *extras.values(), *tables.values())), "存在其他年份或参数")
    audit_attribution(folder)
    audit_grid(folder, scores)


if __name__ == "__main__":
    verify(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
