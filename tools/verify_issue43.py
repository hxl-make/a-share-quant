"""#43 只用已披露 CSV 重算组合账本、冲突、贡献与判据，运行仅需标准库。

信号核验以 #41 固定榜单和本轮各户可见的买单为起点。未披露的价格、拒单行情、
除权因子或所有账户都未显示的信号仍须用本地冻结快照重新执行。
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


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue43_duo"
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

# #41 a97022d 的报表，数值文本一致，忽略换行、BOM、记录与字段的排列差异。
REFERENCE = {
    "daily": "9c83e74aecebde0833cf82e879042eafcb545840e8f72de871aa2fe86e66e312",
    "orders": "f26bc845526c76f90624e378bc9344908af566118e33fc8e6325bd9c3cdd296b",
    "leaders": "0df22da06d8cd8791a237629a5e8a92f0d1c6290bb907fa66444bead86d154d7",
}
E, ANCHOR, GOLD = CONTROLS = ("c_weight", "ma_anchor_break", "ma_cross")
HALF, SHARED, RESERVE = COMBINED = ("half", "shared", "reserve")
ALL = CONTROLS + COMBINED
DETAILS = ("orders", "trades", "closed", "holdings", "open", "dividends")
FEES = ("commission", "transfer_fee", "stamp_tax", "slippage")
SCORING = ("strength", "pool_rank", "pool_size", "up5")
FILL_FIELDS = ("quantity fill_price amount commission transfer_fee stamp_tax total_fee "
               "cash_after position_after net_pnl net_return raw_open slippage "
               "entry_cost_total exit_proceeds_net dividend_income").split()


def require(ok, *context):
    if not ok:
        raise ValueError(" | ".join(map(str, context)))


def check(row, **expected):
    for field, ref in expected.items():
        value = row[field]
        if isinstance(ref, (int, D)):
            # 比例末位可能因除法与减法次序不同。金额、数量一律精确比较。
            ok = D(value) == ref
            if field in {"net_return", "turnover", "avg_hold", "gross_rate", "payoff"}:
                ok = ok or abs(D(value) - ref) < D("1e-22")
        else:
            ok = value == ref
        require(ok, row.get("year", "四期"), row.get("strategy", "全池"),
                row.get("date") or row.get("trade_date") or row.get("ex_date", ""),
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


def canonical_digest(records):
    """对字段和行分别排序再作摘要，兼容列次序、换行及 BOM 差异，数值文本须一致。"""
    lines = sorted(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in records)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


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


def read_tables(folder):
    stamp = {"closed": "exit_date", "daily": "date", "dividends": "ex_date", "holdings": "date",
             "sleeves": "date", "orders": "trade_date", "trades": "trade_date"}
    tables = {s: {} for s in ALL}
    for name in (*DETAILS, "attribution", "daily", "sleeves", "summary", "annual", "components", "windows", "conflicts"):
        for table in tables.values():
            table[name] = []
        for row in rows(folder / f"{name}.csv"):
            s = row["strategy"]
            require(s in tables, name, "未知账户", s)
            if name == "sleeves":
                require(s == HALF, "分账归属错误")
            if name in ("components", "windows", "attribution"):
                require(s in COMBINED, name, "只能计算组合账户")
            if name == "conflicts":
                require(s in (SHARED, RESERVE), s, "非共享户不能有冲突")
            if name in stamp:
                d = row[stamp[name]] or row.get("signal_date", "")
                require(d[:4] in PERIODS, name, "记录日期越界")
                check(row, year=d[:4])
            if name == "open":
                check(row, year="2026")
            if name in (*DETAILS, "components", "sleeves", "attribution"):
                require(row["owner"] in ((E, ANCHOR) if s in COMBINED else (s,)), s, name, "归属策略错误")
            tables[s][name].append(row)
    for name in ("daily", "orders"):
        original = ({k: v for k, v in row.items() if k not in ("owner", "e_positions", "anchor_positions")}
                    for s in CONTROLS for row in tables[s][name])
        require(canonical_digest(original) == REFERENCE[name], name, "三组对照与 #41 不一致")
    return tables


def rank_board(folder, daily, pools, leaders):
    raw = (folder / "ranks.csv").read_text(encoding="utf-8-sig").encode("utf-8-sig")
    require(hashlib.sha256(raw).hexdigest() == "8beb3e27aedab53f32d7b605eb7089c0d40316a5adbd68e55972e39af874d604",
            "全池排名与 #41 不同")
    top = {(r["date"], r["symbol"]): r for r in leaders}
    calendar = {r["date"]: int(r["pool_size"]) for r in daily}
    board = defaultdict(list)
    for r in rows(folder / "ranks.csv"):
        d, ticker = r["date"], r["symbol"]
        require(d in calendar and ticker in pools[d[:4]], d, ticker, "排名日期或标的不在池中")
        board[d].append((-D(r["score_reclaim"]), int(r["amount_rank"]), ticker, int(r["rank_reclaim"])))
    for d, count in calendar.items():
        ranked = sorted(board[d])
        require(len(ranked) == count == len({r[2] for r in ranked}), d, "有效池遗漏或重复")
        for place, (negative, _, ticker, reported) in enumerate(ranked, 1):
            require(place == reported, d, ticker, "原始强度、成交额与排名不符")
            if place <= 5:
                check(top.pop((d, ticker)), pool_rank=place, pool_size=count, strength=-negative)
    require(not top, "多余的榜单记录")
    print(f"{sum(calendar.values()):,} 条有效股日的全池排序与前五名一致")


def reference(folder, tables, days, drops, pools):
    """由 #41 冻结的每日前五重建反攻信号，另取各账户可见的突破候选。"""
    candidates = {}
    leaders = list(rows(folder / "leaders.csv"))
    require(canonical_digest(leaders) == REFERENCE["leaders"], "#41 榜单与原记录不一致")
    require(Counter(r["date"] for r in leaders) == Counter(dict.fromkeys(days, 5)), "前五缺行")
    rank_board(folder, tables[E]["daily"], pools, leaders)
    for r in leaders:
        key = r["date"], r["symbol"]
        yes = (D(r["c1"]) <= D(".97") * D(r["c2"]) and D(r["close_t"]) > D(r["c2"])
               and D(r["signal_amount"]) > D(r["prev_amount"]))
        check(r, qualified=int(yes), strength=D(r["close_t"]) / D(r["c1"]) - 1)
        if yes and key not in drops:
            candidates[key] = r
    anchors, quotes, prices = {}, {}, {}
    for data in tables.values():
        for h in data["holdings"]:
            mark = h["date"], h["symbol"]
            value = D(h["close"]), h["suspended"]
            require(value == prices.setdefault(mark, value), mark, "账户间收盘价或停牌标记不符")
        for o in data["orders"]:
            k = o["signal_date"], o["symbol"]
            if o["status"] == "filled":
                op = o["trade_date"], o["symbol"]
                price = D(o["raw_open"])
                require(price == quotes.setdefault(op, price), op, "账户间开盘价不符")
            if not initial(o):
                continue
            if o["owner"] == E:
                check(o, valid_window="1", held_at_signal="0")
                require(k in candidates, k, "反攻买单未在原榜前五通过形态筛选")
                check(o, trigger=E, **{f: candidates[k][f] for f in (
                    *SCORING, "signal_amount", "close_t", "c1", "c2", "high20", "avg_amount", "prev_amount")})
            else:
                trigger, reason = o["trigger"], o["reason"]
                require(trigger in ("golden", "extra", "both") and ("上穿" in reason) == (trigger != "extra")
                        and ("补充条件同时成立" in reason) == (trigger == "both")
                        and reason.startswith("前高突破") == (trigger == "extra"), o, "均线触发条件不符")
                if o["owner"] == ANCHOR:
                    signature = o["trigger"], o["signal_amount"], o["reason"]
                    require(signature == anchors.setdefault(k, signature), k, "突破买单依据不一致")
    extra = {(r["date"], r["symbol"]) for s in (SHARED, RESERVE) for r in tables[s]["conflicts"]
             if r["blocked"] == ANCHOR}
    return set(candidates), set(anchors) | extra


def check_signals(s, data, e_signals, anchor_signals, pool):
    """持有中的股票不加仓。冲突在次日可用现金和能否成交揭晓前即已解决。"""
    held = {(r["date"], r["symbol"]): r["owner"] for r in data["holdings"]}
    buys = {(r["signal_date"], r["symbol"]): r["owner"] for r in data["orders"] if initial(r)}
    exits = {(r["signal_date"], r["symbol"]) for r in data["orders"] if not initial(r)}
    exits.update((r["trade_date"], r["symbol"]) for r in data["orders"]
                 if not initial(r) and r["trade_date"] and r["position_after"] != "0")
    if s == HALF:
        for owner, candidates in ((E, e_signals), (ANCHOR, anchor_signals)):
            owned = {(r["date"], r["symbol"]) for r in data["holdings"] if r["owner"] == owner}
            queued = {(r["signal_date"], r["symbol"]) for r in data["orders"] if initial(r) and r["owner"] == owner}
            require(queued == candidates - owned, owner, "分账漏单或受另一子账影响")
        return
    if s in CONTROLS:
        if s != GOLD:
            require(set(buys) == (e_signals if s == E else anchor_signals) - held.keys(), s, "对照信号不一致")
        return
    conflicts = {(r["date"], r["symbol"]): r for r in data["conflicts"]}
    require(len(conflicts) == len(data["conflicts"]), s, "冲突记录重复")
    for k in e_signals | anchor_signals:
        if k in held:
            chosen = held[k]
            blocked = E if chosen == ANCHOR else ANCHOR
            require(k not in buys, s, k, "持仓中产生买单")
            if k not in (e_signals if blocked == E else anchor_signals):
                continue
            reason = "exit" if k in exits else "held"
        else:
            chosen = E if k in e_signals else ANCHOR
            require(buys.get(k) == chosen, s, k, "空仓双买未优先 E 或漏单")
            if k not in e_signals or k not in anchor_signals:
                continue
            blocked, reason = ANCHOR, "both"
        require(k in conflicts, s, k, "缺冲突记录")
        check(conflicts.pop(k), chosen=chosen, blocked=blocked, reason=reason, name=pool[k[1]])
    require(not conflicts, s, list(conflicts)[:3], "未能与已知候选匹配的冲突")


def initial(order):
    return order["side"] == "BUY"


def budget(order):
    """直接按预登记的五档表查原名次，非当日成功成交次序。"""
    if order["owner"] in (GOLD, ANCHOR):
        return D("0.10")
    if order["owner"] == E:
        place = int(order["pool_rank"])
        require(1 <= place <= 5, order, "全池名次无效")
        return D((24, 22, 20, 18, 16)[place - 1]) / 100
    raise ValueError("未知交易策略")


def queue(orders, days, pool, pools, drops):
    """核对从收盘到次日开盘的队列。卖单重试仍保留原信号与所有权。"""
    attempts = group(orders, "trade_date")
    index = {d: i for i, d in enumerate(days)}
    require(orders == [o for d in [*days, ""] for o in attempts.get((d,), [])], "委托顺序错误")
    for k, events in group(orders, "signal_date", "symbol").items():
        d, symbol = k
        require(d in index and symbol in pools[d[:4]], k, "信号不在该年可交易范围")
        first = events[0]
        check(first, name=pool[symbol])
        if initial(first):
            require(len(events) == 1 and k not in drops, k, "买单重试或年末调出前买入")
            check(first, target_weight=budget(first), exit_type="")
        else:
            check(first, side="SELL", trigger="exit", rank="", target_weight="")
            if first["exit_type"] == "rebalance":
                require(k in drops, k, "非调出日强制卖出")
            if events[-1]["trade_date"] and events[-1]["trade_date"] != days[-1]:
                check(events[-1], status="filled", position_after=0)
        for j, e in enumerate(events):
            check(e, **{f: first[f] for f in ("side", "reason", "owner", "trigger", "signal_amount", "name")})
            if j:
                require(events[j - 1]["position_after"] != "0", e, "清仓后仍有卖单")
            if d == days[-1]:
                require(not j, e)
                check(e, status="end", trade_date="")
            else:
                check(e, trade_date=days[index[d] + j + 1])
                require(e["status"] in ("filled", "rejected", "squeezed"), e)
            if e["status"] != "filled":
                check(e, **dict.fromkeys(FILL_FIELDS, ""))
    for (d,), entries in attempts.items():
        sells = sorted((o for o in entries if not initial(o)), key=lambda o: o["symbol"])
        buys = sorted((o for o in entries if initial(o)),
                      key=lambda o: (0, int(o["pool_rank"])) if o["owner"] == E
                      else (1, -D(o["signal_amount"]), o["symbol"]))
        require(entries == sells + buys and len(entries) == len({o["symbol"] for o in entries}),
                d, "重复委托或卖出、E、突破先后顺序不符")
        for rank, o in enumerate(buys, 1):
            check(o, rank=rank)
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


def execute(order, book, cash, equity, tomorrow, full):
    symbol, day = order["symbol"], order["trade_date"]
    sell = order["side"] == "SELL"
    require((symbol in book) == (not initial(order)), order, "委托与持仓不符")
    if initial(order) and full:
        check(order, status="squeezed")
        if order["strategy"] in (SHARED, RESERVE):
            check(order, detail="组合名额已满" if len(book) == 10 else "该策略名额已满")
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


def check_close(out, buy, sale, timeline, charged):
    """按真正的卖出日期归属平仓。跨年持有天数连续，分批卖出按成本分摊买方费用。"""
    days = timeline[sale["trade_date"]] - timeline[buy["trade_date"]]
    delay = timeline[sale["trade_date"]] - timeline[sale["signal_date"]] - 1
    require(days > delay >= 0, sale, "T+1 或重试延迟不符")
    check(out, owner=buy["owner"], entry_signal=buy["signal_date"], entry_date=buy["trade_date"],
          add_date="", add_price="", add_quantity="", peak_close=sale["peak_close"], low5=sale["low5"],
          entry_aligned=sale["entry_aligned"], exit_close=sale["close_t"],
          entry_rank=buy["rank"], entry_price=buy["fill_price"], entry_quantity=buy["quantity"],
          entry_reason=buy["reason"], exit_signal=sale["signal_date"], exit_date=sale["trade_date"],
          exit_price=sale["fill_price"], exit_reason=sale["reason"], hold_days=days, delay_days=delay,
          **{f: buy[f] for f in SCORING},
          **{f: sale[f] for f in ("name", "symbol", "quantity", "exit_type", "entry_cost_total", "exit_proceeds_net",
                                  "dividend_income", "net_pnl", "net_return")})
    cost = D(sale["entry_cost_total"])
    basis, fee, slip = charged
    require(0 < cost <= basis and (cost == basis) == (sale["position_after"] == "0"), sale)
    entry_fee = fee if cost == basis else money(fee * cost / basis)
    entry_slip = slip if cost == basis else money(slip * cost / basis)
    fees = entry_fee + D(sale["total_fee"])
    slippage = entry_slip + D(sale["slippage"])
    check(out, fees=fees, slippage=slippage, cost_rate=(fees + slippage) / cost,
          gross_rate=(D(sale["net_pnl"]) + fees + slippage) / cost)
    return basis - cost, fee - entry_fee, slip - entry_slip


def check_exit(h, sale, buy, dropped, pending):
    if dropped and not pending:
        require(sale, h, "调出前未发起清仓")
    forced = sale and sale["exit_type"] == "rebalance"
    require(not forced or (dropped and not pending), h, "错误地强制清仓")
    if pending:
        require(not sale, h, "待卖时重复发单")
    if h["owner"] != E:
        if sale and not forced:
            require("下穿" in sale["reason"] or sale["reason"].startswith("触发止损"), sale, "均线退出原因不符")
        return
    if pending:
        return
    current, entry = D(h["close"]), D(h["entry_aligned"])
    if h["entry_date"] == h["date"]:
        require(abs(entry - D(buy["fill_price"])) < D("1e-20"), h, "可比买价不符")
    low = min(D(h[f"prior{i}"]) for i in range(1, 6))
    check(h, low5=low)
    why = "scratch" if current <= entry else ("floor" if current < low else "")
    require(bool(why) == (bool(sale) and not forced), h, "反攻未按首次触发条件卖出")
    if why:
        check(sale, exit_type=why, held_at_signal=h["hold_days"], close_t=current, low5=low, entry_aligned=entry)


def audit_book(s, data, days, pool, pools, drops, daily, capital):
    """单资金池逐日核算所有权、买卖队列、应收、可卖股份、持仓市值及净值。"""
    require([r["date"] for r in daily] == days, s, "缺日或重复")
    orders = data["orders"]
    require(data["trades"] == [o for o in orders if o["status"] == "filled"], s, "成交明细与订单不一致")
    timeline = {d: i for i, d in enumerate(days)}
    attempts = queue(orders, days, pool, pools, drops)
    signals = {(o["signal_date"], o["symbol"]): o for o in orders if not initial(o)}
    marks = group(data["holdings"], "date")
    actions, payments = schedule(data["dividends"], days)
    cash = equity = peak = capital
    receivable = realized = D(0)
    book, history, buys, charged = {}, {}, {}, {}
    pending = set()
    closed = {(r["exit_date"], r["symbol"]): r for r in data["closed"]}
    require(len(closed) == len(data["closed"]), s, "重复平仓")
    for i, row in enumerate(daily):
        day = days[i]
        tomorrow = days[i + 1] if i + 1 < len(days) else "9999-12-31"
        for event in actions[day]:
            check(event, owner=buys[event["symbol"]]["owner"])
        entitled = sum((entitle(e, book, history) for e in actions[day]), D(0))
        paid = payments[day]
        cash += paid
        receivable += entitled - paid
        require(receivable >= 0, day, "派息超过应收")
        counts = Counter()
        for o in attempts.pop((day,), []):
            sym, owner = o["symbol"], o["owner"]
            if not initial(o):
                check(o, owner=buys[sym]["owner"])
            cap = 5 if owner == E or s == RESERVE else 10
            full = len(book) >= 10 or sum(b["owner"] == owner for b in buys.values()) >= cap
            cash = execute(o, book, cash, equity, tomorrow, full)
            counts[o["side"], o["status"]] += 1
            if o["status"] != "filled":
                continue
            if initial(o):
                buys[sym] = o
                fee = D(o["total_fee"])
                charged[sym] = D(o["amount"]) + fee, fee, D(o["slippage"])
            else:
                realized += D(o["net_pnl"])
                charged[sym] = check_close(closed.pop((day, sym)), buys[sym], o, timeline, charged[sym])
                if sym not in book:
                    del buys[sym]
                    pending.discard(sym)
        held = marks.pop((day,), [])
        market, history[day] = mark(day, book, held, 10)
        for h in held:
            symbol = h["symbol"]
            buy = buys[symbol]
            check(h, name=pool[symbol], owner=buy["owner"], entry_date=buy["trade_date"],
                  hold_days=i - timeline[buy["trade_date"]] + 1)
            k = day, symbol
            sale = signals.pop(k, None)
            check_exit(h, sale, buy, k in drops, symbol in pending)
            if sale:
                check(sale, owner=buy["owner"])
                pending.add(symbol)
        equity = cash + receivable + market
        floating = market + sum(lot.income - lot.cost for lots in book.values() for lot in lots)
        require(equity == capital + realized + floating, day, s, "已平未平损益与权益不符")
        peak = max(peak, equity)
        check(row, cash=cash, receivable=receivable, market_value=market, equity=equity, nav=equity / capital,
              drawdown=equity / peak - 1, positions=len(book), usage=market / equity, paid=paid, entitled=entitled,
              buys=counts["BUY", "filled"], sells=counts["SELL", "filled"], squeezed=counts["BUY", "squeezed"])
    for o in attempts.pop(("",), []):
        require((o["symbol"] in book) != initial(o), o, "末日意图与持仓不符")
    require(not any((signals, marks, attempts, closed)), s, "存在游离记录")
    check_open(data["open"], data["holdings"], book, days[-1], floating)
    for op in data["open"]:
        check(op, owner=buys[op["symbol"]]["owner"])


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


def total(records, field):
    return sum((D(r[field]) for r in records), D(0))


def payoffs(exits):
    pnl = [D(r["net_pnl"]) for r in exits]
    wins, losses = [v for v in pnl if v > 0], [v for v in pnl if v < 0]
    return dict(wins=len(wins), closed=len(exits), win_rate=D(len(wins)) / len(exits) if exits else "",
                payoff=(sum(wins) / len(wins)) / (-sum(losses) / len(losses)) if wins and losses else "")


def costs(fills):
    items = {k: total(fills, k) for k in FEES}
    return dict(**items, costs=sum(items.values()), trades=len(fills))


def check_period(row, daily, orders, fills, exits, capital):
    peak, worst = capital, D(0)
    for r in daily:
        equity = D(r["equity"])
        peak = max(peak, equity)
        worst = min(worst, equity / peak - 1)
    turnover = total(fills, "amount") / 2 / (total(daily, "equity") / len(daily))
    empty = sum(r["positions"] == "0" for r in daily)
    check(row, days=len(daily), initial_cash=capital, end_equity=equity, net_pnl=equity - capital,
          net_return=equity / capital - 1, max_drawdown=worst, turnover=turnover,
          avg_hold=total(exits, "hold_days") / len(exits) if exits else "",
          empty_ratio=D(empty) / len(daily), costs=costs(fills)["costs"], trades=len(fills),
          **friction(orders, fills, exits), **payoffs(exits))
    return equity, worst


BANDS = ("lt_m10", "m10_m5", "m5_m3", "m3_zero", "flat", "zero_3", "p3_5", "p5_10", "ge10")


def assign_band(trade):
    # 以分为单位的损益直接交叉相乘，避免用展示百分数判边界。
    amount, cost = D(trade["net_pnl"]) * 100, D(trade["entry_cost_total"])
    if amount == 0:
        return "flat"
    if amount < 0:
        return BANDS[sum(amount >= b * cost for b in (-10, -5, -3))]
    return BANDS[5 + sum(amount >= b * cost for b in (3, 5, 10))]


def check_totals(s, data, pools):
    summary, = data["summary"]
    daily, orders, fills, exits = (data[k] for k in ("daily", "orders", "trades", "closed"))
    end, worst = check_period(summary, daily, orders, fills, exits, INITIAL)
    check(summary, **costs(fills), empty_days=sum(r["positions"] == "0" for r in daily),
          closed_pnl=total(exits, "net_pnl"), open_pnl=total(data["open"], "net_pnl"),
          end_positions=len(data["open"]))
    winners = sorted((t for t in exits if D(t["net_pnl"]) > 0), key=lambda t: (
        -D(t["net_pnl"]), t["symbol"], t["entry_date"], t["exit_date"]))
    top = {id(t): i for i, t in enumerate(winners[:5], 1)}
    for t in exits:
        check(t, top5_rank=top.get(id(t), ""), band=assign_band(t))
    require(end == INITIAL + D(summary["closed_pnl"]) + D(summary["open_pnl"]), s, "权益与已平未平不符")
    require(Counter(r["year"] for r in data["annual"]) == Counter(PERIODS.keys()), s, "年度重复或遗漏")
    opening = INITIAL
    for row in sorted(data["annual"], key=lambda r: r["year"]):
        year = row["year"]
        check(row, symbols=len(pools[year]))
        parts = [[r for r in records if r["year"] == year] for records in (daily, orders, fills, exits)]
        opening, _ = check_period(row, *parts, opening)
    require(opening == end, s, "年度权益与连续账本不符")
    print(f"{s} 期末权益 {end:,.2f} 元，全程最大回撤 {worst:.2%}，成交 {len(fills):,} 笔")
    return end, worst


def owned(data, owner):
    return {key: [r for r in data[key] if r["owner"] == owner] for key in DETAILS}


def attribution(data, days, owner):
    """逐日买卖现金净额、除权取得股息与持股市值变动重建净贡献，实际到账不再计作收益。"""
    delta, on_market = Counter(), set()
    legs = owned(data, owner)
    trades, orders, closed, opened = (legs[k] for k in ("trades", "orders", "closed", "open"))
    for t in trades:
        delta[t["trade_date"]] += (-1 if initial(t) else 1) * D(t["amount"]) - D(t["total_fee"])
    actions, _ = schedule(legs["dividends"], days)
    for d, events in actions.items():
        delta[d] += total(events, "gross_cash_amount")
    market = Counter()
    for h in legs["holdings"]:
        market[h["date"]] += D(h["market_value"])
        on_market.add(h["date"])
    previous = accumulated = D(0)
    series = [r for r in data["attribution"] if r["owner"] == owner]
    require([r["date"] for r in series] == days, owner, "归属日期遗漏或重复")
    for r in series:
        d = r["date"]
        check(r, cash_flow=delta[d], market_value=market[d])
        delta[d] += market[d] - previous
        previous = market[d]
        accumulated += delta[d]
        check(r, net_pnl=delta[d], cumulative_pnl=accumulated)
    net = sum(delta.values(), D(0))
    realized, floating = total(closed, "net_pnl"), total(opened, "net_pnl")
    require(net == realized + floating, owner, "逐日贡献与已平未平损益不符")
    component, = (r for r in data["components"] if r["owner"] == owner)
    check(component, net_pnl=net, closed_pnl=realized, open_pnl=floating, contribution=net / INITIAL,
          **costs(trades), **payoffs(closed), buys=sum(initial(t) for t in trades),
          signals=sum(initial(o) for o in orders), squeezed=sum(o["status"] == "squeezed" for o in orders),
          rejected=sum(o["status"] == "rejected" and initial(o) for o in orders),
          lot_rejections=friction(orders, trades, closed)["lot_rejections"], holding_days=len(on_market))
    return delta


def check_windows(data, days, windows):
    e, anchor = (attribution(data, days, owner) for owner in (E, ANCHOR))
    balance = INITIAL
    invested = set()
    for row in data["daily"]:
        d = row["date"]
        balance += e[d] + anchor[d]
        check(row, equity=balance)
        if int(row["positions"]):
            invested.add(d)
    require(Counter(r["window"] for r in data["windows"]) == Counter(windows.keys()), "观察区间重复或缺失")
    for row in data["windows"]:
        selected = windows[row["window"]]
        x, y = (sum(piece[d] for d in selected) for piece in (e, anchor))
        check(row, days=len(selected), invested_days=len(selected & invested), net_pnl=x + y, e_pnl=x, anchor_pnl=y)


def audit_half(data, days, pool, pools, drops):
    sleeves = {}
    for owner in (E, ANCHOR):
        series = [r for r in data["sleeves"] if r["owner"] == owner]
        audit_book(HALF, owned(data, owner), days, pool, pools, drops, series, INITIAL / 2)
        sleeves[owner] = series
    peak = INITIAL
    for a, b, row in zip(*sleeves.values(), data["daily"], strict=True):
        fields = ("equity", "cash", "receivable", "market_value", "paid", "entitled",
                  "positions", "buys", "sells", "squeezed")
        totals = {k: D(a[k]) + D(b[k]) for k in fields}
        equity = totals["equity"]
        peak = max(peak, equity)
        check(row, **totals, nav=equity / INITIAL, drawdown=equity / peak - 1, usage=totals["market_value"] / equity)
        check(a, pool_size=row["pool_size"])
        check(b, pool_size=row["pool_size"])


def verdict(row, result, reference):
    # 以原始精度比较。显示为 −30.45% 的两个回撤不一定相等。
    higher = result[0] > reference[0]
    safer = result[1] >= reference[1]
    outcome = "通过" if higher and safer else ("风险换收益" if higher else "未通过")
    check(row, beats_equity=int(higher), dd_ok=int(safer), verdict=outcome)


def check_comparison(folder, tables, pool):
    """以 E 实际成交的并集确定必备行，逐边核对状态和成交额。"""
    keyed, filled = {}, {}
    for s in (E, *COMBINED):
        keyed[s] = {(o["signal_date"], o["symbol"]): (o["status"], o["quantity"], o["amount"])
                    for o in tables[s]["orders"] if initial(o) and o["owner"] == E}
        filled[s] = {k for k, v in keyed[s].items() if v[0] == "filled"}
        for c in tables[s]["conflicts"]:
            if c["blocked"] == E:
                key = c["date"], c["symbol"]
                require(key not in keyed[s], s, key, "冲突与已排队的 E 买单重复")
                keyed[s][key] = c["reason"], "", ""
    pending = {(s, k) for s in COMBINED for k in filled[E] | filled[s]}
    count = len(pending)
    for row in rows(folder / "comparison.csv"):
        s, k = row["strategy"], (row["signal_date"], row["symbol"])
        require((s, k) in pending, s, k, "E 成交对照重复或无对应成交")
        pending.remove((s, k))
        check(row, name=pool[k[1]])
        for prefix, book in (("control", E), ("plan", s)):
            for field, value in zip(("status", "qty", "amount"), keyed[book].get(k, ("absent", "", ""))):
                check(row, **{f"{prefix}_{field}": value})
    require(not pending, "E 成交对照缺失")
    print(f"{count} 条 E 成交对照的状态、数量与金额一致。")


def verify(folder=DEFAULT):
    folder = Path(folder)
    pools = {year: read_inventory(folder / "inputs", year) for year in PERIODS}
    pool = {k: v for y in reversed(PERIODS) for k, v in pools[y].items()}
    tables = read_tables(folder)
    daily = tables[E]["daily"]
    days = [r["date"] for r in daily]
    for year in PERIODS:
        payload = "".join(d + "\n" for d in days if d[:4] == year)
        require(hashlib.sha256(payload.encode()).hexdigest() == CALENDAR_SHA[year], year, "日历错误")
    drops = {(d, sy) for d, n in zip(days, days[1:]) if d[:4] != n[:4]
             for sy in pools[d[:4]].keys() - pools[n[:4]].keys()}
    windows = {"idle": {r["date"] for r in daily if r["positions"] == "0"},
               "sep2024": {d for d in days if d.startswith("2024-09")}}
    require(len(windows["idle"]) == 401 and len(windows["sep2024"]) == 19
            and windows["sep2024"] <= windows["idle"], "E 原账户空仓区间不符")
    candidates = reference(folder, tables, days, drops, pools)
    results = {}
    for s, data in tables.items():
        summary, = data["summary"]
        check_signals(s, data, *candidates, pool)
        holds = Counter((h["date"], h["owner"]) for h in data["holdings"])
        require([r["date"] for r in data["daily"]] == days, s, "日历不符")
        for d, ref, row in zip(days, daily, data["daily"], strict=True):
            check(row, pool_size=ref["pool_size"], e_positions=holds[d, E], anchor_positions=holds[d, ANCHOR])
        if s == HALF:
            audit_half(data, days, pool, pools, drops)
        else:
            audit_book(s, data, days, pool, pools, drops, data["daily"], INITIAL)
        results[s] = check_totals(s, data, pools)
        if s in COMBINED:
            check_windows(data, days, windows)
            verdict(summary, results[s], results[E])
        else:
            check(summary, beats_equity="", dd_ok="", verdict="")
    check_comparison(folder, tables, pool)
    print("全部六户、跨年交易、两笔 5 万元分账、归属贡献及裁决核对通过。")


if __name__ == "__main__":
    verify(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT)
