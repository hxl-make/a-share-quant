"""仅用 Python 标准库复核 #19 的九份 CSV、网页检索数据和图表。"""
import csv
import hashlib
import json
import statistics as st
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_HALF_UP
from fractions import Fraction
from html.parser import HTMLParser
from pathlib import Path

KEYS = ("ma_cross", "ma_anchor_break", "ma_cost_weight", "ma_panic_reclaim")
NAMES = ("均线基线", "前高突破", "上方成交调仓", "恐慌收复")
TRIGGERS = ("golden", "extra", "both")
DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue19_behavior"
# #11 原交易日历、股票池。日历每行一个 ISO 日期，含末尾 LF。
SAMPLES = {
    "2025": (351, "d430486d2ef8e0e61914bc4f65a528f5934276fd60fe1e359b6dc48122f42b77",
             "be128e0fb14d9724df551eadf88eb687cba11d89938d409f61cdd0cbea498057"),
    "2026": (242, "663288a4be93855eca4a3ba948b6a97dde571ea774302425cf0129d909d2b8df",
             "8cbd5ad234ae2a40ddd1d6e4035cf47f9954c24cea34fe52eadabf7bd2b1f6c9"),
}
# 独立读取原始日线后重写信号并复用原账本。五项摘要依次核对个股观察值、买入信号来源与预算、
# 每日总权益（分）、逐户结果及买卖与占用日期、逐次订单。UTF-8 逗号分隔，含末尾 LF。
CHECKS = {
    "2025": ("a6aaf941e2cdc641c1787f9bcc37338e251bf7d24549e389b27f74e8d9fd4cd9",
             "55da2855453b7dc8486f2589247151aa0466ef1a6f0a915ba711d3360cf0917b",
             "51602652718ea54a95a15da5195c8dcbc72429a4eb75a0a2d5f57870f6678444",
             "abaebc1bde2792b75fbfb0882c859b63ddd49ba09394120ef9b4862c5b3b4968",
             "338a206e43aa2b5f60c48d8454fecfcfb2ce592f5e44c4927d745ce0ec05e637"),
    "2026": ("a269ce4e10e71cd0d241a3dd1c7a6a86e0c3b191536ba249ff2a0008adfc3820",
             "888bd768363a5ee96ea0f915a4822018031c89b805babc8825e945a950e7a5a3",
             "d7ae0f4b46f4b211f574395fb965169e6fa3de82bc09c5c6826dac86e1c2cd4a",
             "8b9470ebf89d7881ecb60fa8b15574b07b9b34aebf85da22d807b70514f46bea",
             "3c9b37e3e926b3c298b4e5f9f676af13a4959a9d07db3ce6022fda1a72746f13"),
}
# 依策略顺序列出盈利账户、盈利平仓、总平仓、占用、改善、恶化、持平。
COUNTS = {
    "2025": [(187, 722, 2140, 0, 0, 0, 351), (191, 856, 2417, 197, 152, 148, 51),
             (180, 722, 2140, 0, 170, 180, 1), (192, 751, 2169, 93, 81, 29, 241)],
    "2026": [(72, 370, 1405, 0, 0, 0, 242), (75, 389, 1438, 107, 62, 53, 127),
             (74, 371, 1406, 0, 68, 173, 1), (76, 383, 1443, 96, 79, 42, 121)],
}


def grouped(folder, name, *fields):
    groups = defaultdict(list)
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        assert reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames), (name, "表头缺失或重复")
        for row in reader:
            assert None not in row and None not in row.values(), (name, "列数错误")
            groups[tuple(row[k] for k in fields)].append(row)
    return groups


def check(row, **expected):
    for key, ref in expected.items():
        value = D(row[key]) if isinstance(ref, (int, D)) else row[key]
        valid = abs(float(value) - ref) < 1e-12 if isinstance(ref, float) else value == ("" if ref is None else ref)
        assert valid, (row.get("year"), row.get("strategy"), row.get("code"), row.get("trade_date"), key, value, ref)


def check_observations(events, expected):
    fields = ("valid_window close_t c4 c3 c2 c1 amount prev_amount high20 avg_amount "
              "overhead_amount total_amount overhead").split()
    # 同股同日不同策略和重试行应共享同一组观察值。按股票及日期去重后核对。
    rows = {(e["code"], e["signal_date"], *(format(D(e[k]).normalize(), "f") if e[k] else "" for k in fields))
            for batch in events for e in batch}
    data = "".join(",".join(r) + "\n" for r in sorted(rows))
    assert hashlib.sha256(data.encode()).hexdigest() == expected, "个股行为指标与独立重建不符"


def check_signal(e, entries, triggers):
    """从报告逐行复算行为条件和预算。另以独立重放的摘要核对金叉及实际发单。"""
    key, trigger = e["strategy"], e["trigger"]
    assert e["valid_window"] in ("0", "1")
    valid = e["valid_window"] == "1"
    close, c1, c2, c3, c4, amount, prev = (
        D(e[k]) for k in ("close_t", "c1", "c2", "c3", "c4", "amount", "prev_amount")
    )
    assert min(close, c1, c2, c3, c4) > 0 and min(amount, prev) >= 0
    weight, extra = D("0.50"), False
    if valid:
        total, above = D(e["total_amount"]), D(e["overhead_amount"])
        high = D(e["high20"])
        assert total > 0 and 0 <= above <= total and min(prev, amount) > 0
        assert high >= max(c1, c2, c3, c4) and total >= prev
        check(e, avg_amount=total / 20, overhead=above / total)
        if key == "ma_anchor_break":
            extra = close > high and amount * 20 > total
            shown = [f"{close:.4f}", f"{high:.4f}", f"{amount:.2f}", f"{total / 20:.2f}"]
        elif key == "ma_panic_reclaim":
            extra = c4 > c3 > c2 > c1 and prev * 20 > total and close > c2
            shown = [" → ".join(f"{x:.4f}" for x in (c4, c3, c2, c1, close)), f"{prev:.2f}", f"{total / 20:.2f}"]
        else:
            shown = [f"{close:.4f}", f"{above:.2f}", f"{total:.2f}", f"H={above / total:.4%}"]
            if key == "ma_cost_weight":
                ratio = (3 * total - 2 * above) / (4 * total)
                weight = ratio.quantize(D(".0001"), rounding=ROUND_HALF_UP)
        assert all(v in e["reason"] for v in shown), (e["code"], e["signal_date"], "原因缺少对应指标值")
    else:
        assert not any(e[k] for k in ("high20", "avg_amount", "overhead", "overhead_amount", "total_amount"))
    if e["side"] == "SELL":
        check(e, trigger="exit", weight=None)
        return
    assert trigger in TRIGGERS and (trigger in ("both", "extra")) == extra, (e["code"], e["signal_date"], trigger)
    totals = triggers[trigger]
    if e["status"] == "occupied":
        assert trigger != "extra" and not e["weight"]
        totals["occupied_count"] += 1
        return
    check(e, weight=weight)
    entries.append((key, e["code"], e["signal_date"], trigger, str(int(weight * 10000))))
    totals["buy_signals"] += 1
    totals[{"filled": "buy_count", "rejected": "buy_rejected", "end": "buy_end"}[e["status"]]] += 1


def check_triggers(rows, year, key, triggers):
    for trigger, total in triggers.items():
        r, = rows.pop((year, key, trigger))
        assert total["buy_signals"] == total["buy_count"] + total["buy_rejected"] + total["buy_end"]
        check(r, buy_signals=total["buy_signals"], occupied_count=total["occupied_count"],
              buy_count=total["buy_count"], buy_rejected=total["buy_rejected"], buy_end=total["buy_end"],
              closed_trade_count=total["closed_trade_count"], closed_trade_wins=total["closed_trade_wins"],
              net_pnl=total["net_pnl"])


def account(row, events, trades, days, digest, orders, entries, triggers, base_days):
    if row["status"] != "success":
        assert row["reason_detail"] and not events and not trades
        assert not any(v for k, v in row.items() if k not in
                       ("year", "strategy", "name", "code", "status", "reason_code", "reason_detail"))
        return
    signals, filled, rejected = Counter(), Counter(), Counter()
    attempts, fees = defaultdict(list), D(0)
    occupied, buys, sells = [], [], []
    assert [e["signal_date"] for e in events] == sorted(e["signal_date"] for e in events)
    for e in events:
        side, day, status = e["side"], e["signal_date"], e["status"]
        assert side in ("BUY", "SELL") and e["reason"] and e["name"] == row["name"]
        check_signal(e, entries, triggers)
        if status == "occupied":
            assert side == "BUY" and day in days and row["strategy"] != "ma_cross"
            assert "持有" in e["reason"] or "持仓" in e["reason"]
            assert not any(e[k] for k in ("attempt", "trade_date", "reject_code", "reject_detail",
                                           "quantity", "raw_open", "price", "fee"))
            occupied.append(e)
            continue
        assert status in ("filled", "rejected", "end") and e["attempt"], (row["code"], day, status)
        orders.append(",".join((row["strategy"], row["code"], side, day, e["trade_date"],
                                e["reject_code"] or status, e["quantity"], e["price"], e["fee"])) + "\n")
        prev = attempts[day, side]
        if prev:
            assert side == "SELL" and prev[-1]["status"] == "rejected" and prev[-1]["reason"] == e["reason"]
        else:
            signals[side] += 1
            if side == "BUY" and signals[side] == 1:
                check(row, first_signal=day, first_reason=e["reason"])
        prev.append(e)
        pos = days.index(day) + len(prev)
        check(e, attempt=len(prev), trade_date=days[pos] if pos < len(days) else "")
        assert (status == "end") == (pos == len(days))
        assert bool(e["reject_code"]) == bool(e["reject_detail"]) == (status == "rejected")
        if status == "filled":
            assert int(e["quantity"]) > 0 and D(e["price"]) > 0 and D(e["fee"]) >= 0
            filled[side] += 1
            fees += D(e["fee"])
            (buys if side == "BUY" else sells).append(e)
        else:
            assert not any(e[k] for k in ("price", "fee", "quantity"))
            rejected[e["reject_code"]] += int(status == "rejected")
    # 用真实基线买点和候选已成交持仓逐日验证占用。持仓时当日也可能发卖单。
    buy_days = [day for day, side in attempts if side == "BUY"]
    sell_days = [day for day, side in attempts if side == "SELL"]
    held_days = [e["signal_date"] for e in occupied]
    assert len(buy_days + sell_days) == len(set(buy_days + sell_days))
    if row["strategy"] == "ma_cross":
        base_days[row["code"]] = set(buy_days)
    assert sorted(base_days[row["code"]] - set(buy_days)) == held_days
    for day in held_days:
        assert sum(e["trade_date"] <= day for e in buys) - sum(e["trade_date"] <= day for e in sells) == 1
    issued = [attempts[day, "BUY"][0] for day in buy_days]
    causes = Counter(e["trigger"] for e in issued)
    check(row, occupied_count=len(occupied), first_occupied=occupied[0]["reason"] if occupied else "",
          golden_only=causes["golden"], extra_only=causes["extra"], both_count=causes["both"],
          fallback_count=sum(e["valid_window"] == "0" for e in issued))
    equity = D(row["final_equity"]) * 100
    assert equity == int(equity)
    fields = (row["strategy"], row["code"], str(int(equity)), row["final_shares"],
              f"{float(row['max_drawdown']):.12f}", ";".join(buy_days), ";".join(sell_days), ";".join(held_days))
    digest.update((",".join(fields) + "\n").encode())
    wins = 0
    assert len(buys) - len(sells) == int(int(row["final_shares"]) > 0)
    for t, buy, sale in zip(trades, buys[:len(sells)], sells, strict=True):
        # 送转可能改变持股数量。买入核成本，平仓核实际卖出数量和净额。
        cost = D(buy["quantity"]) * D(buy["price"]) + D(buy["fee"])
        check(t, name=row["name"], symbol=row["code"], entry_date=buy["trade_date"], entry_cost_total=cost,
              exit_date=sale["trade_date"], quantity=sale["quantity"])
        proceeds = D(sale["quantity"]) * D(sale["price"]) - D(sale["fee"])
        pnl = proceeds + D(t["dividend_income"]) - cost
        assert t["entry_date"] < t["exit_date"] and cost > 0
        check(t, exit_proceeds_net=proceeds, net_pnl=pnl, net_return=float(pnl / cost))
        # 按买入意图归类，双触发的平仓只计一次。
        totals = triggers[buy["trigger"]]
        totals["closed_trade_count"] += 1
        totals["closed_trade_wins"] += int(pnl > 0)
        totals["net_pnl"] += pnl
        wins += pnl > 0
    check(row, buy_signals=signals["BUY"], sell_signals=signals["SELL"], trade_count=filled.total(),
          buy_count=filled["BUY"], sell_count=filled["SELL"], total_fees=fees, rejection_count=rejected.total(),
          limit_up_rejects=rejected["LIMIT_UP_OPEN"], limit_down_rejects=rejected["LIMIT_DOWN_OPEN"],
          closed_trade_count=len(trades), closed_trade_wins=wins, win_rate=wins / len(trades) if trades else None,
          net_return=float(D(row["final_equity"]) / 100000 - 1))
    if not signals["BUY"]:
        check(row, first_signal="", buy_count=0, first_reason="空仓时无买入信号")
    if not filled:
        check(row, final_equity=D(100000), max_drawdown=0.0, final_shares=0, mean_exposure=0.0)


class Charts(HTMLParser):
    """读取图表用于光标查值的完整序列，不用近似的像素坐标还原净值。"""
    def __init__(self):
        super().__init__()
        self.data = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "svg" and "data-chart" in a:
            self.data.append((a["data-chart"], json.loads(a["data-dates"]), {}))
        if tag == "g" and "data-values" in a:
            series = self.data[-1][2]
            assert a["data-key"] not in series
            series[a["data-key"]] = json.loads(a["data-values"])


def check_page(folder, chart_data, scores):
    page = (folder / "index.html").read_text(encoding="utf-8")
    passed = []
    for name, key in zip(NAMES[1:], KEYS[1:], strict=True):
        expected = f"<article><span>{name}</span> <b>{scores[key]} / 6 项改善</b>"
        assert expected in " ".join(page.split("</header>", 1)[0].split()), (name, "改善项数不符")
        if scores[key] == 6:
            passed.append(name)
    verdict = "通过两期全部门槛的候选为 " + "、".join(passed) + "。" if passed else "三种候选均未通过两期验证"
    assert verdict in page, "网页结论与未舍入门槛判定不符"
    parser = Charts()
    parser.feed(page)
    parser.close()
    assert parser.data == chart_data, "网页图表与逐日净值或收益排序不符"
    marker = "const tables="
    tables, _ = json.JSONDecoder().raw_decode(page, page.index(marker) + len(marker))
    columns = {
        "accounts": "year strategy code name status net_return max_drawdown win_rate trade_count total_fees "
                    "final_equity buy_signals first_signal first_reason reason_detail occupied_count first_occupied "
                    "golden_only extra_only both_count fallback_count mean_exposure",
        "signals": "year strategy code name status signal_date side trade_date attempt quantity raw_open price "
                   "fee reason reject_code reject_detail trigger weight valid_window close_t high20 amount "
                   "avg_amount prev_amount c4 c3 c2 c1 overhead",
        "closed": "year strategy code name entry_date exit_date quantity entry_cost_total exit_proceeds_net "
                  "dividend_income net_pnl net_return",
    }
    assert tables.keys() == columns.keys()
    for key, fields in columns.items():
        rows = grouped(folder, "closed_trades" if key == "closed" else key)[()]
        for i, (r, values) in enumerate(zip(rows, tables[key], strict=True), 1):
            assert [r[k] for k in fields.split()] == values, ("网页明细与 CSV 不符", key, i)


def verify(folder):
    if not __debug__:
        raise RuntimeError("请移除 Python 的 -O 参数后核验。")
    folder = Path(folder)
    chart_data = []
    scores = Counter()
    pair = ("year", "strategy")
    summary, accounts = (grouped(folder, f, *pair) for f in ("summary", "accounts"))
    signals, closed = (grouped(folder, f, *pair, "code") for f in ("signals", "closed_trades"))
    trigger_rows = grouped(folder, "trigger_summary", *pair, "trigger")
    for year, (n, calendar_hash, pool_hash) in SAMPLES.items():
        observation_hash, entry_hash, nav_hash, account_hash, order_hash = CHECKS[year]
        check_observations((v for (y, _, _), v in signals.items() if y == year), observation_hash)
        nav = grouped(folder, year + "_nav")[()]
        days, dist = [r["trade_date"] for r in nav], grouped(folder, year + "_distribution", "strategy")
        assert hashlib.sha256(("\n".join(days) + "\n").encode()).hexdigest() == calendar_hash, (year, "日历不符")
        chart_data.append(("nav", days, {k: [float(r[k]) for r in nav] for k in KEYS}))
        chart_data.append(("distribution", [], {k: [float(r["net_return"]) for r in dist[(k,)]] for k in KEYS}))
        digest = hashlib.sha256()
        for day in nav:
            cents = [D(day[k]) * n * 10000000 for k in KEYS]
            assert all(abs(v - round(v)) < D(".001") for v in cents)
            digest.update((day["trade_date"] + "," + ",".join(str(round(v)) for v in cents) + "\n").encode())
        assert digest.hexdigest() == nav_hash, (year, "逐日总权益与独立重放不符")
        account_digest = hashlib.sha256()
        orders, entries, base_days = [], [], {}
        for key, counts in zip(KEYS, COUNTS[year], strict=True):
            s, = summary.pop((year, key))
            triggers = {t: Counter() for t in TRIGGERS}
            rows = sorted(accounts.pop((year, key)), key=lambda r: r["code"])
            pool = "".join(f"{r['code']},{r['status']},{r['reason_code']}\n" for r in rows)
            assert hashlib.sha256(pool.encode()).hexdigest() == pool_hash, (year, key, "股票池不符")
            for r in rows:
                identity = (year, key, r["code"])
                account(r, signals.pop(identity, []), closed.pop(identity, []), days,
                        account_digest, orders, entries, triggers, base_days)
            check_triggers(trigger_rows, year, key, triggers)
            ok = [r for r in rows if r["status"] == "success"]
            assert len(ok) == n
            if key == "ma_cross":
                base = {r["code"]: D(r["final_equity"]) for r in ok}
            delta = [D(r["final_equity"]) - base[r["code"]] for r in ok]
            for row, diff in zip(ok, delta, strict=True):
                check(row, delta_return=float(diff / 100000))
            paired = (sum(d > 0 for d in delta), sum(d < 0 for d in delta), delta.count(0))
            rets = [float(r["net_return"]) for r in ok]
            dd = [float(r["max_drawdown"]) for r in ok]
            exposure = [float(r["mean_exposure"]) for r in ok]
            assert all(0 <= v <= 1 for v in exposure), (year, key, "持仓比例越界")
            check(s, mean_exposure=st.mean(exposure))
            order = sorted(zip(rets, (r["code"] for r in ok)))
            for i, (p, (value, code)) in enumerate(zip(dist.pop((key,)), order, strict=True)):
                check(p, code=code, percentile=i/(n-1), net_return=value)
            fields = ("trade_count buy_count sell_count closed_trade_count closed_trade_wins buy_signals "
                      "sell_signals occupied_count rejection_count limit_up_rejects limit_down_rejects "
                      "golden_only extra_only both_count fallback_count").split()
            sums = {k: sum(int(r[k]) for r in ok) for k in fields}
            count, profit = sums["closed_trade_count"], sum(v > 0 for v in rets)
            actual = (profit, sums["closed_trade_wins"], count, sums["occupied_count"], *paired)
            assert actual == counts, (year, key, "与独立重放计数不符", actual, counts)
            # 分母相同的盈利户数与总权益直接比较，平仓胜率使用精确分数。
            exact = (profit, Fraction(sums["closed_trade_wins"], count) if count else None,
                     sum(D(r["final_equity"]) for r in ok))
            if key == "ma_cross":
                benchmark = exact
            else:
                scores[key] += sum(a is not None and b is not None and a > b
                                   for a, b in zip(exact, benchmark, strict=True))
            check(s, improved=paired[0], worsened=paired[1], unchanged=paired[2],
                  delta_mean=float(sum(delta) / (100000 * n)))
            states = Counter(r["status"] for r in rows)
            check(s, **sums, pool_total=len(rows), success=n, skipped=states["skipped"], failed=states["failed"],
                  pending=0, running=0, profitable_count=profit, profitable_ratio=profit/n,
                  win_rate=sums["closed_trade_wins"]/count if count else None, mean_net_return=st.mean(rets),
                  median_net_return=st.median(rets), median_max_drawdown=st.median(dd),
                  p90_max_drawdown=st.quantiles(dd, n=10, method="inclusive")[-1],
                  triggered_accounts=sum(int(r["buy_signals"]) > 0 for r in ok),
                  zero_trades=sum(r["trade_count"] == "0" for r in ok),
                  final_positions=sum(int(r["final_shares"]) > 0 for r in ok),
                  total_fees=sum(D(r["total_fees"]) for r in ok))
            assert abs(float(nav[-1][key]) - 1 - st.mean(rets)) < 1e-12
        buys = "".join(",".join(row) + "\n" for row in sorted(entries))
        assert hashlib.sha256(buys.encode()).hexdigest() == entry_hash, (year, "买入信号来源或权重与独立重放不符")
        assert account_digest.hexdigest() == account_hash, (year, "账户结果或买卖、占用日期与独立重放不符")
        assert hashlib.sha256("".join(sorted(orders)).encode()).hexdigest() == order_hash, (year, "逐笔订单不符")
        assert not dist
        print(year, len(days), "个交易日，四套策略、逐笔预算与触发来源统计均核对通过")
    assert not (summary or accounts or signals or closed or trigger_rows), "发现未知分组或孤立交易"
    check_page(folder, chart_data, scores)
    print("网页明细和图表与 CSV 一致")
    print("PASS")


if __name__ == "__main__":
    verify(Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT))
