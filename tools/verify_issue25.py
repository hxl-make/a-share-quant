"""只用标准库复核 #25 公告、日期、位置、订单、账户、曲线与双对照裁决。

依据报表披露的数据核账。完整性对照为 #11、#19 的冻结结果。验证未披露的行情、
候选是否漏发信号及全部持仓日的原始估值需要用冻结快照重跑。
"""

import csv
import hashlib
import json
import html
import re
import unicodedata
from bisect import bisect_left, bisect_right
from html.parser import HTMLParser
import statistics as st
import sys
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_HALF_UP
from fractions import Fraction
from pathlib import Path


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue25_announcements"
BASE, REF = "ma_cross", "ma_anchor_break"
TESTS = ("news_earn", "news_reduce", "news_repurchase")
KEYS = (BASE, REF, *TESTS)
TRIGGERS = ("golden", "extra", "both", "news")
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



NOTICE_NAMES = dict(zip(TESTS, ("业绩明示向好", "减持计划", "首次回购"), strict=True))
NEWS_ACTIONS = {"消息买入", "消息卖出", "拦截买入"}
LINK_FIELDS = ("notice_date category title em_id cn_id position_date r20 range20 to_high "
               "profit_share zone anchor_date action").split()
# 按登记词表从独立保存的巨潮及东财分页重建交集。对每行规范标题、证券、日期及双 ID 排序后计算。
SOURCES_SHA = "871f3df9ae28cae592d41a5ae97da25e469e6729c333312ae68d76e9bc32f84e"


def normal(text):
    text = unicodedata.normalize("NFKC", html.unescape(re.sub(r"<[^>]+>", "", text)))
    return "".join(text.split()).split(":", 1)[-1].lower()


def category(title):
    title = normal(title)
    if re.search("修正|更正|补充|修订|变更|取消|调整|撤销|延[期长]|进展情况说明|风险提示|法律意见|核查意见|澄清|致歉|勘误", title):
        return
    if ("业绩" in title and re.search("预增|扭亏|预盈", title)
            and not re.search("预减|预亏|下修", title)):
        return "业绩明示向好"
    if ("减持" in title and re.search("预披露|计划", title)
            and not re.search("被动|司法|强制|质押|终止|结束|完成|结果|进展|届满|到期|期满|完毕|过半|实施|提前|未减持|不减持|违规|增持|超期|减持后", title)):
        return "减持计划"
    if (re.search("首次.{0,15}回购", title)
            and not re.search("注销|激励|限制性|授予|员工持股|首次公开|前十|预案|方案|提议|拟回购|提示性|未实施|尚未", title)):
        return "首次回购"


def announcements(source):
    rows = list(read(source, "notices"))
    assert len(rows) == len({x["em_id"] for x in rows}) == len({x["cn_id"] for x in rows}) == 539
    keys = []
    for r in rows:
        assert category(r["title"]) == r["category"], r
        keys.append(",".join([r["year"], r["code"][:6], r["notice_date"], r["category"],
                              r["em_id"], r["cn_id"], normal(r["title"])]))
    assert digest(sorted(keys)) == SOURCES_SHA, "双源日期、分类、证券、标题或 ID 与重建的交集不符"
    return {r["em_id"]: r for r in rows}


def check_sources(folder, notices):
    """确认分页与冻结股池一致。实测网页的响应摘要只作证据，不能据此还原旧版原文。"""
    pages = list(read(folder, "pages"))
    assert len(pages) == len({p["page_id"] for p in pages}) == 959
    index = {p["page_id"]: p for p in pages}
    # 与初次采集本地两份 page_id,sha256 索引的组合摘要比较，页码升序、每行 LF。
    assert digest(sorted(k + "," + p["sha256"] for k, p in index.items())) == (
        "93044d66772d78e0674eb68f4bf41de873e0d22f6fc01a16c99b5985d4021bd0"
    ), "两源分页摘要与留档不符"
    queries = {"eastmoney": 75511, "category_yjygjxz_szsh": 675, "减持": 702, "回购": 2531}
    assert {p["query"] for p in pages} == queries.keys()
    for query, expected in queries.items():
        total = 0
        for year in SAMPLES:
            pool = {r["code"][:6] for r in read(folder, year) if r["status"] == "success"}
            rows = [p for p in pages if p["query"] == query and p["year"] == year]
            for block in groups(rows, "group").values():
                block.sort(key=lambda b: int(b["page"]))
                codes = block[0]["codes"]
                size = 100 if query == "eastmoney" else 30
                count = int(block[0]["total"])
                assert len(block) == max(1, (count + size - 1) // size)
                for i, page in enumerate(block):
                    check(page, page=i+1, total=count, codes=codes, rows=min(size, count - size*i))
                    assert re.fullmatch("[0-9a-f]{64}", page["sha256"])
                for code in codes.split():
                    pool.remove(code)
                total += count
            assert not pool, (query, year, "股池未查完")
        assert total == expected, (query, "公告查询数量不符")
    rules = {
        "业绩明示向好": ({"001002004001"}, "012111", "category_yjygjxz_szsh"),
        "减持计划": ({"001002007004003"}, "011501", "减持"),
        "首次回购": ({"001002007003009004", "001002007003009005"}, "011513", "回购"),
    }
    rejected, included = set(), set()
    for row in read(folder, "audit"):
        tags, kind, query = rules[row["category"]]
        check(row, category=category(row["title"]), cn_query=query)
        assert normal(row["title"]) == normal(row["cn_title"])
        for pointer, cause in (("em_page", "eastmoney"), ("cn_page", query)):
            page = index[row[pointer]]
            check(page, year=row["year"], query=cause)
            assert row["code"][:6] in page["codes"].split()
        day = row["notice_date"]
        assert row["cn_time"][:10] == day and f"/{day}/{row['cn_id']}." in row["cn_path"]
        assert row["eiTime"] and row["display_time"][:10] <= day
        errors = []
        if not tags.intersection(row["em_codes"].split("|")):
            errors.append("东财分类不符")
        if kind not in row["cn_types"].split("||"):
            errors.append("巨潮分类不符")
        if row["eiTime"][:10] > day:
            errors.append("东财 eiTime 日期晚于公告日")
        check(row, excluded_reason="、".join(errors))
        if errors:
            assert row["em_id"] not in notices and row["cn_id"] not in rejected
            rejected.add(row["cn_id"])
        else:
            check(row, **notices[row["em_id"]])
            assert row["em_id"] not in included
            included.add(row["em_id"])
    assert included == notices.keys() and rejected == {"1224722113", "1222881045", "1222874165"}


def location(event, history):
    """仅依据披露的 D 日窗口统计量复算。窗口内的原始价量需另用冻结行情核对。"""
    valid = event["valid_window"]
    assert valid in ("0", "1")
    if valid == "0":
        check(event, zone="不足", r20=None, range20=None, to_high=None, profit_share=None)
        return
    assert history >= 21, event
    c, c0, h, l, x, total = (D(event[k]) for k in (
        "close_d", "close_prev20", "high20", "low20", "below_amount", "total_amount"))
    assert h >= c >= l > 0 and c0 > 0 and 0 <= x <= total and total > 0
    check(event, r20=float(c/c0-1), to_high=float(c/h-1), profit_share=float(x/total))
    if h == l:
        check(event, zone="不足", range20=None)
        return
    # 比较前先交叉相乘，避免 1/3 或 2/3 在百分数显示时被取整。
    pos = 3 * (c - l)
    high = c > c0 and pos >= 2 * (h-l)
    low = c < c0 and pos <= h-l
    check(event, range20=float((c-l)/(h-l)), zone="高位" if high else "低位" if low else "中间")


def check_events(records, notices, days, account_row, signals, held):
    """复算公告日、价格截点、下单日、意向成交日与同窗优先序。"""
    key = account_row["strategy"]
    by_id, windows = {}, set()
    for e in sorted(records, key=lambda x: (x["notice_date"], x["em_id"])):
        notice = notices.pop(e["em_id"])
        check(e, **notice)
        check(e, category=NOTICE_NAMES[key], name=account_row["name"])
        t = e["notice_date"]
        d, j = bisect_left(days, t), bisect_right(days, t)
        assert j > 0
        a = days[j - 1]
        check(e, position_date=days[d - 1] if d else "", anchor_date=a,
              trade_date=days[j] if j < len(days) else "")
        location(e, d)
        by_id[e["em_id"]] = e
        if a in windows:
            check(e, action="同窗合并")
            continue
        windows.add(a)
        triggered = [x for x in signals if x["anchor_date"] == a and x["status"] != "occupied"
                     and x["attempt"] in ("", "1")]
        assert len(triggered) <= 1
        order = triggered[0] if triggered else None
        risk = key in ("news_earn", "news_reduce") and e["zone"] == "高位"
        chance = key in ("news_earn", "news_repurchase") and e["zone"] == "低位"
        retry = any(x["anchor_date"] < a and x["side"] == "SELL" and x["trade_date"] >= a
                    and x["status"] == "rejected" for x in signals)
        exit_order = order and order["side"] == "SELL" and order["trigger"] != "news"
        old_buy = order and order["side"] == "BUY" and order["trigger"] != "news"
        if retry:
            action = "等待清仓"
        elif exit_order:
            action = "沿用原退出"
        elif risk and held(a):
            action = "消息卖出"
        elif risk and order:
            action = "拦截买入"
        elif old_buy:
            action = "沿用原买点"
        elif chance:
            action = "已有持仓" if held(a) else "消息买入"
        else:
            action = "位置不足" if e["zone"] == "不足" else "未触发"
        check(e, action=action)
        if action in ("沿用原买点", "沿用原退出"):
            assert order and order["em_id"] == e["em_id"], e
        if action in NEWS_ACTIONS:
            assert order and order["em_id"] == e["em_id"] and order["trigger"] == "news", e
            check(order, side="SELL" if action == "消息卖出" else "BUY")
            assert (order["status"] == "blocked") == (action == "拦截买入")
    for order in signals:
        if order["em_id"]:
            e = by_id[order["em_id"]]
            check(order, **{k: e[k] for k in LINK_FIELDS})
            assert (order["trigger"] == "news") == (e["action"] in NEWS_ACTIONS)
        else:
            check(order, action="持仓占用" if order["status"] == "occupied" else "无关联公告")
            assert order["trigger"] != "news"
            assert not any(order[k] for k in LINK_FIELDS if k not in ("anchor_date", "action"))
    check(account_row, news_signals=sum(r["action"] in NEWS_ACTIONS for r in records),
          news_fills=sum(r["trigger"] == "news" and r["status"] == "filled" for r in signals))


def check_buy(e, totals):
    key, status, trigger = e["strategy"], e["status"], e["trigger"]
    valid = e["valid_window"] == "1"
    close, amount = D(e["close_t"]), D(e["amount"])
    assert e["valid_window"] in ("0", "1") and trigger in TRIGGERS
    extra = key != BASE and valid and close > D(e["high20"]) and amount > D(e["avg_amount"])
    if status != "blocked":
        assert (trigger in ("both", "extra")) == extra
    if valid:
        check(e, avg_amount=D(e["total_amount"]) / 20)
    count = totals[trigger]
    if status == "occupied":
        assert key in TESTS
        count["occupied_count"] += 1
        return
    if status == "blocked":
        assert key in TESTS and trigger == "news"
        count["blocked_count"] += 1
        return
    check(e, weight=D("0.50"))
    count["buy_signals"] += 1
    count[{"filled": "buy_count", "rejected": "buy_rejected", "end": "buy_end"}[status]] += 1


def account(r, signals, closed, days, totals, ref_days, records, notices):
    """按实际买入日关联订单和分批平仓，买单不重试，卖单逐日原意图重试。"""
    key, code = r["strategy"], r["code"]
    if r["status"] != "success":
        assert not signals and not closed and not records and r["reason_detail"]
        assert not any(v for k, v in r.items() if k not in
                       ("year", "strategy", "code", "name", "status", "reason_code", "reason_detail"))
        return
    attempts, buys, sells = defaultdict(list), {}, {}
    rejects = Counter()
    issued, occupied = [], []
    total_fees = D(0)
    for e in signals:
        day, status, side = e["signal_date"], e["status"], e["side"]
        anchor = e["anchor_date"]
        assert anchor in days and day == (e["notice_date"] or anchor)
        assert e["reason"] and side in ("BUY", "SELL") and e["name"] == r["name"]
        if side == "BUY":
            check_buy(e, totals)
        else:
            check(e, trigger="news" if e["action"] == "消息卖出" else "exit", weight=None)
        if status in ("occupied", "blocked"):
            assert not any(e[k] for k in ("trade_date", "attempt", "price", "fee", "reject_code", "quantity"))
            assert side == "BUY"
            if status == "occupied":
                occupied.append(e)
            continue
        prior = attempts[day, side]
        if prior:
            assert side == "SELL" and prior[-1]["status"] == "rejected" and prior[-1]["reason"] == e["reason"]
        elif side == "BUY":
            issued.append(e)
        assert bisect_right(days, day) == days.index(anchor) + 1
        i = bisect_right(days, day) + len(prior)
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

    buy_days = {e["anchor_date"] for e in issued}
    sell_days = {events[0]["anchor_date"] for (_, side), events in attempts.items() if side == "SELL"}
    blocked = [e["anchor_date"] for e in signals if e["status"] == "blocked"]
    assert len(buy_days) == len(issued) and not (buy_days & sell_days)
    assert not (buy_days & set(blocked)) and len(blocked) == len(set(blocked))
    if key == REF:
        ref_days[code] = buy_days
    if key in TESTS:
        missing = ref_days[code] - buy_days - set(blocked)
        assert sorted(missing) == sorted(e["signal_date"] for e in occupied), (key, code, "占用不符")
    for (_, side), chain in attempts.items():
        if side == "SELL" and chain[-1]["status"] == "rejected":
            assert chain[-1]["trade_date"] == days[-1], (code, "卖单中途停止重试")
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
        for label, order in (("entry", buys[start]), ("exit", sale)):
            fields = ("action", "notice_date", "category", "em_id", "cn_id")
            check(t, **{label + "_" + col: order[col] for col in fields})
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
    assert held(days[-1]) == int(holding)
    check_events(records, notices, days, r, signals, held)
    causes = Counter(e["trigger"] for e in issued)
    assert len(sell_days) + len(buy_days) == len(attempts)
    check(r, buy_signals=len(issued), sell_signals=len(sell_days), trade_count=len(sells) + len(buys),
          buy_count=len(buys), sell_count=len(sells), total_fees=total_fees, rejection_count=rejects.total(),
          limit_up_rejects=rejects["LIMIT_UP_OPEN"], limit_down_rejects=rejects["LIMIT_DOWN_OPEN"],
          first_signal=issued[0]["signal_date"] if issued else "",
          first_reason=issued[0]["reason"] if issued else "未发买单",
          occupied_count=len(occupied), first_occupied=occupied[0]["reason"] if occupied else "",
          news_buys=causes["news"], notices=len(records), blocked_count=len(blocked), golden_only=causes["golden"],
          extra_only=causes["extra"], both_count=causes["both"],
          fallback_count=sum(e["valid_window"] == "0" for e in issued),
          closed_trade_count=len(closed), closed_trade_wins=wins, win_rate=wins/len(closed) if closed else None,
          net_return=float(D(r["final_equity"]) / CASH - 1))
    assert 0 <= D(r["max_drawdown"]) <= 1 and 0 <= D(r["mean_exposure"]) <= 1
    if not buys:
        check(r, final_equity=CASH, max_drawdown=0, final_shares=0, mean_exposure=0)


def summarize(s, rows, ref, dist, trades):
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
              "sell_signals occupied_count blocked_count news_signals news_fills news_buys notices "
              "rejection_count limit_up_rejects "
              "limit_down_rejects golden_only extra_only both_count fallback_count").split()
    sums = {k: sum(int(r[k]) for r in ok) for k in fields}
    count, wins = sums["closed_trade_count"], sums["closed_trade_wins"]
    amounts = [D(t["net_pnl"]) for t in trades]
    realized = sum(amounts, D(0))
    profits = [x for x in amounts if x > 0]
    losses = [x for x in amounts if x < 0]
    avg_win = sum(profits) / len(profits) if profits else None
    avg_loss = sum(losses) / len(losses) if losses else None
    check(s, avg_win=avg_win, avg_loss=avg_loss, pnl_per_close=realized/count if count else None,
          payoff_ratio=abs(avg_win / avg_loss) if profits and losses else None,
          profit_factor=abs(sum(profits) / sum(losses)) if losses else None)
    states = Counter(r["status"] for r in rows)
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
          delta_mean=float(sum(delta)/(n*CASH)), news_stocks=sum(int(r["news_signals"]) > 0 for r in ok))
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
    """还原网页去重后的原因编号，核对检索区每一行，包括所有已配对公告。"""
    start = "const data="
    data, _ = json.JSONDecoder().raw_decode(page, page.index(start) + len(start))
    reasons = data.pop("reasons")
    assert {"signals", "accounts", "closed", "events"} <= data.keys()
    for name, table in data.items():
        raw = read(folder, "closed_trades" if name == "closed" else name)
        cols = ["year", "strategy", *table["columns"]]
        for i, (r, record) in enumerate(zip(raw, table["rows"], strict=True), 1):
            for key, v in zip(cols, record, strict=True):
                if isinstance(v, int) and key.endswith("reason"):
                    assert 0 <= v < len(reasons)
                    v = reasons[v]
                assert r[key] == v, (name, i, key, "网页与 CSV 不符")


def sums_small(row):
    return int(row["news_fills"]) < 30 or int(row["news_stocks"]) < 20


def verify_impact(parts, accounts, signals, ref):
    """独立从订单复算各价位影响。同一次意图的多次卖出尝试不可重复计数。"""
    effects = defaultdict(dict)
    for order in signals:
        if order["trigger"] == "news":
            effects[order["code"]][order["signal_date"]] = order["zone"]
    by_zone = defaultdict(Counter)
    for row in accounts:
        if row["status"] != "success":
            continue
        code = row["code"]
        difference = D(row["final_equity"]) - ref[code]
        orders = effects.pop(code, {})
        if not orders:
            assert difference == 0, (code, "无干预账户的权益变动")
            continue
        zones = set(orders.values())
        count = by_zone["高低均有" if len(zones) > 1 else zones.pop()]
        count["decisions"] += len(orders)
        count["stocks"] += 1
        count["equity_delta"] += difference
        count["better" if difference > 0 else "worse" if difference < 0 else "same"] += 1
    for row in parts:
        count = by_zone.pop(row["zone"])
        check(row, **{f: count[f] for f in ("stocks", "decisions", "better", "worse", "same", "equity_delta")})
    assert not effects and not by_zone, "分价位影响漏项"


def verify(folder=DEFAULT):
    if not __debug__:
        raise RuntimeError("请移除 -O 后核验，避免跳过断言。")
    folder = Path(folder)
    source = folder / "inputs"
    notices = announcements(source)
    check_sources(source, notices)
    tables = {name: groups(read(folder, name), "year", "strategy") for name in
              ("summary", "accounts", "signals", "closed_trades", "trigger_summary", "events", "impact")}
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
        data = {name: {k: rows.pop((year, k)) for k in (TESTS if name in ("events", "impact") else KEYS)}
                for name, rows in tables.items()}
        accounts, signals, trades = data["accounts"], data["signals"], data["closed_trades"]
        control_detail(year, accounts, signals, trades)
        ref = {r["code"]: D(r["final_equity"]) for r in accounts[REF] if r["status"] == "success"}
        ref_days, summaries, metrics = {}, {}, {}
        assert len(ref) == n
        for k in KEYS:
            summaries[k], = data["summary"][k]
            totals = {t: Counter() for t in TRIGGERS}
            sig = groups(signals[k], "code")
            events = groups(data["events"].get(k, []), "code")
            closes = groups(trades[k], "code")
            rows = sorted(accounts[k], key=lambda r: r["code"])
            assert [r["code"] for r in rows] == sorted(pool)
            for r in rows:
                code = r["code"]
                check(r, **{f: pool[code][f] for f in ("status", "name", "reason_code", "reason_detail")})
                if r["status"] == "success" and k in (BASE, REF):
                    entry = pool[code] if k == BASE else anchors.pop((year, code))[0]
                    check(r, ledger_sha256=entry["ledger_sha256"])
                account(r, sig.pop((code,), []), closes.pop((code,), []), days, totals, ref_days,
                        events.pop((code,), []), notices)
            assert not sig and not closes and not events, (year, k, "股票池外存在订单或平仓")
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
            metrics[k] = summarize(summaries[k], rows, ref, dist.pop((k,)), trades[k])
            rate, equity, profit = metrics[k]
            check_nav(nav, year, n, k, equity)
            if k in TESTS:
                verify_impact(data["impact"][k], accounts[k], signals[k], ref)
                hits = 0
                for reference in (BASE, REF):
                    w, v, p = metrics[reference]
                    hits += sum((rate is not None and w is not None and rate > w, equity > v, profit > p))
                score[k] += hits
                small = sums_small(summaries[k])
                print(f"{year} {k} 通过 {hits}/6 项，核对 {len(data['events'][k])} 条公告"
                      f"（{'样本不足' if small else '达到样本门槛'}）")
        assert not dist
        print(f"{year} 年 {n} 只、{len(days)} 天，五组账本、触发分类、公告日期及位置核对通过")
    assert not notices and not anchors and not any(tables.values()), "发现额外分组"
    page = (folder / "index.html").read_text(encoding="utf-8")
    parser = Charts()
    parser.feed(page)
    parser.close()
    assert parser.series == chart_data, "网页图表与 CSV 不符"
    names = dict(zip(TESTS, ("业绩分位", "高位减持", "低位回购"), strict=True))
    for key, name in names.items():
        assert f"<strong>{name}</strong><b>{score[key]} / 12</b>" in page, (key, "网页达标项数不符")
    passed = [name for k, name in names.items() if score[k] == 12]
    decision = "通过两期验证　" + "、".join(passed) if passed else "没有候选通过两期验证"
    assert f'<b class="badge">{decision}</b>' in page, "网页裁决不符"
    check_tables(folder, page)
    print("网页曲线、明细和裁决核对通过。", decision)


if __name__ == "__main__":
    verify(sys.argv[1] if len(sys.argv) > 1 else DEFAULT)
