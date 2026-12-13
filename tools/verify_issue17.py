"""仅用 Python 标准库复核 #17 的十份 CSV、网页检索数据和图表。"""
import csv
import hashlib
import json
import statistics as st
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D
from html.parser import HTMLParser
from pathlib import Path

KEYS = ("ma_cross", "ma_loss_spread", "ma_phase_size", "ma_hidden_loss")
PHASES = ("冰点", "高潮", "修复", "发酵", "退潮", "分歧", "无观测")
DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue17_sentiment"
# #11 原交易日历、股票池。日历每行一个 ISO 日期，含末尾 LF。
SAMPLES = {
    "2025": (351, "d430486d2ef8e0e61914bc4f65a528f5934276fd60fe1e359b6dc48122f42b77",
             "be128e0fb14d9724df551eadf88eb687cba11d89938d409f61cdd0cbea498057"),
    "2026": (242, "663288a4be93855eca4a3ba948b6a97dde571ea774302425cf0129d909d2b8df",
             "8cbd5ad234ae2a40ddd1d6e4035cf47f9954c24cea34fe52eadabf7bd2b1f6c9"),
}
MARKET_FIELDS = (
    "listed rows missing ipo_excluded suspended st invalid outside eligible up down flat "
    "limit_up limit_down max_streak repeaters prior_count observed losers continued broken excluded premium_units"
).split()
# 原始日线独立聚合、收盘信号独立实现，使用同一账本。摘要依次为市场、每日权益（分）、
# 分户结果及买卖和拦截日期、逐次订单，UTF-8 逗号分隔，含末尾 LF。
CHECKS = {
    "2025": ("87a5ee193a5fdf604b2f8739c648e3bf05f7866b31ab6d8cd83db3211af666d6",
             "507b1f0833eb5eb276dcd85e84941de5cdafb4fb67265be689b109c38ae0627e",
             "1bbbf5aee8ac41246f88a46c3d40bbddc075bbfde46a2a14415a9317b0d48366",
             "64e5aa170912ecaeb2cb45eaaaea8a16f5e10e0156e1b8e52185db37711a22db"),
    "2026": ("e8f72fe58fc4bd6d9485bbbf968ac17494cd779600f115c9afbc418f6ca43101",
             "b1acbdde52d058c63b61c6093ee29ec8d53b961df1d624b67e362999eb314aea",
             "71a3525c93233981c28b1b90c78b797fbc1f0017bd276caefe019192621d3864",
             "82e35005ebd998291bf987df058e2b9caa634857276bb0e70e0a253a3e34d1cd"),
}
# 依策略顺序列出盈利账户、盈利平仓、总平仓、拦截、改善、恶化、持平。
COUNTS = {
    "2025": [(187, 722, 2140, 0, 0, 0, 351), (184, 671, 2005, 147, 71, 49, 231),
             (176, 722, 2140, 0, 147, 196, 8), (169, 637, 1934, 216, 86, 74, 191)],
    "2026": [(72, 370, 1405, 0, 0, 0, 242), (68, 313, 1227, 202, 85, 62, 95),
             (68, 371, 1405, 0, 74, 163, 5), (77, 339, 1276, 136, 73, 28, 141)],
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


def phase_of(up, down, observed, units, previous):
    """按预登记优先级使用整数比较，避免分位边界的舍入误差。"""
    if not up + down or not observed:
        return "无观测"
    if 3 * up <= down and units <= 0:
        return "冰点"
    if up >= 3 * down and units > 0:
        return "高潮"
    if previous is not None and previous <= 0 < units:
        return "修复"
    if up > down and units > 0:
        return "发酵"
    if up <= down and units <= 0:
        return "退潮"
    return "分歧"


def check_market(days, rows, market_hash):
    # 跨年清空昨日板数、连板高度、前日溢价。期初股票资格仍使用实际挂牌日期。
    prior, height, previous = 0, 0, None
    market, digest = {}, hashlib.sha256()
    for day, row in zip(days, rows, strict=True):
        check(row, trade_date=day)
        v = {k: int(row[k]) for k in MARKET_FIELDS}
        assert all(n >= 0 for k, n in v.items() if k != "premium_units"), day
        assert v["listed"] > 0 and v["rows"] * 100 >= v["listed"] * 99, (day, "日线覆盖率不足")
        assert v["listed"] == v["rows"] + v["missing"], day
        assert v["rows"] == sum(v[k] for k in ("ipo_excluded", "suspended", "st", "invalid", "outside", "eligible"))
        u, d, obs = v["up"], v["down"], v["observed"]
        assert v["eligible"] == u + d + v["flat"] and v["limit_up"] <= u and v["limit_down"] <= d, day
        assert prior == v["prior_count"] == obs + v["excluded"], day
        assert obs == v["continued"] + v["broken"] and v["losers"] <= v["broken"], day
        assert v["continued"] == v["repeaters"] <= v["limit_up"], day
        assert v["max_streak"] <= height + 1 and (v["max_streak"] >= 2) == bool(v["repeaters"]), day
        assert bool(v["max_streak"]) == bool(v["limit_up"]), day
        units = v["premium_units"]
        assert obs or not units, day
        phase = phase_of(u, d, obs, units, previous)
        check(row, phase=phase, breadth=u / (u + d) if u + d else None,
              premium=units / (10**12 * obs) if obs else None, loss_ratio=v["losers"] / obs if obs else None)
        prior, height, previous = v["limit_up"], v["max_streak"], units if obs else None
        fields = [day, *(row[k] for k in MARKET_FIELDS), phase]
        digest.update((",".join(fields) + "\n").encode())
        market[day] = row
    assert digest.hexdigest() == market_hash, "逐日市场聚合与独立重算不符"
    return market


def budget(key, market):
    phase = market["phase"]
    if key == "ma_loss_spread" and phase in ("冰点", "退潮"):
        return D(0)
    if key == "ma_phase_size":
        if phase in ("冰点", "退潮"):
            return D("0.25")
        if phase in ("修复", "发酵"):
            return D("0.75")
    if (key == "ma_hidden_loss" and int(market["up"]) > int(market["down"])
            and 2 * int(market["losers"]) > int(market["observed"])):
        return D(0)
    return D("0.50")


def check_signal(e, market, phases):
    # 依据原始信号日校验，拒卖重试不能切换到成交日的情绪。
    data = market[e["signal_date"]]
    check(e, **{k: data[k] for k in ("phase", "breadth", "premium", "loss_ratio")})
    assert data["phase"] in e["reason"]
    for label, field in (("B", "breadth"), ("P", "premium"), ("L", "loss_ratio")):
        shown = f"{float(data[field]):.4%}" if data[field] else "无观测"
        assert f"{label}={shown}" in e["reason"], (e["code"], e["signal_date"], label, "原因中的数值不符")
    weight = budget(e["strategy"], data) if e["side"] == "BUY" else None
    check(e, weight=weight)
    assert (e["status"] == "blocked") == (weight == 0), (e["code"], e["signal_date"], "拦截条件不符")
    if weight is not None:
        totals = phases[data["phase"]]
        totals["buy_signals"] += int(weight > 0)
        counter = {"filled": "buy_count", "blocked": "blocked_count", "rejected": "buy_rejected", "end": "buy_end"}
        totals[counter[e["status"]]] += 1


def check_phases(rows, year, key, market, phases):
    days = Counter(r["phase"] for r in market.values())
    for phase in PHASES:
        r, = rows.pop((year, key, phase))
        totals = phases[phase]
        assert totals["buy_signals"] == totals["buy_count"] + totals["buy_rejected"] + totals["buy_end"]
        check(r, days=days[phase], buy_signals=totals["buy_signals"], blocked_count=totals["blocked_count"],
              buy_count=totals["buy_count"], buy_rejected=totals["buy_rejected"], buy_end=totals["buy_end"],
              closed_trade_count=totals["closed_trade_count"], closed_trade_wins=totals["closed_trade_wins"],
              net_pnl=totals["net_pnl"])


def account(row, events, trades, days, digest, orders, market, phases):
    if row["status"] != "success":
        assert row["reason_detail"] and not events and not trades
        assert not any(v for k, v in row.items() if k not in
                       ("year", "strategy", "name", "code", "status", "reason_code", "reason_detail"))
        return
    signals, filled, rejected = Counter(), Counter(), Counter()
    attempts, fees = defaultdict(list), D(0)
    blocked, buys, sells = [], [], []
    assert [e["signal_date"] for e in events] == sorted(e["signal_date"] for e in events)
    for e in events:
        side, day, status = e["side"], e["signal_date"], e["status"]
        assert side in ("BUY", "SELL") and e["reason"] and e["name"] == row["name"]
        check_signal(e, market, phases)
        if status == "blocked":
            assert side == "BUY" and day in days and row["strategy"] != "ma_cross"
            assert "拦截" in e["reason"]
            assert not any(e[k] for k in ("attempt", "trade_date", "reject_code", "reject_detail",
                                           "quantity", "raw_open", "price", "fee"))
            blocked.append(e)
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
    # 按信号去重，卖出重试只算一次；拦截独立于发单与拒单。
    buy_days = [day for day, side in attempts if side == "BUY"]
    sell_days = [day for day, side in attempts if side == "SELL"]
    block_days = [e["signal_date"] for e in blocked]
    all_days = buy_days + sell_days + block_days
    assert len(all_days) == len(set(all_days))
    check(row, blocked_count=len(blocked), first_block=blocked[0]["reason"] if blocked else "")
    equity = D(row["final_equity"]) * 100
    assert equity == int(equity)
    fields = (row["strategy"], row["code"], str(int(equity)), row["final_shares"],
              f"{float(row['max_drawdown']):.12f}", ";".join(buy_days), ";".join(sell_days), ";".join(block_days))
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
        # 交易始终按买入信号日期的阶段归类，不能按平仓完成日期回填。
        totals = phases[buy["phase"]]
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
        check(row, first_signal="", buy_count=0, first_reason="金叉全部被拦截" if blocked else "空仓时无金叉")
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
            self.data.append((a["data-chart"], json.loads(a["data-dates"]), {}, json.loads(a.get("data-market", "[]"))))
        if tag == "g" and "data-values" in a:
            series = self.data[-1][2]
            assert a["data-key"] not in series
            series[a["data-key"]] = json.loads(a["data-values"])


def check_page(folder, chart_data):
    page = (folder / "index.html").read_text(encoding="utf-8")
    parser = Charts()
    parser.feed(page)
    parser.close()
    assert parser.data == chart_data, "网页图表与逐日净值或收益排序不符"
    marker = "const tables="
    tables, _ = json.JSONDecoder().raw_decode(page, page.index(marker) + len(marker))
    columns = {
        "accounts": "year strategy code name status net_return max_drawdown win_rate trade_count total_fees "
                    "final_equity buy_signals first_signal first_reason reason_detail blocked_count first_block",
        "signals": "year strategy code name status signal_date side trade_date attempt quantity raw_open price "
                   "fee reason reject_code reject_detail phase breadth premium loss_ratio weight",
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
    pair = ("year", "strategy")
    summary, accounts = (grouped(folder, f, *pair) for f in ("summary", "accounts"))
    signals, closed = (grouped(folder, f, *pair, "code") for f in ("signals", "closed_trades"))
    phase_rows = grouped(folder, "phase_summary", *pair, "phase")
    all_days = grouped(folder, "market")[()]
    chart_columns = ("trade_date phase breadth premium loss_ratio up down flat limit_up limit_down "
                     "max_streak repeaters prior_count observed losers").split()
    for year, (n, calendar_hash, pool_hash) in SAMPLES.items():
        market_hash, nav_hash, account_hash, order_hash = CHECKS[year]
        nav = grouped(folder, year + "_nav")[()]
        days, dist = [r["trade_date"] for r in nav], grouped(folder, year + "_distribution", "strategy")
        assert hashlib.sha256(("\n".join(days) + "\n").encode()).hexdigest() == calendar_hash, (year, "日历不符")
        current, all_days = all_days[:len(days)], all_days[len(days):]
        market = check_market(days, current, market_hash)
        chart_data.append(("nav", days, {k: [float(r[k]) for r in nav] for k in KEYS},
                           [[r[k] for k in chart_columns] for r in current]))
        chart_data.append(("distribution", [], {k: [float(r["net_return"]) for r in dist[(k,)]] for k in KEYS}, []))
        digest = hashlib.sha256()
        for day in nav:
            cents = [D(day[k]) * n * 10000000 for k in KEYS]
            assert all(abs(v - round(v)) < D(".001") for v in cents)
            digest.update((day["trade_date"] + "," + ",".join(str(round(v)) for v in cents) + "\n").encode())
        assert digest.hexdigest() == nav_hash, (year, "逐日总权益与独立重放不符")
        account_digest = hashlib.sha256()
        orders = []
        for key, counts in zip(KEYS, COUNTS[year], strict=True):
            s, = summary.pop((year, key))
            phases = {phase: Counter() for phase in PHASES}
            rows = sorted(accounts.pop((year, key)), key=lambda r: r["code"])
            pool = "".join(f"{r['code']},{r['status']},{r['reason_code']}\n" for r in rows)
            assert hashlib.sha256(pool.encode()).hexdigest() == pool_hash, (year, key, "股票池不符")
            for r in rows:
                identity = (year, key, r["code"])
                account(r, signals.pop(identity, []), closed.pop(identity, []), days,
                        account_digest, orders, market, phases)
            check_phases(phase_rows, year, key, market, phases)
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
                      "sell_signals blocked_count rejection_count limit_up_rejects limit_down_rejects").split()
            sums = {k: sum(int(r[k]) for r in ok) for k in fields}
            count, profit = sums["closed_trade_count"], sum(v > 0 for v in rets)
            actual = (profit, sums["closed_trade_wins"], count, sums["blocked_count"], *paired)
            assert actual == counts, (year, key, "与独立重放计数不符", actual, counts)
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
        assert account_digest.hexdigest() == account_hash, (year, "账户结果或买卖、拦截日期与独立重放不符")
        assert hashlib.sha256("".join(sorted(orders)).encode()).hexdigest() == order_hash, (year, "逐笔订单不符")
        assert not dist
        print(year, len(days), "个交易日，市场、四套策略、按开仓信号分阶段统计均核对通过")
    assert not (summary or accounts or signals or closed or phase_rows or all_days), "发现未知分组或孤立交易"
    check_page(folder, chart_data)
    print("网页明细和图表与 CSV 一致")
    print("PASS")


if __name__ == "__main__":
    verify(Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT))
