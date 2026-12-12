"""只用标准库复核 #26 候选规则、逐笔订单、平仓、胜率归因、账户、曲线与裁决。

依据报表披露的数据核账。完整性对照为 #11、#19 的冻结结果。验证未披露的行情、
候选是否漏发信号及全部持仓日的原始估值需要用冻结快照重跑。
"""

import csv
import hashlib
import json
from html.parser import HTMLParser
import statistics as st
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue26_dual"
BASE, REF = "ma_cross", "ma_anchor_break"
TESTS = ("anchor_roll", "anchor_rebound", "anchor_stall")
KEYS = (BASE, REF, *TESTS)
TRIGGERS = ("golden", "extra", "both", "rebound")
CASH = D(100000)
# 清单 SHA-256 去除 BOM、统一 LF。日历每行 ISO 日期，保留最后一个 LF。
SAMPLES = {
    "2025": (351, "57abdcc6b941224b237fc650f101ef4e32b012f0bd006148dc96e7156e77bed6",
             "d430486d2ef8e0e61914bc4f65a528f5934276fd60fe1e359b6dc48122f42b77"),
    "2026": (242, "43bf25d4f7e55338d0755e548709995e7ece95ca730ad5ec1c355510656597b2",
             "663288a4be93855eca4a3ba948b6a97dde571ea774302425cf0129d909d2b8df"),
}
# #19 (212b0ed5) 双对照，分别来自 accounts.csv 的 代码,账本摘要 和年度 nav 的 日期,总权益分。
CONTROL = {
    ("2025", BASE): ("59b076d6021b7a40c3f2a7840808e90d94a3e163cc37e78e1048417099932d1a",
                     "e872dc86e9a124d9c0d00b6fc28461d6afd5153e5d07eb52b74fa41700e8d2e4"),
    ("2025", REF): ("92af70cafa2133c83abfa73d90b27855f2cd09f4b1c08cbddb1f70baae61475e",
                    "d164bcdf030ff47c8794ce95ea3a8e2faf454c6afd8aeecc7022ea8af1daf7e0"),
    ("2026", BASE): ("430e1f6e72e0526a11bb34a3aa799457e0beecb22632ef9744a5af6347a7087f",
                     "57fe521319e7491f4de9c9a7f79e71a44c5888d09bac34a120e3d02860edab2d"),
    ("2026", REF): ("30b82519afd99d6d10279f6651842e36cf428e3ee32ec05303e5f0a0509a018a",
                    "77b347a5a937de1ebad60c81705777e583450c659761f6897b34dcf90c9b5fc4"),
}


def digest(lines):
    return hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()


def read(folder, name):
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as stream:
        data = csv.DictReader(stream, strict=True)
        assert data.fieldnames and len(data.fieldnames) == len(set(data.fieldnames)), (name, "缺表头或重复列")
        for row in data:
            assert None not in row and None not in row.values(), (name, "列数异常")
            yield row


def groups(rows, *keys):
    result = defaultdict(list)
    for row in rows:
        result[tuple(row[k] for k in keys)].append(row)
    return result


def check(row, **values):
    for key, expected in values.items():
        v = row[key]
        if isinstance(expected, float):
            correct = abs(float(v) - expected) < 1e-12
        elif isinstance(expected, (int, D)):
            correct = D(v) == expected
        else:
            correct = v == ("" if expected is None else expected)
        assert correct, (row.get("year"), row.get("strategy"), row.get("code"), row.get("signal_date"),
                         key, "报表", v, "应为", expected)


def fees(price, shares, selling):
    def fee(rate):
        return (price * shares * D(rate)).quantize(D("0.01"), rounding=ROUND_HALF_UP)

    return max(D(5), fee("0.0003")) + fee("0.00001") + (fee("0.0005") if selling else D(0))


def signal_rule(e):
    """按信号日可比价格复算金叉、突破和三项改动。只对已有信号核对，不补造缺失日。"""
    key, side = e["strategy"], e["side"]
    valid = e["valid_window"] == "1"
    assert e["valid_window"] in ("0", "1")
    prices = [D(e[k]) for k in ("c5", "c4", "c3", "c2", "c1", "close_t")]
    before, last = prices[-2:]
    ma5, ma20, p5, p20, f5, f20 = (D(e[k]) for k in
                                   ("ma5", "ma20", "prev_ma5", "prev_ma20", "flat_ma5", "flat_ma20"))
    check(e, ma5=sum(prices[1:]) / 5, prev_ma5=sum(prices[:-1]) / 5,
          flat_ma5=(sum(prices[1:-1]) + before) / 5)
    # 表中只有 20 日窗口移入和移出的价格。长均线按均值递推式核对，容忍 Decimal 末位舍入。
    for incoming, current in ((last, ma20), (before, f20)):
        assert abs((current - p20) * 20 - (incoming - D(e["c20"]))) < D("1e-20")
    if valid:
        check(e, avg_amount=D(e["total_amount"]) / 20)
    if side == "BUY":
        check(e, holding_days=0, entry_aligned=None)
        golden = p5 <= p20 and ma5 > ma20
        extra = key != BASE and valid and last > D(e["high20"]) and D(e["amount"]) > D(e["avg_amount"])
        rebound = (key == "anchor_rebound" and not golden and not extra and valid
                   and p5 > p20 and ma5 > ma20 and p20 <= before <= p5
                   and D(e["prev_amount"]) < D(e["avg_amount"]) and last > ma5)
        assert golden or extra or rebound, (key, e["code"], e["signal_date"], "缺少入场依据")
        trigger = "rebound" if rebound else "both" if golden and extra else "extra" if extra else "golden"
        blocked = key == "anchor_roll" and trigger == "golden" and f5 > f20
        assert blocked == (e["status"] == "blocked")
        check(e, trigger=trigger, rule_action="roll_block" if blocked else "rebound" if rebound else "")
    else:
        entry = D(e["entry_aligned"])
        assert entry > 0 and int(e["holding_days"]) > 0
        original = last <= D("0.92") * entry or (p5 >= p20 and ma5 < ma20)
        stall = (key == "anchor_stall" and not original and int(e["holding_days"]) == 5
                 and max(prices[1:]) <= entry)
        assert original or stall, (key, e["code"], e["signal_date"], "缺少退出依据")
        check(e, trigger="exit", weight=None, rule_action="stall" if stall else "")


def check_buy(e, totals):
    key, status, trigger = e["strategy"], e["status"], e["trigger"]
    count = totals[trigger]
    if status == "occupied":
        assert key in TESTS and trigger != "rebound"
        count["occupied_count"] += 1
        return
    if status == "blocked":
        assert key == "anchor_roll" and trigger == "golden"
        count["blocked_count"] += 1
        return
    check(e, weight=D("0.50"))
    count["buy_signals"] += 1
    count[{"filled": "buy_count", "rejected": "buy_rejected", "end": "buy_end"}[status]] += 1


def account(r, signals, closed, days, totals, ref_days):
    """按实际买入日关联订单和分批平仓，买单不重试，卖单逐日原意图重试。"""
    key, code = r["strategy"], r["code"]
    if r["status"] != "success":
        assert not signals and not closed and r["reason_detail"]
        assert not any(v for k, v in r.items() if k not in
                       ("year", "strategy", "code", "name", "status", "reason_code", "reason_detail"))
        return
    attempts, buys, sells = defaultdict(list), {}, {}
    rejects = Counter()
    issued, occupied = [], []
    total_fees = D(0)
    for e in signals:
        day, status, side = e["signal_date"], e["status"], e["side"]
        assert day in days and e["reason"] and side in ("BUY", "SELL") and e["name"] == r["name"]
        if status != "occupied":
            signal_rule(e)
        if side == "BUY":
            check_buy(e, totals)
        if status in ("occupied", "blocked"):
            assert side == "BUY"
            assert not any(e[k] for k in ("trade_date", "attempt", "price", "fee", "reject_code", "quantity"))
            if status == "occupied":
                occupied.append(e)
            continue
        prior = attempts[day, side]
        if prior:
            assert side == "SELL" and prior[-1]["status"] == "rejected" and prior[-1]["reason"] == e["reason"]
        elif side == "BUY":
            issued.append(e)
        i = days.index(day) + 1 + len(prior)
        prior.append(e)
        check(e, attempt=len(prior), trade_date=days[i] if i < len(days) else "")
        assert status in ("filled", "rejected", "end") and (status == "end") == (i == len(days))
        assert bool(e["reject_code"]) == bool(e["reject_detail"]) == (status == "rejected")
        if status != "filled":
            assert not any(e[k] for k in ("fee", "quantity", "price"))
            if status == "rejected":
                rejects[e["reject_code"]] += 1
            continue
        n, price, opening = int(e["quantity"]), D(e["price"]), D(e["raw_open"])
        assert n > 0 and price > 0 and (side == "SELL" or n % 100 == 0)
        assert 0 <= (price - opening) * (1 if side == "BUY" else -1) <= D("0.01")
        check(e, fee=fees(price, n, side == "SELL"))
        total_fees += D(e["fee"])
        fills = buys if side == "BUY" else sells
        assert e["trade_date"] not in buys and e["trade_date"] not in sells
        fills[e["trade_date"]] = e

    buy_days = {e["signal_date"] for e in issued}
    sell_days = {d for d, side in attempts if side == "SELL"}
    blocked = [e["signal_date"] for e in signals if e["status"] == "blocked"]
    assert len(buy_days) == len(issued) and not (buy_days & sell_days)
    assert len(blocked) == len(set(blocked)) and not set(blocked) & buy_days
    if key == REF:
        ref_days[code] = {e["signal_date"]: e for e in issued}
    if key in TESTS:
        missing = set(ref_days[code]) - buy_days - set(blocked)
        assert sorted(missing) == sorted(e["signal_date"] for e in occupied), (key, code, "占用不符")
        for event in occupied:
            actual = ref_days[code][event["signal_date"]]
            check(event, **{f: actual[f] for f in ("trigger", "valid_window", "close_t", "c4", "c3", "c2",
                                                   "c1", "amount", "prev_amount", "high20", "avg_amount")})
    assert len(sells) == len(closed)
    by_entry = groups(closed, "entry_date")
    assert set(by_entry) <= {(day,) for day in buys}
    wins = 0
    for t, (end, sale) in zip(sorted(closed, key=lambda c: c["exit_date"]), sorted(sells.items()), strict=True):
        start = t["entry_date"]
        assert start <= sale["signal_date"] < end
        check(t, exit_date=end, quantity=sale["quantity"], name=r["name"], symbol=code)
        proceeds = D(sale["quantity"]) * D(sale["price"]) - D(sale["fee"])
        cost, dividend = D(t["entry_cost_total"]), D(t["dividend_income"])
        pnl = proceeds + dividend - cost
        assert cost > 0 and dividend >= 0
        check(t, exit_proceeds_net=proceeds, net_pnl=pnl, net_return=float(pnl / cost))
        trigger = totals[buys[start]["trigger"]]
        trigger["closed_trade_count"] += 1
        trigger["closed_trade_wins"] += int(pnl > 0)
        trigger["net_pnl"] += pnl
        wins += pnl > 0
    holding = int(r["final_shares"]) > 0
    ends = {}
    for start, buy in buys.items():
        parts = by_entry[start,]
        cost = sum(D(t["entry_cost_total"]) for t in parts)
        basis = D(buy["quantity"]) * D(buy["price"]) + D(buy["fee"])
        if holding and start == max(buys):
            assert cost < basis
            ends[start] = "9999-12-31"
        else:
            assert cost == basis
            ends[start] = max(t["exit_date"] for t in parts)
    def held(day):
        return sum(start <= day < end for start, end in ends.items())

    assert all(held(d) == 0 for d in buy_days.union(blocked))
    assert all(held(d) == 1 for d in buys)
    assert all(held(d) == 1 for d in sell_days.union(e["signal_date"] for e in occupied))
    stalls = set()
    for day in sell_days:
        start, = (first for first, last in ends.items() if first <= day < last)
        duration = days.index(day) - days.index(start) + 1
        original = attempts[day, "SELL"][0]
        for attempt in attempts[day, "SELL"]:
            check(attempt, holding_days=duration, rule_action=original["rule_action"])
        last_attempt = attempts[day, "SELL"][-1]
        if last_attempt["status"] == "rejected":
            assert last_attempt["trade_date"] == days[-1], (key, code, day, "卖出受阻后缺少重试")
        if original["rule_action"] == "stall":
            stalls.add(day)
    assert held(days[-1]) == int(holding)
    causes = Counter(e["trigger"] for e in issued)
    assert len(sell_days) + len(buy_days) == len(attempts)
    check(r, buy_signals=len(issued), sell_signals=len(sell_days), trade_count=len(sells) + len(buys),
          buy_count=len(buys), sell_count=len(sells), total_fees=total_fees, rejection_count=rejects.total(),
          limit_up_rejects=rejects["LIMIT_UP_OPEN"], limit_down_rejects=rejects["LIMIT_DOWN_OPEN"],
          first_signal=issued[0]["signal_date"] if issued else "",
          first_reason=issued[0]["reason"] if issued else "未发买单",
          occupied_count=len(occupied), first_occupied=occupied[0]["reason"] if occupied else "",
          blocked_count=len(blocked), golden_only=causes["golden"],
          stall_count=len(stalls), rebound_count=causes["rebound"],
          extra_only=causes["extra"], both_count=causes["both"],
          fallback_count=sum(e["valid_window"] == "0" for e in issued),
          closed_trade_count=len(closed), closed_trade_wins=wins, win_rate=wins/len(closed) if closed else None,
          net_return=float(D(r["final_equity"]) / CASH - 1))
    assert 0 <= D(r["max_drawdown"]) <= 1 and 0 <= D(r["mean_exposure"]) <= 1
    if not buys:
        check(r, final_equity=CASH, max_drawdown=0, final_shares=0, mean_exposure=0)


def paired(pair_rows, attribution, events, trades, ref, cur):
    """从成交和已平仓明细重新做全外连接，不使用配对表中的键推导分母。"""
    by_entry = {}
    filled = {(e["strategy"], e["code"], e["side"], e["trade_date"]): e
              for e in events if e["status"] == "filled"}
    for (strategy, code, day), parts in groups(trades, "strategy", "code", "entry_date").items():
        for i, t in enumerate(sorted(parts, key=lambda v: v["exit_date"]), 1):
            by_entry.setdefault((code, day, i), {})[strategy] = t
    current = cur["strategy"]
    rows = groups(pair_rows, "code", "entry_date", "part")
    changes = defaultdict(Counter)
    labels = {"win": "盈", "loss": "亏", "flat": "平"}
    for (code, day, part), match in by_entry.items():
        r, = rows.pop((code, day, str(part)))
        states, amount = [], []
        for prefix, key in (("ref", REF), ("cur", current)):
            buy = filled.get((key, code, "BUY", day))
            if key in match:
                t = match[key]
                pnl, end = D(t["net_pnl"]), t["exit_date"]
                state = "win" if pnl > 0 else "loss" if pnl < 0 else "flat"
                check(r, **{prefix + "_reason": filled[key, code, "SELL", end]["reason"]})
            else:
                pnl, end = None, ""
                state = "absent" if not buy else "partial" if key in by_entry[code, day, 1] else "open"
                assert r[prefix + "_reason"]
            check(r, **{prefix + "_state": state, prefix + "_exit": end, prefix + "_pnl": pnl})
            states.append(state)
            amount.append(pnl or D(0))
        a, b = states
        if a not in labels:
            label = {"absent": "仅候选", "open": "参照未平·候选", "partial": "候选多笔·"}[a] + labels[b]
        elif b not in labels:
            label = {"absent": "仅参照", "open": "候选未平·参照", "partial": "参照多笔·"}[b] + labels[a]
        else:
            label = "同买" + ("均" + labels[a] if a == b else labels[a] + "转" + labels[b])
        delta = amount[1] - amount[0]
        check(r, name=next(iter(match.values()))["name"], category=label, delta_pnl=delta)
        changes[label].update(dict(pairs=1, ref_closed=int(a in labels), cur_closed=int(b in labels),
                                   ref_wins=int(a == "win"), cur_wins=int(b == "win"), delta_pnl=delta))
    assert not rows, (current, "额外的配对记录")
    m, n = int(ref["closed_trade_count"]), int(cur["closed_trade_count"])
    ref_wins = int(ref["closed_trade_wins"])
    total = Fraction()
    classes = groups(attribution, "category")
    for label, counts in changes.items():
        row, = classes.pop((label,))
        contribution = None
        if m and n:
            wins = counts["cur_wins"] - counts["ref_wins"]
            count = counts["cur_closed"] - counts["ref_closed"]
            value = (wins - Fraction(ref_wins, m) * count) / n
            contribution = D(value.numerator) / value.denominator
            total += value
        check(row, **counts, contribution=contribution)
    assert not classes and sum(r["delta_pnl"] for r in changes.values()) == D(cur["delta_closed_pnl"])
    if m and n:
        assert total == Fraction(int(cur["closed_trade_wins"]), n) - Fraction(ref_wins, m)


def summarize(s, rows, ref, realized, ref_realized, dist, trades):
    ok = sorted((r for r in rows if r["status"] == "success"), key=lambda r: r["code"])
    n = len(ok)
    gains = [float(r["net_return"]) for r in ok]
    dd = [float(r["max_drawdown"]) for r in ok]
    profit = sum(D(r["final_equity"]) > CASH for r in ok)
    equity = sum(D(r["final_equity"]) for r in ok)
    delta = [D(r["final_equity"]) - ref[r["code"]] for r in ok]
    for r, diff in zip(ok, delta, strict=True):
        check(r, delta_return=float(diff / CASH))
    for i, (r, ranked) in enumerate(zip(sorted(ok, key=lambda v: (D(v["net_return"]), v["code"])), dist, strict=True)):
        check(ranked, code=r["code"], percentile=i / (n - 1), net_return=D(r["net_return"]))
    fields = ("trade_count buy_count sell_count closed_trade_count closed_trade_wins buy_signals "
              "sell_signals occupied_count blocked_count stall_count rebound_count rejection_count limit_up_rejects "
              "limit_down_rejects golden_only extra_only both_count fallback_count").split()
    sums = {k: sum(int(r[k]) for r in ok) for k in fields}
    count, wins = sums["closed_trade_count"], sums["closed_trade_wins"]
    amounts = [D(t["net_pnl"]) for t in trades]
    profits = [x for x in amounts if x > 0]
    losses = [x for x in amounts if x < 0]
    avg_win = sum(profits) / len(profits) if profits else None
    avg_loss = sum(losses) / len(losses) if losses else None
    check(s, avg_win=avg_win, avg_loss=avg_loss, pnl_per_close=realized/count if count else None,
          payoff_ratio=abs(avg_win / avg_loss) if profits and losses else None,
          profit_factor=abs(sum(profits) / sum(losses)) if losses else None)
    states = Counter(r["status"] for r in rows)
    # 对全部可比户排序。即使没有增益，前两名也按差额降序、代码升序选定。
    best, second = sorted(zip(delta, (r["code"] for r in ok), strict=True),
                          key=lambda x: (-x[0], x[1]))[:2]
    check(s, top1_code=best[1], top1_delta=best[0], top2_code=second[1], top2_delta=second[0],
          delta_without_top2=sum(delta) - best[0] - second[0])
    check(s, **sums, pool_total=len(rows), success=n, skipped=states["skipped"], failed=states["failed"],
          pending=0, running=0, profitable_count=profit, profitable_ratio=profit/n, end_equity=equity,
          win_rate=wins/count if count else None, mean_net_return=float(equity / (n * CASH) - 1),
          mean_exposure=st.mean(float(r["mean_exposure"]) for r in ok), median_net_return=st.median(gains),
          median_max_drawdown=st.median(dd), p90_max_drawdown=st.quantiles(dd, n=10, method="inclusive")[-1],
          triggered_accounts=sum(int(r["buy_signals"]) > 0 for r in ok),
          zero_trades=sum(r["trade_count"] == "0" for r in ok),
          final_positions=sum(int(r["final_shares"]) > 0 for r in ok),
          total_fees=sum(D(r["total_fees"]) for r in ok),
          improved=sum(d > 0 for d in delta), worsened=sum(d < 0 for d in delta), unchanged=delta.count(0),
          delta_mean=float(sum(delta)/(n*CASH)), closed_pnl=realized, delta_closed_pnl=realized-ref_realized,
          delta_open_pnl=sum(delta)-realized+ref_realized)
    return Fraction(wins, count) if count else None, equity, profit


def check_nav(nav, year, n, key, equity):
    values = [D(row[key]) * n * CASH * 100 for row in nav]
    assert all(v > 0 and abs(v - round(v)) < D("0.001") for v in values)
    assert all(round(x) == n*CASH*100 for x in values[:21]) and round(values[-1]) == equity * 100
    if key in (BASE, REF):
        hashed = digest(f"{day['trade_date']},{round(v)}" for day, v in zip(nav, values, strict=True))
        assert hashed == CONTROL[year, key][1], (year, key, "双对照逐日净值与 #19 不符")


class Charts(HTMLParser):
    """比较网页真正用于查值的数列，避免按像素近似反推。"""

    def __init__(self):
        super().__init__()
        self.series = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "svg" and "data-chart" in a:
            self.series.append((a["data-chart"], json.loads(a["data-dates"]), {}))
        if tag == "g" and "data-values" in a:
            data = self.series[-1][2]
            assert a["data-key"] not in data
            data[a["data-key"]] = json.loads(a["data-values"])


def control_detail(year, accounts, signals, closed):
    # 另由 #19 的 CSV 生成双对照摘要，不以本次导出的 ledger_sha256 字段代替明细核对。
    expected = {"2025": "7fbedcef2aa10ea7aa5caebb3fe6ec49421bde54e140692bbeae64473fa78b7d",
                "2026": "2b668a94772cc8cadc5c87710f3e166f3fcd126fe9a46d59373f681df48f6bba"}
    lines = []
    for k in (BASE, REF):
        lines.extend(",".join((k, "账户", r["code"], r["final_equity"], r["final_shares"]))
                     for r in accounts[k] if r["status"] == "success")
        lines.extend(",".join((k, "平仓", r["code"], r["entry_date"], r["exit_date"], r["net_pnl"]))
                     for r in closed[k])
        lines.extend(",".join((k, "订单", r["code"], r["signal_date"], r["side"], r["trade_date"],
                               r["status"], r["reject_code"], r["quantity"], r["price"], r["fee"]))
                     for r in signals[k])
    assert digest(sorted(lines)) == expected[year], (year, "双对照逐笔明细与 #19 不符")


def check_tables(folder, page):
    """还原网页去重后的原因编号，核对检索区每一行，包括未配对的一方。"""
    start = "const data="
    data, _ = json.JSONDecoder().raw_decode(page, page.index(start) + len(start))
    reasons = data.pop("reasons")
    assert set(data) == {"signals", "accounts", "closed", "pairs"}
    for name, table in data.items():
        raw = read(folder, "closed_trades" if name == "closed" else name)
        cols = ["year", "strategy", *table["columns"]]
        for i, (r, record) in enumerate(zip(raw, table["rows"], strict=True), 1):
            for key, v in zip(cols, record, strict=True):
                if isinstance(v, int) and key.endswith("reason"):
                    assert 0 <= v < len(reasons)
                    v = reasons[v]
                assert r[key] == v, (name, i, key, "网页与 CSV 不符")


def verify(folder=DEFAULT):
    if not __debug__:
        raise RuntimeError("请移除 -O 后核验，避免跳过断言。")
    folder = Path(folder)
    source = folder / "inputs"
    tables = {name: groups(read(folder, name), "year", "strategy") for name in
              ("summary", "accounts", "signals", "closed_trades", "trigger_summary", "pairs", "attribution")}
    anchors = groups(read(source, "anchor"), "year", "code")
    assert all(len(values) == 1 for values in anchors.values()), "重复的参照账本"
    chart_data, score = [], Counter()
    for year, (n, pool_sha, calendar_sha) in SAMPLES.items():
        assert hashlib.sha256((source / f"{year}.csv").read_text(encoding="utf-8-sig").encode()).hexdigest() == pool_sha
        pool = {r["code"]: r for r in read(source, year)}
        nav = list(read(folder, year + "_nav"))
        days = [r["trade_date"] for r in nav]
        assert digest(days) == calendar_sha, (year, "交易日历不符")
        dist = groups(read(folder, year + "_distribution"), "strategy")
        chart_data.append(("nav", days, {k: [float(r[k]) for r in nav] for k in KEYS}))
        chart_data.append(("distribution", [], {k: [float(r["net_return"]) for r in dist[k,]] for k in KEYS}))
        data = {name: {k: rows.pop((year, k)) for k in (TESTS if name in ("pairs", "attribution") else KEYS)}
                for name, rows in tables.items()}
        accounts, signals, trades = data["accounts"], data["signals"], data["closed_trades"]
        control_detail(year, accounts, signals, trades)
        ref = {r["code"]: D(r["final_equity"]) for r in accounts[REF] if r["status"] == "success"}
        ref_days, summaries, metrics = {}, {}, {}
        realized = {k: sum(D(t["net_pnl"]) for t in trades[k]) for k in KEYS}
        assert len(ref) == n
        for k in KEYS:
            summaries[k], = data["summary"][k]
            totals = {t: Counter() for t in TRIGGERS}
            sig = groups(signals[k], "code")
            closes = groups(trades[k], "code")
            rows = sorted(accounts[k], key=lambda r: r["code"])
            assert [r["code"] for r in rows] == sorted(pool)
            for r in rows:
                code = r["code"]
                check(r, **{f: pool[code][f] for f in ("status", "name", "reason_code", "reason_detail")})
                if r["status"] == "success" and k in (BASE, REF):
                    entry = pool[code] if k == BASE else anchors.pop((year, code))[0]
                    check(r, ledger_sha256=entry["ledger_sha256"])
                account(r, sig.pop((code,), []), closes.pop((code,), []), days, totals, ref_days)
            assert not sig and not closes, (year, k, "股票池外存在订单或平仓")
            if k in (BASE, REF):
                lines = (r["code"] + "," + r["ledger_sha256"] for r in rows if r["status"] == "success")
                assert digest(lines) == CONTROL[year, k][0], (year, k, "对照账本摘要与 #19 不符")
            cause_rows = groups(data["trigger_summary"][k], "trigger")
            for t, count in totals.items():
                row, = cause_rows.pop((t,))
                fields = ("buy_signals occupied_count blocked_count buy_count buy_rejected buy_end "
                          "closed_trade_count closed_trade_wins net_pnl").split()
                check(row, **{f: count[f] for f in fields})
            assert not cause_rows
            metrics[k] = summarize(summaries[k], rows, ref, realized[k], realized[REF], dist.pop((k,)), trades[k])
            rate, equity, profit = metrics[k]
            check_nav(nav, year, n, k, equity)
            if k in TESTS:
                paired(data["pairs"][k], data["attribution"][k], signals[REF] + signals[k],
                       trades[REF] + trades[k], summaries[REF], summaries[k])
                w, v, p = metrics[REF]
                hits = sum((rate is not None and w is not None and rate > w, equity > v, profit >= p))
                score[k] += hits
                print(f"{year} {k} 通过 {hits}/3 项，配对记录 {len(data['pairs'][k])} 条")
        assert not dist
        print(f"{year} 年 {n} 只、{len(days)} 天，五组账本汇总、触发分类、配对及贡献核对通过")
    assert not anchors and not any(tables.values()), "发现额外分组"
    page = (folder / "index.html").read_text(encoding="utf-8")
    parser = Charts()
    parser.feed(page)
    parser.close()
    assert parser.series == chart_data, "网页图表与 CSV 不符"
    names = dict(zip(TESTS, ("金叉增量", "趋势回踩", "首周弱势"), strict=True))
    for key, name in names.items():
        assert f"<strong>{name}</strong><b>{score[key]} / 6</b>" in page, (key, "网页达标项数不符")
    passed = [name for k, name in names.items() if score[k] == 6]
    decision = "通过两期验证　" + "、".join(passed) if passed else "三组候选均未通过两期验证"
    assert f'<b class="badge">{decision}</b>' in page, "网页裁决不符"
    check_tables(folder, page)
    print("网页曲线、明细和裁决核对通过。", decision)


if __name__ == "__main__":
    verify(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
