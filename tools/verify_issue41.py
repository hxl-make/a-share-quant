"""用 #41 CSV 独立复核四期时点池、入场排名、资金与权益、持仓、交易成本和跨年连续账本。仅依赖标准库。

以披露的有效池、分数、成交额名次、公司行为和订单为复算起点。原始日线、
有效股遗漏、未披露的入场前价量、除权原始因子和拒单行情仍须用冻结快照复跑。
"""

import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal as D, ROUND_HALF_UP
from pathlib import Path
from statistics import median


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue41_years"
INITIAL = D("100000.00")
PERIODS = {"2023": ("2022-12-12", 242), "2024": ("2023-12-25", 242),
           "2025": ("2024-12-30", 243), "2026": ("2025-12-29", 219)}
# 年内交易日按 ISO 日期逐行加 LF，2026 仅到 11 月 30 日。成分与资格清单去 BOM、统一 LF。
CALENDAR_SHA = {
    "2023": "0a01d4721cf7b3b3e950014cddca7a90b8745d73b90dd5faa250db2c75fe78ba",
    "2024": "c6316a0603d5f4fba2b43e740b67be3b05afeb7129c53c66692efecbb5dc2cb1",
    "2025": "d430486d2ef8e0e61914bc4f65a528f5934276fd60fe1e359b6dc48122f42b77",
    "2026": "663288a4be93855eca4a3ba948b6a97dde571ea774302425cf0129d909d2b8df",
}
HS300_SHA = {
    "2023": "256a396f58c6c7d640bcd767fb07fbe4dd25d253073da24b026c003611758834",
    "2024": "0b2dc589af87f1e88039f5579fd9b0fbd6512f2900aa310581cedd3b2b7e01cc",
    "2025": "6125a8b03add290d3aa07895443769f1bc16d29921b83f4e94dd7a5f58ebd718",
    "2026": "916011c3c9eb47327b4bb407cdfc3aa1971ae019f3f909dce318bea1c3572b0d",
}
INVENTORY_SHA = {
    "2023": "e93e79166e3d96e562e6f4404b08b13579051c70f5eb58eac3fe60baa1f7c5f4",
    "2024": "0d639b86489dce3a3dc1a1e81998409a6335fa2c38eefe89851c9b01d07698b0",
    "2025": "96dac5330b862c844a2bed61e70faf41e1a29e47d2606d996eb0b3a4f13df4c7",
    "2026": "648b3ffb8bb87eb6d913bcb95a29f3a7b382a4f69e827d07714bcc300c886b2e",
}
# 源自 #21 03190c5 和 #37 b1584bb 的 legacy.csv 对应原始列，外加 source。
LEGACY_SHA = {
    "#21": "29e2ea3d47c84cfc0b798e2aeaec9d0fa41e20ebb08d28c3361ed98b00d7068f",
    "#37": "169747dad1f045a4664c4ae8a5eff84c5c13c84f1391f87dc87e747a3a45f1db",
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
                         "gross_rate", "mean_gross_rate", "expect_return", "payoff"}:
                ok = ok or abs(D(value) - ref) < D("1e-22")
        else:
            ok = value == ref
        require(ok, row.get("year", "四期"), row.get("strategy", "全池"), row.get("date") or row.get("trade_date") or row.get("ex_date", ""),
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


def fees(amount, selling, trade_date):
    # 印花税用实际成交日，跨周末未执行的卖单也用新税率。
    commission = max(D(5), money(amount * D("0.0003")))
    transfer = money(amount * D("0.00001"))
    rate = D("0.001") if trade_date < "2023-08-28" else D("0.0005")
    stamp = money(amount * rate) if selling else D(0)
    return commission, transfer, stamp


def size(cash, equity, price, weight, day):
    # 限制买入本金，双边费用另计。只在现金容纳不了买方费用时逐手缩量。
    lots = int(min(cash, money(equity * weight)) // (100 * price))
    while lots > 0:
        amount = 100 * lots * price
        if amount + sum(fees(amount, False, day)) <= cash:
            break
        lots -= 1
    return lots * 100


MOVING_AVERAGES = ("ma_cross", "ma_anchor_break")
RANKED = ("c_weight",)
NAMES = (*MOVING_AVERAGES, *RANKED)
SCORING = ("strength", "pool_rank", "pool_size", "up5")
TRAIL = ("peak_close", "low5")
PRIORS = tuple(f"prior{i}" for i in range(1, 6))

EVIDENCE = ("exit_type close_t c1 c2 ma5 ma20 prev_ma5 prev_ma20 prev_amount high20 avg_amount "
            "valid_window entry_aligned held_at_signal").split()


def initial(order):
    return order["side"] == "BUY"


def check_entry(order):
    """核对反攻首仓的有效窗口和形态。原始窗口是否遗漏仍需对照冻结行情。"""
    check(order, trigger=order["strategy"], held_at_signal=0, exit_type="", entry_aligned="")
    require(order["valid_window"] in ("1", "True"), order, "窗口无效")
    c, yesterday, ma5 = (D(order[k]) for k in ("close_t", "c1", "ma5"))
    amount = D(order["signal_amount"])
    before, ma20, p5, p20, prev, high, avg = (
        D(order[k]) for k in ("c2", "ma20", "prev_ma5", "prev_ma20", "prev_amount", "high20", "avg_amount")
    )
    require(min(c, yesterday, ma5, amount, before, ma20, p5, p20, prev, high, avg) > 0
            and high >= max(yesterday, before), order, "价量窗口不符")
    require(yesterday <= D("0.97") * before and c > before and amount > prev, order, "放量收复不符")


def budget(order):
    """直接按预登记的五档表查原名次，非当日成功成交次序。"""
    if order["strategy"] in MOVING_AVERAGES:
        return D("0.10")
    if order["strategy"] == "c_weight":
        place = int(order["pool_rank"])
        require(1 <= place <= 5, order, "全池名次无效")
        return D((24, 22, 20, 18, 16)[place - 1]) / 100
    raise ValueError("未知交易策略")


def anchor_window(days, i, ranks, code):
    """仅在可见连续 20 个涨幅时，反推以今收为 1 的 21 日窗口。"""
    if i < 19:
        return None
    prices = [D(1)]
    for day in reversed(days[i - 19:i + 1]):
        row = ranks.get((day, code))
        if not row:
            return None
        prices.append(prices[-1] / (D(1) + D(row["score_reclaim"])))
    current = sum(prices[:5]) / 5 - sum(prices[:20]) / 20
    previous = sum(prices[1:6]) / 5 - sum(prices[1:]) / 20
    return previous, current, max(prices[1:])


def check_anchor_entry(order, days, i, ranks):
    """复核 #21 披露的金叉、前高突破和组合预算，缺少历史时只检查可见条件。"""
    name = order["trigger"]
    require(name in ("golden", "both", "extra"), order, "未登记的均线组合触发条件")
    reason = order["reason"]
    cross, extra = name != "extra", name != "golden"
    require(("上穿" in reason) == cross and ("补充条件同时成立" in reason) == (name == "both")
            and reason.startswith("前高突破") == (name == "extra"), order, "均线入场说明与触发条件不符")
    if cross:
        points = re.match(r"MA5\(([\d.]+)\)上穿MA20\(([\d.]+)\)", reason)
        require(points and D(points[1]) >= D(points[2]), order, "金叉说明与均线不符")
    key = order["signal_date"], order["symbol"]
    if extra:
        require(key in ranks, order, "前高突破需要有效的 21 日价格及成交额窗口")
    window = anchor_window(days, i, ranks, order["symbol"])
    if window:
        old, new, high = window
        # Decimal 逆推可能产生尾差，均线恰好相等时不能依赖逆推后的末位。
        if not near(old, 0) and not near(new, 0):
            require((old <= 0 < new) == cross, order, "披露涨幅反推的金叉不符")
        if extra:
            require(high <= 1 or near(high, 1), order, "未突破此前 20 日最高收盘")
    if order["strategy"] == "ma_cross":
        require(name == "golden" and "前 20 日最高收盘" not in reason, order, "均线金叉不可引入突破买点")
    elif key in ranks:
        values = re.search(r"收盘 ([0-9.]+)，前 20 日最高收盘 ([0-9.]+)，当日成交额 ([0-9.]+) 元，前 20 日均额 ([0-9.]+)", reason)
        require(values, order, "有效窗口缺少前高证据")
        close, high, amount, mean = map(D, values.groups())
        require(abs(amount - D(order["signal_amount"])) <= D("0.005"), order, "成交额与说明不符")
        # 报告说明按 4 位价格和 2 位金额取整，仅检查可由已披露精度判定的严格不等式。
        if extra:
            require(close >= high and amount >= mean, order, "突破或放量条件不符")
        else:
            require(close <= high or amount <= mean, order, "少记前高突破触发条件")


def check_anchor_exit(row, state, buy, days, i, ranks, events, order, pending):
    """从持仓收盘、除权日及披露的涨幅重建 #21 止损。死叉须有足够窗口才能独立复算。"""
    code = row["symbol"]
    price = D(row["close"])
    entry = state.get("entry", D(buy["fill_price"]))
    rank = ranks.get((row["date"], code))
    if events and "last" in state:
        entry = entry * price / state["last"] / (1 + D(rank["score_reclaim"])) if rank and entry else None
    state.update(last=price, entry=entry)
    if pending:
        require(not order, row, "待卖时不得另发卖单")
        return
    reason = order["reason"] if order else ""
    stop = reason.startswith("触发止损")
    cross = "下穿" in reason
    require((stop + cross) == bool(order), row, "均线卖单原因不符")
    if cross:
        points = re.match(r"MA5\(([\d.]+)\)下穿MA20\(([\d.]+)\)", reason)
        require(points and D(points[1]) <= D(points[2]), row, "死叉说明与均线不符")
    if entry and not near(price, D("0.92") * entry):
        require(stop == (price < D("0.92") * entry), row, "均线止损时机不符")
    if not stop:
        window = anchor_window(days, i, ranks, code)
        if window:
            old, new, _ = window
            if not near(old, 0) and not near(new, 0):
                require((old >= 0 > new) == cross, row, "均线死叉时机不符")


def audit_orders(orders, days, pool, strategy, ranks, pools, leaving):
    """按发出日复算候选顺序，按实际尝试日检查先卖后买和退出重试。"""
    attempts = group(orders, "trade_date")
    require(orders == [o for d in [*days, ""] for o in attempts.get((d,), [])], strategy, "尝试日顺序错误")
    by_signal = group(orders, "signal_date", "symbol")
    for (signal, symbol), events in by_signal.items():
        require(signal in days and symbol in pools[signal[:4]], signal, symbol, "交易日或股票池外信号")
        i = days.index(signal)
        first = events[0]
        side = first["side"]
        require(side in ("BUY", "SELL"), first)
        if strategy in RANKED and initial(first):
            check_entry(first)
        else:
            check(first, **dict.fromkeys(SCORING, ""))
        if first["exit_type"] == "rebalance":
            require(side == "SELL" and (signal, symbol) in leaving, first, "非调出日发起调出卖单")
            check(first, **dict.fromkeys((*EVIDENCE[1:], *TRAIL), ""))
        elif strategy in MOVING_AVERAGES:
            check(first, **dict.fromkeys(EVIDENCE, ""))
        if strategy not in RANKED or initial(first):
            check(first, **dict.fromkeys(TRAIL, ""))
        if side == "BUY":
            require((signal, symbol) not in leaving, first, "不可在调出前一收盘新发买单")
            require(len(events) == 1, first, "买单重复尝试")
            check(first, target_weight=budget(first))
            if strategy in MOVING_AVERAGES:
                check_anchor_entry(first, days, i, ranks)
        else:
            check(first, trigger="exit", rank="", target_weight="")
        for j, e in enumerate(events):
            check(e, side=side, name=pool[symbol], signal_amount=first["signal_amount"], trigger=first["trigger"],
                  **{k: first[k] for k in (*EVIDENCE, *SCORING, *TRAIL, "target_weight")},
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
        buys = [e for e in events if initial(e)]
        if strategy in RANKED:
            ranked = sorted(buys, key=lambda e: int(e["pool_rank"]))
        else:
            ranked = sorted(buys, key=lambda e: (-D(e["signal_amount"]), e["symbol"]))
        for rank, e in enumerate(ranked, 1):
            check(e, rank=rank)
        sells = sorted((e for e in events if e["side"] == "SELL"), key=lambda e: e["symbol"])
        require(events == sells + ranked, day, "先卖后买的次序有误")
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
    require((symbol in book) == (not initial(order)), order, "委托与持仓不符")
    if initial(order) and len(book) == slots:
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
        elif reason == "INSUFFICIENT_CASH":
            target, available, price = map(D, re.findall(r"\d+\.\d+", order["detail"]))
            require(target == money(equity * budget(order)) and available == cash and price > 0
                    and size(cash, equity, price, budget(order), day) == 0, order, "可买整手却拒单或预算不符")
        return cash
    check(order, status="filled")
    price = D(order["fill_price"])
    require(price > 0 and price == money(price), order, "成交价异常")
    if sell:
        sold = [lot for lot in book[symbol] if lot.unlock <= day]
        quantity = sum(lot.shares for lot in sold)
    else:
        quantity = size(cash, equity, price, budget(order), day)
    require(quantity > 0, order, "无可成交股数")
    raw = D(order["raw_open"])
    delta = (raw - price) if sell else (price - raw)
    require(raw > 0 and D(0) <= delta <= D("0.01"), order, "开盘或滑点异常")
    check(order, slippage=quantity * delta)
    amount = price * quantity
    commission, transfer, stamp = fees(amount, sell, day)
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
        book.setdefault(symbol, []).append(Lot(day, tomorrow, quantity, amount + fee))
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


def near(x, y):
    # 原账本先乘再除累积因子，Decimal 最低位可能变化；此容差远小于分。
    return abs(x - y) <= D("1e-20")


def first_exit(current, entry, low):
    if current <= entry:
        return "scratch"
    if current < low:
        return "floor"
    return ""


def check_window(row, outside, buy, path, day_events, days, i, ranks, pending):
    """从实付价与逐日持仓重建可比买价、持仓峰值和入场后的五日窗口。"""
    code = row["symbol"]
    close, held = D(row["close"]), int(row["hold_days"])
    entry, peak, low = (D(row[k]) for k in ("entry_aligned", *TRAIL))
    require(min(entry, peak, low) > 0 and peak >= close and held == len(path) + 1,
            row, "持仓窗口或价格异常")
    if path:
        ratio = D(1)
        if day_events:
            # 账本优先用来源的除权因子，不能简单用昨日收盘减每股分红代替。
            # 从横截面涨幅反推昨日可比收盘。复牌后 21 日窗口仍可能缺排名，
            # 此时使用持仓表的可比昨收验证其余价格，因子本身依赖冻结快照复核。
            rank = ranks.get((row["date"], code))
            prior = close / (1 + D(rank["score_reclaim"])) if rank else D(row["prior1"])
            ratio = prior / path[-1]
            path[:] = [v * ratio for v in path]
    expected_entry = D(buy["fill_price"]) if not path else outside["entry"] * ratio
    require(near(entry, expected_entry), row, "可比买价与实付价或除权换算不符")
    outside["entry"] = entry
    require(near(peak, max([close, *path])), row, "持仓峰值与实际收盘序列不符")

    # T 日披露的五个历史收盘均已对齐至 T。即使尚处预热期，也能逐条核验最低值。
    history = [D(row[k]) for k in PRIORS]
    require(min(history) > 0 and low == min(history), row, "此前五日最低收盘不符")
    if path:
        previous = [v * ratio for v in outside["history"][:4]]
        require(all(near(x, y) for x, y in zip(previous, history[1:], strict=True)),
                row, "对齐后相邻交易日的五日窗口不衔接")
    else:
        # 若买入开盘日发生除权，信号日及其历史价格应按相同比例切换尺度。
        scale = history[0] / D(buy["close_t"])
        require(near(history[1], D(buy["c1"]) * scale) and near(history[2], D(buy["c2"]) * scale)
                and near(sum(history) / 5, D(buy["ma5"]) * scale),
                row, "买入日五日窗口与原入场信号不符")
    outside["history"] = history
    current = close
    for n, price in enumerate(history):
        if n < len(path):
            require(near(price, path[-n - 1]), row, "五日窗口与实际持仓收盘不符")
        # 一月初的历史窗口部分位于预热期，不得通过负索引误取年末涨幅。
        rank = ranks.get((days[i - n], code)) if i >= n else None
        if rank:
            prior = current / (1 + D(rank["score_reclaim"]))
            require(near(prior, price), row, "五日窗口与名次表涨幅不符")
        current = price
    path.append(close)
    return "" if pending else first_exit(close, entry, low)


def audit_holds(days, orders, holdings, closed, dividends, pool, strategy, ranks, leaving):
    """按实际买入重建持有时钟。送转股分批退出时，直到余股归零才释放名额。"""
    index = {day: i for i, day in enumerate(days)}
    inventory, residual = {}, {}
    by_day = group(orders, "trade_date")
    marks = group(holdings, "date")
    signals = {(o["signal_date"], o["symbol"]): o for o in orders if o["side"] == "SELL"}
    actions_by_day = group(dividends, "ex_date", "symbol")
    paths, outside, pending = {}, {}, set()
    periods = []
    for i, day in enumerate(days):
        for order in by_day[day,]:
            if order["status"] != "filled":
                continue
            code = order["symbol"]
            if initial(order):
                paths[code], outside[code] = [], {}
                pending.discard(code)
                inventory[code] = order
                residual[code] = (D(order["amount"]) + D(order["total_fee"]),
                                  D(order["total_fee"]), D(order["slippage"]))
                continue
            buy = inventory[code]
            signal = order["signal_date"]
            elapsed, delay = i - index[buy["trade_date"]], i - index[signal] - 1
            require(elapsed > delay >= 0, order, "T+1 或延迟错误")
            if strategy in RANKED and order["exit_type"] != "rebalance":
                require(elapsed == int(order["held_at_signal"]) + delay, order, "持仓与重试计日不符")
            row = closed[len(periods)]
            check(row, symbol=code, name=pool[code], entry_signal=buy["signal_date"],
                  entry_date=buy["trade_date"], entry_rank=buy["rank"], entry_price=buy["fill_price"],
                  entry_quantity=buy["quantity"], entry_reason=buy["reason"], exit_signal=signal, exit_date=day,
                  exit_price=order["fill_price"], exit_reason=order["reason"], hold_days=elapsed, delay_days=delay,
                  peak_close=order["peak_close"], low5=order["low5"], entry_aligned=order["entry_aligned"],
                  exit_close=order["close_t"], add_date="", add_price="", add_quantity="",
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
            order = signals.pop((day, symbol), None)
            dropping = (day, symbol) in leaving and symbol not in pending
            forced = order is not None and order["exit_type"] == "rebalance"
            require(not dropping or order, row, "调出前一收盘无待卖单")
            require(not forced or dropping, row, "调出卖单替换了原有退出意图")
            if strategy not in RANKED:
                check(row, **dict.fromkeys(("entry_aligned", *TRAIL, *PRIORS, "is_st"), ""))
                check_anchor_exit(row, outside[symbol], buy, days, i, ranks, actions_by_day.get((day, symbol)),
                                  None if forced else order, symbol in pending)
                if order:
                    pending.add(symbol)
                continue
            state = outside[symbol]
            why = check_window(row, state, buy, paths[symbol], actions_by_day.get((day, symbol), ()),
                               days, i, ranks, symbol in pending)
            require(bool(why) == (bool(order) and not forced), row, "未按首次满足条件的收盘发出卖单")
            require(row["is_st"] == "0" and row["suspended"] in ("False", "True"), row, "交易状态不符")
            if order:
                pending.add(symbol)
                if forced:
                    continue
                check(order, exit_type=why, held_at_signal=held, close_t=D(row["close"]),
                      **{k: D(row[k]) for k in ("entry_aligned", *TRAIL)})
    require(not signals, "存在持仓日之外的卖出信号")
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


def audit_totals(summary, daily, monthly, trades, periods, scanned):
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
          scan_days=len(daily), scanned=scanned)


def check_open(opened, holdings, book, end, floating):
    inventory = {h["symbol"]: h for h in holdings if h["date"] == end}
    require(len(opened) == len(inventory), end, "未平数量不符")
    for row in opened:
        symbol = row["symbol"]
        position = inventory.pop(symbol)
        lots = book[symbol]
        cost = sum(lot.cost for lot in lots)
        income = sum(lot.income for lot in lots)
        check(row, **{k: position[k] for k in ("name", "entry_date", "hold_days", "shares", "market_value")},
              entry_cost_total=cost, dividend_income=income, net_pnl=D(position["market_value"]) + income - cost)
    require(not inventory and sum(D(r["net_pnl"]) for r in opened) == floating, end, "未平贡献不符")


BANDS = ("lt_m10", "m10_m5", "m5_m3", "m3_zero", "flat", "zero_3", "p3_5", "p5_10", "ge10")


def assign_band(trade):
    # 以分为单位的损益直接交叉相乘，避免用展示百分数判边界。
    amount, cost = D(trade["net_pnl"]) * 100, D(trade["entry_cost_total"])
    if amount == 0:
        return "flat"
    if amount < 0:
        return BANDS[sum(amount >= b * cost for b in (-10, -5, -3))]
    return BANDS[5 + sum(amount >= b * cost for b in (3, 5, 10))]


def check_distribution(summary, distribution, closed, floating):
    n = len(closed)
    wins = [r for r in closed if D(r["net_pnl"]) > 0]
    losses = [r for r in closed if D(r["net_pnl"]) < 0]
    winners = sorted(wins, key=lambda r: (-D(r["net_pnl"]), r["symbol"], r["entry_date"], r["exit_date"]))
    top = {id(r): str(i) for i, r in enumerate(winners[:5], 1)}
    bands = defaultdict(list)
    for r in closed:
        band = assign_band(r)
        check(r, band=band, top5_rank=top.get(id(r), ""))
        bands[band].append(r)

    def total(group, field="net_pnl"):
        return sum((D(t[field]) for t in group), D(0))

    def mean(group, field="net_pnl"):
        return total(group, field) / len(group) if group else ""

    require(tuple(r["band"] for r in distribution) == BANDS, "收益分段未完整或次序错误")
    for bucket in distribution:
        records = bands[bucket["band"]]
        check(bucket, count=len(records), net_pnl=total(records), avg_days=mean(records, "hold_days"),
              share=D(len(records)) / n if n else "")
    positive, negative, five = total(wins), total(losses), total(winners[:5])
    realized = positive + negative
    net = realized + floating
    check(summary, losses=len(losses), flat=n - len(wins) - len(losses),
          avg_win=mean(wins), avg_loss=mean(losses),
          payoff=mean(wins) / -mean(losses) if wins and losses else "",
          avg_win_days=mean(wins, "hold_days"), avg_loss_days=mean(losses, "hold_days"),
          positive_pnl=positive, negative_pnl=negative, closed_pnl=realized, open_pnl=floating, net_pnl=net,
          top5_pnl=five, top5_positive_share=five / positive if positive > 0 else "",
          top5_closed_share=five / realized if realized > 0 else "",
          top5_net_share=five / net if net > 0 else "")


def audit(summary, daily, holdings, orders, trades, squeezed, dividends, monthly, closed, opened,
          distribution, annual, pool, calendar, ranks, pools, leaving):
    year, strategy = summary["year"], summary["strategy"]
    slots = 5 if strategy in RANKED else 10
    days = [r["date"] for r in daily]
    require(days == calendar, year, strategy, "交易日历不符")
    require(trades == [o for o in orders if o["status"] == "filled"], year, strategy, "成交明细不符")
    require(squeezed == [o for o in orders if o["status"] == "squeezed"], year, strategy, "挤出明细不符")
    attempts = audit_orders(orders, days, pool, strategy, ranks, pools, leaving)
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
            require(held == (not initial(order)), order, "信号日持仓不符")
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
        require((order["symbol"] in book) == (not initial(order)), order, "期末信号与持仓不符")
    require(not marks and not attempts, year, strategy, "发现游离持仓或委托")
    pnls = [D(o["net_pnl"]) for o in trades if o["side"] == "SELL"]
    returns = [D(o["net_return"]) for o in trades if o["side"] == "SELL"]
    wins, n = sum(p > 0 for p in pnls), len(pnls)
    counts = Counter((o["side"], o["status"]) for o in orders)
    check(summary, initial_buys=len(trades) - n, add_signals=0, add_fills=0, add_rejected=0, add_end=0)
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
    periods = audit_holds(days, orders, holdings, closed, dividends, pool, strategy, ranks, leaving)
    valid = [r for r in daily if int(r["pool_size"]) > 0]
    empty = sum(int(r["positions"]) == 0 for r in daily)
    idle = sum(int(r["positions"]) == 0 for r in valid)
    check(summary, slots=slots, weight=D(1) / slots, valid_days=len(valid), empty_days=empty,
          empty_ratio=D(empty) / len(days), empty_valid_days=idle, empty_valid_ratio=D(idle) / len(valid) if valid else "",
          expect_pnl=sum(pnls) / n if n else "", expect_return=sum(returns) / n if n else "",
          mean_cost_rate=sum(D(r["cost_rate"]) for r in closed) / n if n else "",
          mean_gross_rate=sum(D(r["gross_rate"]) for r in closed) / n if n else "")
    audit_totals(summary, daily, monthly, trades, periods, sum(len(pools[d[:4]]) for d in days))
    audit_annual(summary, annual, daily, orders, trades, closed, pools)
    check_open(opened, holdings, book, days[-1], floating)
    check_distribution(summary, distribution, closed, floating)
    print(f"{strategy} 连续账本和年度统计核对通过，{len(days)} 日，{len(trades)} 笔成交，期末权益 {equity:,.2f} 元")


def compare_strategies(tables, ranks):
    """同一只股票同日的公开行情、开盘价和同向成交价在各账户间应一致。"""
    seen = {}

    def agree(key, value):
        require(seen.setdefault(key, value) == value, key, "相同股票和日期的行情记录冲突")

    for strategy in NAMES:
        for h in tables["holdings"][strategy]:
            key = h["date"], h["symbol"]
            agree(("收盘", key), D(h["close"]))
            agree(("停牌", key), h["suspended"])
            if strategy in RANKED:
                agree(("ST", key), h["is_st"])
                agree(("五日窗口", key), tuple(D(h[k]) for k in PRIORS))
        for order in tables["orders"][strategy]:
            key = order["signal_date"], order["symbol"]
            agree(("成交额", key), D(order["signal_amount"]))
            if strategy in RANKED and initial(order):
                agree(("信号证据", key), tuple(order[k] for k in EVIDENCE[1:-2]))
                require((key in ranks) == (order["valid_window"] in ("1", "True")), key, "有效池与信号不符")
                price = D(order["close_t"])
                agree(("收盘", key), price)
                if key in ranks:
                    check(ranks[key], score_reclaim=price / D(order["c1"]) - 1)
            if order["status"] == "filled":
                agree(("开盘价", order["trade_date"], order["symbol"]), D(order["raw_open"]))
                agree(("成交价", order["trade_date"], order["symbol"], order["side"]), D(order["fill_price"]))
    for strategy in RANKED:
        for r in tables["leaders"][strategy]:
            key = r["date"], r["symbol"]
            agree(("成交额", key), D(r["signal_amount"]))
            agree(("收盘", key), D(r["close_t"]))
            agree(("前五价量", key), tuple(r[k] for k in (
                "c1", "c2", "c5", "high20", "prev_amount", "avg_amount", "up5"
            )))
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


def audit_crosses(tables, days, ranks, leaving):
    """同时空仓时两种均线法须披露相同的金叉；有足够涨幅记录时核验有无漏单。"""
    checks = []
    for strategy in MOVING_AVERAGES:
        active = {(h["date"], h["symbol"]) for h in tables["holdings"][strategy]}
        crosses = {(o["signal_date"], o["symbol"]) for o in tables["orders"][strategy]
                   if initial(o) and o["trigger"] in {"golden", "both"}}
        require(not (active & crosses), strategy, "持仓期间重复开仓")
        checks.append((active, crosses))
    (held_a, signals_a), (held_b, signals_b) = checks
    require(not ((signals_a ^ signals_b) - held_a - held_b), "两组均线金叉意图不一致")
    # 持续入池的标的保留跨年窗口。按日滚动维护连续有效涨幅，窗口中断后须再次积累 20 条。
    day_index = {day: i for i, day in enumerate(days)}
    windows = {}
    for day, code in sorted(ranks):
        i, prices = windows.get(code, (-2, []))
        index = day_index[day]
        if index != i + 1:
            prices = [D(1)]
        prices.append(prices[-1] * (1 + D(ranks[day, code]["score_reclaim"])))
        windows[code] = index, prices[-20:]
        if len(prices) != 21 or (day, code) in leaving:
            continue
        old = sum(prices[-6:-1]) / 5 - sum(prices[:-1]) / 20
        new = sum(prices[-5:]) / 5 - sum(prices[1:]) / 20
        if near(old, 0) or near(new, 0):
            continue
        for held, signals in checks:
            if (day, code) not in held:
                require(((day, code) in signals) == (old < 0 < new), day, code, "可复算的金叉与交易意图不符")


def shape(row):
    """仅用前五名披露的价量窗口判定是否合格。"""
    price, prev, before, five, high = (D(row[k]) for k in ("close_t", "c1", "c2", "c5", "high20"))
    amount, last, avg = (D(row[k]) for k in ("signal_amount", "prev_amount", "avg_amount"))
    up = int(row["up5"])
    require(high >= max(before, prev, five) and min(price, prev, before, five, amount, last, avg) > 0
            and 0 <= up <= 5, row, "价量窗口不符")
    return prev * 100 <= before * 97 and price > before and amount > last


def audit_ranks(pool, panels, tables, pools, leaving):
    """先从有效股重排名次，再检验形态、持仓和买单，禁止从第六名递补。"""
    days = [r["date"] for r in tables["daily"]["ma_anchor_break"]]
    ranks = {(r["date"], r["symbol"]): r for r in panels}
    require(len(ranks) == len(panels), "有效池有重复记录")
    dates = set(days)
    for (day, symbol), r in ranks.items():
        require(day in dates and symbol in pools[day[:4]], r, "有效股不在当期样本中")
        require(-1 < D(r["score_reclaim"]), r, "日涨幅不符")
    by_day = group(panels, "date")
    for (day,), stocks in by_day.items():
        place = 1
        for rank, count in sorted(Counter(int(r["amount_rank"]) for r in stocks).items()):
            require(rank == place, day, "成交额名次或并列规则错误")
            place += count
    require({d for d, in by_day} == dates, "20 天预热之后每个交易日须有全池记录")
    for strategy in NAMES:
        for d in tables["daily"][strategy]:
            check(d, pool_size=len(by_day[d["date"],]))
    compare_strategies(tables, ranks)
    audit_crosses(tables, days, ranks, leaving)
    for strategy in RANKED:
        score = "score_reclaim"
        leaders = group(tables["leaders"].pop(strategy), "date", "symbol")
        buys = group((o for o in tables["orders"][strategy] if initial(o)), "signal_date", "symbol")
        held = {(h["date"], h["symbol"]) for h in tables["holdings"][strategy]}
        for i, day in enumerate(days):
            stocks = by_day[day,]
            ordered = sorted(stocks, key=lambda r: (-D(r[score]), int(r["amount_rank"]), r["symbol"]))
            for place, row in enumerate(ordered, 1):
                check(row, rank_reclaim=place)
                if place > 5:
                    continue
                code = row["symbol"]
                leader, = leaders.pop((day, code))
                qualified = shape(leader)
                owns = (day, code) in held
                queued = qualified and not owns and (day, code) not in leaving
                price = D(leader["close_t"])
                check(row, score_reclaim=price / D(leader["c1"]) - 1)
                check(leader, name=pool[code], pool_size=len(stocks), pool_rank=place,
                      strength=price / D(leader["c1"]) - 1,
                      qualified=int(qualified), held=int(owns), queued=int(queued))
                # 历史也在有效池时，用每日涨幅独立检查昨日回报和近五日上涨次数。
                window = [ranks.get((d, code)) for d in days[max(0, i - 4):i + 1]]
                if len(window) >= 2 and window[-2]:
                    previous = D(leader["c1"]) / D(leader["c2"]) - 1
                    require(abs(previous - D(window[-2]["score_reclaim"])) < D("1e-22"), leader, "昨涨幅不符")
                if len(window) == 5 and all(window):
                    check(leader, up5=sum(D(r["score_reclaim"]) > 0 for r in window))
                if queued:
                    buy, = buys.pop((day, code))
                    check(buy, trigger=strategy, **{k: leader[k] for k in (
                        "close_t", "c1", "c2", "high20", "avg_amount", "signal_amount", "prev_amount", *SCORING
                    )})
        require(not leaders and not buys, strategy, "有多余的前五名记录或买入意图")
    print(f"四年 {len(ranks):,} 条有效股记录的全池排名、前五名及入队一致")
    return ranks


def read_inventory(folder, year):
    """验证成分日期、主板范围、缺失原因，以及完整的预热与年度覆盖。"""
    point, sessions = PERIODS[year]
    index = f"hs300_{year}"
    for name, expected in ((index, HS300_SHA[year]), (year, INVENTORY_SHA[year])):
        raw = (folder / f"{name}.csv").read_text(encoding="utf-8-sig").encode()
        require(hashlib.sha256(raw).hexdigest() == expected, name, "与冻结输入清单不符")
    stocks = list(rows(folder / f"{index}.csv"))
    require({r["updateDate"] for r in stocks} == {point}, year, "成分股不在指定时点")
    ref = {r["code"][3:] + "." + r["code"][:2].upper(): r["code_name"] for r in stocks}
    inventory = list(rows(folder / f"{year}.csv"))
    require(len(ref) == len(stocks) == len(inventory) == 300, year, "沪深 300 成分缺失或重复")
    success = {}
    for r in inventory:
        code = r["code"]
        require(ref.pop(code) == r["name"], year, code, "时点成分与输入名称不符")
        board, status = r["board"], r["status"]
        if code.startswith(("688", "689")):
            expected = "STAR"
        elif code.startswith(("300", "301")):
            expected = "CHINEXT"
        elif code == "302132.SZ":
            expected = "OTHER"
        else:
            expected = "MAINBOARD"
            require(re.fullmatch(r"(?:(?:600|601|603|605)[0-9]{3}\.SH|00[0-3][0-9]{3}\.SZ)", code),
                    code, "不支持的主板代码")
        require(board == expected, code, "板块不符")
        require(status in {"success", "skipped", "failed"}, code, "未知状态")
        require(board == "MAINBOARD" or status == "skipped", code, "非主板不可入池")
        if status != "success":
            require(r["reason"].strip(), code, "遗漏跳过或失败原因")
            continue
        require(not r["reason"] and int(r["bars"]) == 20 + sessions and int(r["actions"]) >= 0, code, "行数或原因不符")
        require(0 <= int(r["suspended"]) <= 20 + sessions and int(r["st_days"]) == 0, code, "停牌或 ST 计数异常")
        require(re.fullmatch("[0-9a-f]{64}", r["market_sha256"]), code, "缺少行情摘要")
        success[code] = r["name"]
    require(not ref and success, year, "成分不全或无可用样本")
    counts = Counter(r["status"] for r in inventory)
    print(f"{year} 期初 300 只成分，成功 {counts['success']}、跳过 {counts['skipped']}、失败 {counts['failed']}")
    return success


def canonical_digest(records):
    """对字段和行分别排序再作摘要，兼容列次序、换行及 BOM 差异，数值文本须一致。"""
    lines = sorted(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in records)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def audit_legacy(folder):
    legacy = list(rows(folder / "legacy.csv"))
    require(Counter((r["year"], r["strategy"]) for r in legacy)
            == Counter((year, s) for year in ("2025", "2026") for s in NAMES), "旧口径行数或时间不符")
    for source, expected in LEGACY_SHA.items():
        records = [r for r in legacy if r["source"] == source]
        require(canonical_digest(records) == expected, source, "旧口径数据与源提交不符")
    print("2025、2026 旧口径六行已按 #21、#37 核对，未参与新口径的累计统计")


def friction(orders, fills, closed):
    """按每笔实际成交额计提佣金。常规费率恰好算出 5.00 时不算触发最低收费。"""
    rates = [money(D(t["amount"]) * D("0.0003")) for t in fills]
    extras = [D(5) - r for r in rates if r < 5]
    missed = sum(initial(o) and o["status"] == "rejected" and o["detail"].startswith("INSUFFICIENT_CASH")
                 for o in orders)
    return dict(lot_rejections=missed,
                min_commissions=len(extras), min_extra=sum(extras, D(0)),
                forced_sells=sum(t["exit_type"] == "rebalance" for t in fills),
                cross_year=sum(r["entry_date"][:4] != r["exit_date"][:4] for r in closed))


def audit_annual(summary, annual, daily, orders, trades, closed, pools):
    """按平仓年份统计胜率与持有期。年度回撤以年初权益为起点，不改变连续账户的净值高点。"""
    check(summary, **friction(orders, trades, closed))
    require([r["year"] for r in annual] == list(PERIODS), summary["strategy"], "年度缺失或错序")
    opening = INITIAL
    for row in annual:
        year = row["year"]
        days, attempts, fills, exits = ([r for r in records if r["year"] == year]
                                        for records in (daily, orders, trades, closed))
        totals = period_totals(days, fills, opening)
        peak, worst = opening, D(0)
        for d in days:
            equity = D(d["equity"])
            peak = max(peak, equity)
            worst = min(worst, equity / peak - 1)
        pnls = [D(r["net_pnl"]) for r in exits]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        payoff = (sum(wins) / len(wins)) / (-sum(losses) / len(losses)) if wins and losses else ""
        check(row, symbols=len(pools[year]), days=len(days), initial_cash=opening, max_drawdown=worst,
              **{k: totals[k] for k in ("end_equity", "net_pnl", "net_return", "turnover")},
              costs=totals["fees"] + totals["slippage"], trades=len(fills),
              empty_ratio=D(sum(int(d["positions"]) == 0 for d in days)) / len(days),
              wins=len(wins), closed=len(exits), win_rate=D(len(wins)) / len(exits) if exits else "",
              payoff=payoff, avg_hold=sum(D(r["hold_days"]) for r in exits) / len(exits) if exits else "",
              **friction(attempts, fills, exits))
        opening = totals["end_equity"]


def read_tables(folder):
    """先核对各表归属年份，再按策略归集，不在跨年处切断事件或重置账户。"""
    tables = {}
    fields = {"closed": "exit_date", "daily": "date", "dividends": "ex_date", "holdings": "date",
              "leaders": "date", "monthly": "month", "orders": "trade_date", "trades": "trade_date",
              "squeezed": "trade_date"}
    for name in (*fields, "open", "distribution", "summary", "annual"):
        table = defaultdict(list)
        for row in rows(folder / f"{name}.csv"):
            if name in fields:
                stamp = row[fields[name]] or row.get("signal_date", "")
                require(stamp[:4] in PERIODS, name, "记录日期越界")
                check(row, year=stamp[:4])
            elif name != "annual":
                check(row, year="2026" if name == "open" else "all")
            require(row["strategy"] in NAMES, name, "未知策略")
            table[row["strategy"]].append(row)
        tables["opened" if name == "open" else name] = table
    panels = list(rows(folder / "ranks.csv"))
    for r in panels:
        check(r, year=r["date"][:4])
    return tables, panels


def verify(folder=DEFAULT):
    folder = Path(folder)
    audit_legacy(folder)
    pools = {y: read_inventory(folder / "inputs", y) for y in PERIODS}
    names = {}
    for pool in pools.values():
        for code, name in pool.items():
            names.setdefault(code, name)
    tables, panels = read_tables(folder)
    days = [r["date"] for r in tables["daily"]["ma_anchor_break"]]
    require(days == sorted(set(days)) and len(days) == 946, "交易日数量或顺序有误")
    for year, (_, count) in PERIODS.items():
        subset = [d for d in days if d[:4] == year]
        digest = hashlib.sha256("".join(d + "\n" for d in subset).encode()).hexdigest()
        require(len(subset) == count and digest == CALENDAR_SHA[year], year, "交易日历有误")
    leaving = {(d, code) for d, nxt in zip(days, days[1:]) if d[:4] != nxt[:4]
               for code in pools[d[:4]].keys() - pools[nxt[:4]].keys()}
    ranks = audit_ranks(names, panels, tables, pools, leaving)
    summaries = tables.pop("summary")
    require(not tables.pop("leaders"), "存在无关策略的前五名记录")
    for strategy in NAMES:
        summary, = summaries[strategy]
        records = {name: table[strategy] for name, table in tables.items()}
        audit(summary, pool=names, calendar=days, ranks=ranks, pools=pools, leaving=leaving, **records)


if __name__ == "__main__":
    verify(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
