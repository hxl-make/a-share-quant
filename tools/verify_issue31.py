"""用 #31 CSV 独立重算全池名次、买入队列、十组账户和裁决。仅依赖 Python 标准库。

以披露的有效池、分数、成交额名次、公司行为和订单为复算起点。原始日线、
有效股遗漏、未披露的价量和拒单行情仍须用冻结快照复跑。
"""

import csv
import hashlib
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_HALF_UP
from fractions import Fraction
from statistics import median
from pathlib import Path


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue31_strength"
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
                         "gross_rate", "mean_gross_rate", "expect_return"}:
                ok = ok or abs(D(value) - ref) < D("1e-22")
        else:
            ok = value == ref
        require(ok, row["year"], row.get("strategy", "全池"), row.get("date") or row.get("trade_date") or row.get("ex_date", ""),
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


CONTROLS = ("ma_anchor_break", "rot_reclaim")
STRONG = {"strong_break": "high20", "strong_trend": "c5", "strong_reclaim": "c1"}
ROTATIONS = ("rot_reclaim", *STRONG)
SCORING = ("strength", "pool_rank", "pool_size", "up5")

INPUT_HASH = {
    "portfolio21": "7932a2b1a2f3b995c90b98c562b060baa726963711999341564e75c687182b52",
    "rotation29": "0205680f79acd9c3d0968f86733735ff27f9e491688f5de8e001b11baea30653",
    "prior29": "1a36c79e76d327e028683a72da896ee33e5e2a29a255e0abc00da00011cc4c59",
}
EVIDENCE = ("exit_type close_t c1 c2 ma5 ma20 prev_ma5 prev_ma20 prev_amount high20 avg_amount "
            "valid_window entry_aligned held_at_signal").split()


def rotation_rule(order):
    """独立判定买入门槛和卖出优先级。原始窗口是否遗漏仍需对照冻结行情。"""
    c, yesterday, ma5 = (D(order[k]) for k in ("close_t", "c1", "ma5"))
    amount = D(order["signal_amount"])
    require(c > 0 and yesterday > 0 and ma5 > 0, order, "价格非正")
    if order["side"] == "BUY":
        check(order, trigger=order["strategy"].removeprefix("rot_"), held_at_signal=0,
              exit_type="", entry_aligned="")
        require(order["valid_window"] in ("1", "True"), order, "窗口无效")
        before, ma20, p5, p20, prev, high, avg = (
            D(order[k]) for k in ("c2", "ma20", "prev_ma5", "prev_ma20", "prev_amount", "high20", "avg_amount")
        )
        require(min(amount, before, ma20, p5, p20, prev, high, avg) > 0 and high >= max(yesterday, before),
                order, "价量窗口不符")
        if order["strategy"] == "rot_reclaim":
            require(yesterday <= D("0.97") * before and c > before and amount > prev, order, "放量收复不符")
        # 三组强度订单与全部候选在 audit_ranks 一并检查。
        return
    entry, held = D(order["entry_aligned"]), int(order["held_at_signal"])
    require(entry > 0 and 1 <= held <= 3, order, "退出时点不符")
    if c <= D("0.97") * entry:
        why = "stop"
    elif c >= D("1.05") * entry:
        why = "take"
    elif c < yesterday and c < ma5:
        why = "weak"
    else:
        require(held == 3, order, "未到期且未触发退出")
        why = "timeout"
    check(order, exit_type=why, trigger="exit")


def audit_orders(orders, days, pool, strategy):
    """按发出日复算候选顺序，按实际尝试日检查先卖后买和退出重试。"""
    attempts = group(orders, "trade_date")
    require(orders == [o for d in [*days, ""] for o in attempts.get((d,), [])], strategy, "尝试日顺序错误")
    by_signal = group(orders, "signal_date", "symbol")
    for (signal, symbol), events in by_signal.items():
        require(signal in days and symbol in pool, signal, symbol, "交易日或股票池外信号")
        i = days.index(signal)
        require(i >= 20, signal, symbol, "未满 21 个交易日")
        first = events[0]
        side = first["side"]
        require(side in ("BUY", "SELL"), first)
        if strategy in ROTATIONS:
            rotation_rule(first)
        if strategy not in STRONG or side == "SELL":
            check(first, **dict.fromkeys(SCORING, ""))
        if side == "BUY":
            triggers = ("golden", "both", "extra")
            require(len(events) == 1 and (strategy in ROTATIONS or first["trigger"] in triggers), first)
        else:
            check(first, trigger="exit", rank="")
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
        if strategy in STRONG:
            ranked = sorted(buys, key=lambda e: int(e["pool_rank"]))
        else:
            ranked = sorted(buys, key=lambda e: (-D(e["signal_amount"]), e["symbol"]))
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


def audit_holds(days, orders, holdings, closed, dividends, pool, rotation):
    """按实际买入重建持有时钟。送转股分批退出时，直到余股归零才释放名额。"""
    index = {day: i for i, day in enumerate(days)}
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
            if rotation:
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
            if not rotation:
                continue
            order = signals.get((day, symbol))
            if order:
                check(order, held_at_signal=held, close_t=D(row["close"]))
                if not any(start < a["ex_date"] <= day for a in actions[symbol,]):
                    require(abs(D(order["entry_aligned"]) - D(buy["fill_price"])) < D("1e-20"),
                            order, "未跨除权的可比买入价与实付不符")
            # 期限过后，每日须有早先卖出意图正在重试。包括本期最后一个收盘。
            if held >= 3:
                deadline = index[start] + 2
                require(any((d, symbol) in signals for d in days[index[start]:deadline + 1]),
                        row, "最晚第 3 日没有退出意图")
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
          overnight=periods.count(1), overdue=sum(t > 3 for t in periods),
          scan_days=len(daily), scanned=len(daily) * symbols)


def audit(summary, daily, holdings, orders, trades, squeezed, dividends, monthly, closed, pool, calendar):
    year, strategy = summary["year"], summary["strategy"]
    slots = 5 if strategy in STRONG else 10
    days = [r["date"] for r in daily]
    digest = hashlib.sha256("".join(d + "\n" for d in days).encode()).hexdigest()
    require(digest == calendar, year, strategy, "交易日历不符")
    require(trades == [o for o in orders if o["status"] == "filled"], year, strategy, "成交明细不符")
    require(squeezed == [o for o in orders if o["status"] == "squeezed"], year, strategy, "挤出明细不符")
    attempts = audit_orders(orders, days, pool, strategy)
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
        require(equity == INITIAL + realized + floating, day, strategy, "损益和权益变动不符")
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
    require(not marks and not attempts, year, strategy, "发现游离持仓或委托")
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
    periods = audit_holds(days, orders, holdings, closed, dividends, pool, strategy in ROTATIONS)
    valid = [r for r in daily if int(r["pool_size"]) > 0]
    empty = sum(int(r["positions"]) == 0 for r in daily)
    idle = sum(int(r["positions"]) == 0 for r in valid)
    check(summary, slots=slots, weight=D(1) / slots, valid_days=len(valid), empty_days=empty,
          empty_ratio=D(empty) / len(days), empty_valid_days=idle, empty_valid_ratio=D(idle) / len(valid) if valid else "",
          expect_pnl=sum(pnls) / n if n else "", expect_return=sum(returns) / n if n else "",
          mean_cost_rate=sum(D(r["cost_rate"]) for r in closed) / n if n else "",
          mean_gross_rate=sum(D(r["gross_rate"]) for r in closed) / n if n else "")
    audit_totals(summary, daily, monthly, trades, periods, len(pool))
    print(f"{year} {strategy} 账本核对通过，{len(days)} 日，{len(trades)} 笔成交，期末权益 {equity:,.2f} 元")
    return equity, Fraction(wins, n) if n else None


def compare_strategies(year, tables, ranks, prior):
    """同一只股票同日的公开行情、开盘价和同向成交价在各账户间应一致。"""
    seen = {}

    def agree(key, value):
        require(seen.setdefault(key, value) == value, year, key, "相同股票和日期的行情记录冲突")

    for strategy in (*CONTROLS, *STRONG):
        for h in tables["holdings"][year, strategy]:
            key = h["date"], h["symbol"]
            agree(("收盘", key), D(h["close"]))
            agree(("停牌", key), h["suspended"])
        for order in tables["orders"][year, strategy]:
            key = order["signal_date"], order["symbol"]
            agree(("成交额", key), D(order["signal_amount"]))
            if strategy in ROTATIONS:
                agree(("信号证据", key), tuple(order[k] for k in EVIDENCE[1:-2]))
                require((key in ranks) == (order["valid_window"] in ("1", "True")), key, "有效池与信号不符")
                price = D(order["close_t"])
                agree(("收盘", key), price)
                if key in ranks:
                    check(ranks[key], score_break=price / D(order["high20"]) - 1,
                          score_reclaim=price / D(order["c1"]) - 1)
            if order["status"] == "filled":
                agree(("开盘价", order["trade_date"], order["symbol"]), D(order["raw_open"]))
                agree(("成交价", order["trade_date"], order["symbol"], order["side"]), D(order["fill_price"]))
    for strategy in STRONG:
        for r in tables["leaders"][year, strategy]:
            key = r["date"], r["symbol"]
            agree(("成交额", key), D(r["signal_amount"]))
            agree(("收盘", key), D(r["close_t"]))
            agree(("前五价量", key), tuple(r[k] for k in (
                "c1", "c2", "c5", "high20", "prev_amount", "avg_amount", "up5"
            )))
    for old in prior:
        key = old["signal_date"], old["symbol"]
        agree(("成交额", key), D(old["amount"]))
        agree(("收盘", key), D(old["c"]))
        check(ranks[key], score_break=D(old["above"]), score_trend=D(old["r5"]), score_reclaim=D(old["ret"]),
              rank_trend=old["r5_rank"], rank_reclaim=old["ret_rank"])
    # 对有金额披露的股票再按原金额交叉检查名次。同额同名次，名次越前金额越大。
    amounts = defaultdict(dict)
    for key, row in ranks.items():
        amount = seen.get(("成交额", key))
        if amount is not None:
            rank = int(row["amount_rank"])
            require(amounts[key[0]].setdefault(rank, amount) == amount, key, "同名次成交额不一致")
    for day, observed in amounts.items():
        require([observed[i] for i in sorted(observed)] == sorted(set(observed.values()), reverse=True),
                day, "成交额名次与已披露的金额次序冲突")


def shape(row):
    """仅用前五名披露的价量窗口判定是否合格。"""
    price, prev, before, five, high = (D(row[k]) for k in ("close_t", "c1", "c2", "c5", "high20"))
    amount, last, avg = (D(row[k]) for k in ("signal_amount", "prev_amount", "avg_amount"))
    up = int(row["up5"])
    require(high >= max(before, prev, five) and min(price, prev, before, five, amount, last, avg) > 0
            and 0 <= up <= 5, row, "价量窗口不符")
    if row["strategy"] == "strong_break":
        return price > high and amount * 2 >= avg * 3
    if row["strategy"] == "strong_trend":
        return price > max(five, high) and up >= 3 and amount > avg
    return prev * 100 <= before * 97 and price > before and amount > last


def audit_ranks(year, pool, panels, prior, tables):
    """先从有效股重排名次，再检验形态、持仓和买单，禁止从第六名递补。"""
    days = [r["date"] for r in tables["daily"][year, "ma_anchor_break"]]
    ranks = {(r["date"], r["symbol"]): r for r in panels}
    require(len(ranks) == len(panels), year, "有效池有重复记录")
    dates = set(days[20:])
    for (day, symbol), r in ranks.items():
        require(day in dates and symbol in pool, r, "有效股不在当期样本中或预热不足")
        require(-1 < D(r["score_break"]) <= min(D(r["score_reclaim"]), D(r["score_trend"])),
                r, "突破幅度与涨幅不符")
    by_day = group(panels, "date")
    for (day,), stocks in by_day.items():
        place = 1
        for rank, count in sorted(Counter(int(r["amount_rank"]) for r in stocks).items()):
            require(rank == place, day, "成交额名次或并列规则错误")
            place += count
    for strategy in (*CONTROLS, *STRONG):
        for d in tables["daily"][year, strategy]:
            check(d, pool_size=len(by_day[d["date"],]))
    compare_strategies(year, tables, ranks, prior)
    for strategy, denominator in STRONG.items():
        key = year, strategy
        score = strategy.replace("strong_", "score_")
        leaders = group(tables["leaders"].pop(key), "date", "symbol")
        buys = group((o for o in tables["orders"][key] if o["side"] == "BUY"), "signal_date", "symbol")
        held = {(h["date"], h["symbol"]) for h in tables["holdings"][key]}
        for i, day in enumerate(days):
            stocks = by_day[day,]
            ordered = sorted(stocks, key=lambda r: (-D(r[score]), int(r["amount_rank"]), r["symbol"]))
            for place, row in enumerate(ordered, 1):
                check(row, **{strategy.replace("strong_", "rank_"): place})
                if place > 5:
                    continue
                code = row["symbol"]
                leader, = leaders.pop((day, code))
                qualified = shape(leader)
                owns = (day, code) in held
                queued = qualified and not owns
                price = D(leader["close_t"])
                check(row, **{name.replace("strong_", "score_"): price / D(leader[base]) - 1
                              for name, base in STRONG.items()})
                check(leader, name=pool[code], pool_size=len(stocks), pool_rank=place,
                      strength=price / D(leader[denominator]) - 1,
                      qualified=int(qualified), held=int(owns), queued=int(queued))
                # 历史也在有效池时，用每日涨幅独立检查昨日回报和近五日上涨次数。
                window = [ranks.get((d, code)) for d in days[i - 4:i + 1]]
                if window[-2]:
                    previous = D(leader["c1"]) / D(leader["c2"]) - 1
                    require(abs(previous - D(window[-2]["score_reclaim"])) < D("1e-22"), leader, "昨涨幅不符")
                if all(window):
                    check(leader, up5=sum(D(r["score_reclaim"]) > 0 for r in window))
                if queued:
                    buy, = buys.pop((day, code))
                    check(buy, trigger=strategy, **{k: leader[k] for k in (
                        "close_t", "c1", "c2", "high20", "avg_amount", "signal_amount", "prev_amount", *SCORING
                    )})
        require(not leaders and not buys, key, "有多余的前五名记录或买入意图")
    print(f"{year} 年 {len(ranks):,} 条有效股记录的全池排名、前五名及入队一致")


def verify(folder=DEFAULT):
    folder = Path(folder)
    tables = {name: group(rows(folder / f"{name}.csv"), "year", "strategy") for name in
              ("summary", "daily", "holdings", "orders", "trades", "squeezed", "dividends", "monthly", "closed", "leaders")}
    summaries = tables.pop("summary")
    for source, digest in INPUT_HASH.items():
        path = folder / "inputs" / f"{source}.csv"
        content = path.read_text(encoding="utf-8-sig").encode()
        require(hashlib.sha256(content).hexdigest() == digest, source, "历史参照表被改动")
    anchors = {r["year"]: r for r in rows(folder / "inputs/portfolio21.csv") if r["strategy"] == "ma_anchor_break"}
    controls = {(r["year"], r["strategy"]): r for r in rows(folder / "inputs/rotation29.csv")
                if r["strategy"] in CONTROLS}
    panels = group(rows(folder / "ranks.csv"), "year")
    prior = group(rows(folder / "inputs/prior29.csv"), "year")
    hits = Counter()
    for year, (digest, calendar) in SAMPLES.items():
        path = folder / "inputs" / f"{year}.csv"
        content = path.read_text(encoding="utf-8-sig").encode()
        require(hashlib.sha256(content).hexdigest() == digest, year, "与 #11 输入清单不符")
        pool = {r["code"]: r["name"] for r in rows(path) if r["status"] == "success"}
        audit_ranks(year, pool, panels.pop((year,)), prior.pop((year,)), tables)
        scores = {}
        for strategy in (*CONTROLS, *STRONG):
            key = year, strategy
            summary, = summaries.pop(key)
            records = {name: t.pop(key, []) for name, t in tables.items() if name != "leaders"}
            scores[strategy] = audit(summary, pool=pool, calendar=calendar, **records)
            if strategy in CONTROLS:
                check(summary, **controls.pop(key))
            if strategy == "ma_anchor_break":
                check(summary, **anchors.pop(year))
        base, rate = scores["ma_anchor_break"]
        for strategy in STRONG:
            end, win = scores[strategy]
            results = end > base, None not in (win, rate) and win > rate
            hits[strategy] += sum(results)
            print(f"{year} 年 {strategy} 相对前高突破组合，收益和胜率严格超过项 {sum(results)}/2")
    require(not any((panels, prior, anchors, controls, summaries, *tables.values())), "发现额外年份或策略")
    for strategy in STRONG:
        passed = hits[strategy] == 4
        print(f"{strategy} 两期 {hits[strategy]}/4，{'通过' if passed else '未通过'}")


if __name__ == "__main__":
    verify(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
