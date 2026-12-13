"""离线核对 Issue #15 报告中的八份 CSV、网页内嵌明细与图表数据。只用 Python 标准库，不加载数据库或项目代码。"""
import csv
import hashlib
import json
import statistics as st
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D
from html.parser import HTMLParser
from pathlib import Path

KEYS = ("ma_cross", "ma_reentry_cooldown", "ma_rising_slow", "ma_market_gate")
DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue15_ma"
# 由独立读取原始日线、重写收盘判断并复用日线账本的核验结果固定。
# 摘要分别为样本池、每日组合总权益（分）、逐股结果和信号日期、逐次成交或拒单。
# 每行 UTF-8 逗号分隔，末行也有 LF。排序及字段见下文。
CHECKS = {
    "2025": (351, "be128e0fb14d9724df551eadf88eb687cba11d89938d409f61cdd0cbea498057",
             "a993061cd2aab84be9ed29c4d1f266c39381d9b45b1e758e2a9cad0dcca3bf74",
             "64f8ca77a39b9a5483a192e24ace4018352f89e65ee652731f701ba7ae5e4106",
             "4d6583982c95cebbf494d6bc332c6bb7d6a28f5b7b621e91e66f9fab4c2d20f6"),
    "2026": (242, "8cbd5ad234ae2a40ddd1d6e4035cf47f9954c24cea34fe52eadabf7bd2b1f6c9",
             "de06de8499a171da58951a2ea71ff5f30caf0a0dab5075a8f50f5d5a3218332f",
             "ab30a446fb3ef4998af03197fa3fbc8162728f6e2a0de803ee64210801f09b00",
             "92ac90b3f25c6cf41968d556eb960f3aa84afa406950049cd9a39bc66856f216"),
}
# 按 KEYS 顺序。每行依次为盈利账户、盈利平仓、全部平仓、拦截、改善、恶化、持平。
COUNTS = {
    "2025": [(187, 722, 2140, 0, 0, 0, 351), (173, 587, 1765, 419, 158, 108, 85),
             (158, 390, 1122, 1133, 196, 152, 3), (166, 571, 1683, 516, 164, 122, 65)],
    "2026": [(72, 370, 1405, 0, 0, 0, 242), (75, 336, 1218, 211, 102, 35, 105),
             (64, 138, 601, 832, 160, 79, 3), (45, 118, 561, 924, 150, 90, 2)],
}


def grouped(folder, name, *fields):
    groups = defaultdict(list)
    with (folder / f"{name}.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f, strict=True):
            assert None not in row and None not in row.values(), (name, "列数错误")
            groups[tuple(row[k] for k in fields)].append(row)
    return groups


def check(row, **expected):
    for key, ref in expected.items():
        value = D(row[key]) if isinstance(ref, (int, D)) else row[key]
        valid = abs(float(value) - ref) < 1e-12 if isinstance(ref, float) else value == ("" if ref is None else ref)
        assert valid, (row.get("year"), row.get("strategy"), row.get("code"), key, value, ref)


def account(row, events, trades, days, digest, orders):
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
        if status == "blocked":
            assert side == "BUY" and day in days and row["strategy"] != "ma_cross"
            assert day in e["reason"] and "拦截" in e["reason"]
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
        wins += pnl > 0
    check(row, buy_signals=signals["BUY"], sell_signals=signals["SELL"], trade_count=filled.total(),
          buy_count=filled["BUY"], sell_count=filled["SELL"], total_fees=fees, rejection_count=rejected.total(),
          limit_up_rejects=rejected["LIMIT_UP_OPEN"], limit_down_rejects=rejected["LIMIT_DOWN_OPEN"],
          closed_trade_count=len(trades), closed_trade_wins=wins, win_rate=wins / len(trades) if trades else None,
          net_return=float(D(row["final_equity"]) / 100000 - 1))
    if not signals["BUY"]:
        check(row, first_signal="", buy_count=0, first_reason="金叉全部被拦截" if blocked else "空仓时无金叉")
    if not filled:
        check(row, final_equity=D(100000), max_drawdown=0.0, final_shares=0)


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
                   "fee reason reject_code reject_detail",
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
    for year, (n, pool_hash, nav_hash, account_hash, order_hash) in CHECKS.items():
        nav = grouped(folder, year + "_nav")[()]
        days, dist = [r["trade_date"] for r in nav], grouped(folder, year + "_distribution", "strategy")
        chart_data.append(("nav", days, {k: [float(r[k]) for r in nav] for k in KEYS}))
        chart_data.append(("distribution", [], {k: [float(r["net_return"]) for r in dist[(k,)]] for k in KEYS}))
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
            rows = sorted(accounts.pop((year, key)), key=lambda r: r["code"])
            pool = "".join(f"{r['code']},{r['status']},{r['reason_code']}\n" for r in rows)
            assert hashlib.sha256(pool.encode()).hexdigest() == pool_hash, (year, key, "股票池不符")
            for r in rows:
                identity = (year, key, r["code"])
                account(r, signals.pop(identity, []), closed.pop(identity, []), days, account_digest, orders)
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
        print(year, len(days), "个交易日，四套策略均核对通过")
    assert not (summary or accounts or signals or closed), "发现未知分组或孤立交易"
    check_page(folder, chart_data)
    print("网页明细和图表与 CSV 一致")
    print("PASS")


if __name__ == "__main__":
    verify(Path(sys.argv[1] if len(sys.argv) > 1 else DEFAULT))
