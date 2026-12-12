"""Issue #13 的固定样本研究。默认只读本地快照，校验失败即停止，禁止按结果换样本。"""

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from statistics import mean, median, quantiles
from tempfile import TemporaryDirectory

from aquant.data.store import DataStore
from aquant.models import Side
from aquant.report.batch_html import _safe_csv_text
from aquant.runner import run_single_backtest
from aquant.strategies import Strategy, get_strategy


NAMES = {
    "ma_cross": "均线基线",
    "first_limit_follow": "首板次日跟随",
    "n_limit_reseal": "N 字再封板",
    "broken_limit_rebound": "断板反弹",
}
CASH = Decimal("100000.00")
END = {2025: date(2025, 12, 31), 2026: date(2026, 11, 30)}
COUNTS = {2025: {"success": 351}, 2026: {"success": 242, "skipped": 55, "failed": 3}}
INPUT_SHA = {
    2025: "57abdcc6b941224b237fc650f101ef4e32b012f0bd006148dc96e7156e77bed6",
    2026: "43bf25d4f7e55338d0755e548709995e7ece95ca730ad5ec1c355510656597b2",
}


def digest(records):
    data = json.dumps(records, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def market_digest(bundle):
    """除了收盘和账户结果，还锁定三种形态用到的原始高低价、昨收、成交量等。"""
    return digest({
        "bars": [asdict(b) for b in bundle.bars], "calendar": bundle.trading_calendar,
        "actions": [asdict(a) for a in bundle.corp_actions], "security": asdict(bundle.security_info),
    })


def ledger_digest(result):
    return digest({key: [asdict(v) for v in getattr(result, key)]
                   for key in ("trades", "closed_trades", "daily_equity", "dividends", "rejections")})


def load_pool(folder, year):
    path = Path(folder) / f"{year}.csv"
    # 忽略 BOM 和 Git 在 Windows 上自动转换的行尾。
    content = path.read_text(encoding="utf-8-sig")
    if hashlib.sha256(content.encode()).hexdigest() != INPUT_SHA[year]:
        raise ValueError(f"{year} 年 #11 输入清单校验失败。")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (Counter(r["status"] for r in rows) != COUNTS[year]
            or len({r["code"] for r in rows}) != len(rows)):
        raise ValueError(f"{year} 年样本计数或代码不符。")
    return rows


def read_market(store, record, start, end, fetch_missing=False):
    code = record["code"]
    sid = record["snapshot_id"]
    if not store.has_snapshot(sid):
        # 其他机器可以使用内容完全相同的快照，不依赖本机路径或抓取时间。
        cached = store.find_latest_snapshot(code, start, end, require_valid=True)
        if cached and market_digest(store.load_snapshot(cached.snapshot_id)) == record["market_sha256"]:
            sid = cached.snapshot_id
        elif fetch_missing:
            from aquant.data.baostock_src import fetch_from_baostock

            raw = fetch_from_baostock(code, start, end)
            if raw.warnings:
                raise ValueError(f"{code} 免费源数据不完整，停止复现。{raw.warnings}")
            meta = store.write_snapshot(
                code, start, end, raw.bars, raw.trading_calendar, raw.corp_actions, raw.security_info,
                "baostock", has_independent_calendar=True, has_corp_actions=True, has_security_status=True,
            )
            sid = meta.snapshot_id
        else:
            raise ValueError(f"{code} 缺少匹配的本地快照 {sid}，请使用冻结数据库或显式指定 --fetch-missing。")
    bundle = store.load_snapshot(sid)
    if market_digest(bundle) != record["market_sha256"]:
        raise ValueError(f"{code} 的行情、日历、证券资料或公司行为与冻结数据不符，不能替换原样本。")
    return bundle


class SignalLog(Strategy):
    """只观察收盘意图。撮合、拒单、费用和持仓仍全部由原账本决定。"""

    def __init__(self, name):
        self.strategy = get_strategy(name)
        self.name = self.strategy.name
        self.intents = []

    def params(self):
        return self.strategy.params()

    def on_close(self, view, portfolio):
        orders = self.strategy.on_close(view, portfolio)
        self.intents.extend(orders)
        return orders


def attempts(identity, intents, result):
    """保留拒单重试的每一次结果和末日未到执行日的信号，绝不从成交反推信号。"""
    events = defaultdict(list)
    for event in result.trades + result.rejections:
        events[event.signal_date, event.side].append(event)
    for intent in intents:
        matched = sorted(events.pop((intent.signal_date, intent.side), []), key=lambda a: a.trade_date)
        if not matched and intent.signal_date != result.daily_equity[-1].trade_date:
            raise ValueError(f"{identity} 非末日信号缺少成交或拒单。")
        if intent.side == Side.BUY and len(matched) > 1:
            raise ValueError(f"{identity} 买单被重复执行。")
        for i, event in enumerate(matched or [None], 1):
            if event is not None and intent.signal_date >= event.trade_date:
                raise ValueError(f"{identity} 出现信号当日或更早的交易。")
            yield dict(
                **identity, signal_date=str(intent.signal_date), side=intent.side.value,
                reason=intent.reason, attempt=i, trade_date=str(event.trade_date) if event else "",
                status="end" if not event else "filled" if hasattr(event, "fill_price") else "rejected",
                reject_code=getattr(event, "reason_code", ""), reject_detail=getattr(event, "reason_detail", ""),
                quantity=getattr(event, "quantity", None), raw_open=getattr(event, "raw_open_price", None),
                price=getattr(event, "fill_price", None), fee=getattr(event, "total_fee", None),
            )
    if events:
        raise ValueError(f"{identity} 有未关联信号的交易或拒单。")


@dataclass
class Period:
    year: int
    accounts: list = field(default_factory=list)
    signals: list = field(default_factory=list)
    closed: list = field(default_factory=list)
    nav: list = field(default_factory=list)
    distribution: list = field(default_factory=list)
    summary: list = field(default_factory=list)

    def record(self, identity, bundle, source):
        key = identity["strategy"]
        log = SignalLog(key)
        result, _, _ = run_single_backtest(
            bundle, identity["code"], date(self.year, 1, 1), END[self.year], log, CASH, 1,
            write_reports=False,
        )
        checksum = ledger_digest(result)
        if key == "ma_cross" and checksum != source["ledger_sha256"]:
            raise ValueError(f"{identity} 的基线逐日账本与 Issue #11 不一致。")
        if not self.nav:
            self.nav = [dict(trade_date=str(d.trade_date), **dict.fromkeys(NAMES, Decimal(0)))
                        for d in result.daily_equity]
        for day, value in zip(self.nav, result.daily_equity, strict=True):
            if day["trade_date"] != str(value.trade_date):
                raise ValueError(f"{identity} 组合交易日不一致。")
            day[key] += value.equity
        self.signals.extend(attempts(identity, log.intents, result))
        for trade in result.closed_trades:
            self.closed.append({**identity, **asdict(trade)})
        buys = [order for order in log.intents if order.side == Side.BUY]
        rejected = Counter(r.reason_code for r in result.rejections)
        fields = ("net_return", "max_drawdown", "trade_count", "buy_count", "sell_count",
                  "closed_trade_count", "closed_trade_wins", "win_rate", "total_fees",
                  "final_equity", "final_shares", "rejection_count")
        self.accounts.append(dict(
            **identity, status="success", reason_code="ok", reason_detail="",
            buy_signals=len(buys), sell_signals=len(log.intents) - len(buys),
            first_signal=str(buys[0].signal_date) if buys else "",
            first_reason=buys[0].reason if buys else "区间内空仓时未触发买入",
            limit_up_rejects=rejected["LIMIT_UP_OPEN"], limit_down_rejects=rejected["LIMIT_DOWN_OPEN"],
            **{f: result.metrics[f] for f in fields}, ledger_sha256=checksum,
        ))

    def finish(self):
        for key in NAMES:
            rows = [r for r in self.accounts if r["strategy"] == key]
            counts = Counter(r["status"] for r in rows)
            if counts != COUNTS[self.year] or len({r["code"] for r in rows}) != len(rows):
                raise ValueError(f"{self.year} {key} 状态或样本数不符。")
            ok = [r for r in rows if r["status"] == "success"]
            for day in self.nav:
                day[key] = float(day[key] / (CASH * len(ok)))
            summary = summarize(self.year, key, counts, ok)
            if abs(self.nav[-1][key] - 1 - summary["mean_net_return"]) > 1e-12:
                raise ValueError(f"{self.year} {key} 组合净值与组均值不符。")
            self.summary.append(summary)
            for i, r in enumerate(sorted(ok, key=lambda x: (x["net_return"], x["code"]))):
                self.distribution.append(dict(strategy=key, percentile=i / (len(ok) - 1),
                                              code=r["code"], net_return=r["net_return"]))


def summarize(year, key, counts, ok):
    n = len(ok)
    rets = [r["net_return"] for r in ok]
    drawdowns = sorted(r["max_drawdown"] for r in ok)
    p90 = quantiles(drawdowns, n=10, method="inclusive")[-1]
    totals = {name: sum(r[name] for r in ok) for name in (
        "trade_count", "buy_count", "sell_count", "closed_trade_count", "closed_trade_wins",
        "buy_signals", "sell_signals", "rejection_count", "limit_up_rejects", "limit_down_rejects",
    )}
    closed = totals["closed_trade_count"]
    profit = sum(v > 0 for v in rets)
    return dict(year=year, strategy=key, pool_total=counts.total(), success=n,
                skipped=counts["skipped"], failed=counts["failed"], pending=0, running=0,
                profitable_count=profit, profitable_ratio=profit / n,
                win_rate=totals["closed_trade_wins"] / closed if closed else None,
                mean_net_return=mean(rets), median_net_return=median(rets),
                median_max_drawdown=median(drawdowns), p90_max_drawdown=p90,
                triggered_accounts=sum(r["buy_signals"] > 0 for r in ok),
                zero_trades=sum(not r["trade_count"] for r in ok),
                final_positions=sum(r["final_shares"] > 0 for r in ok),
                total_fees=sum(Decimal(r["total_fees"]) for r in ok), **totals)


def run_period(year, folder, db, fetch_missing=False):
    study = Period(year)
    store = DataStore(db)
    for source in load_pool(folder, year):
        bundle = None
        if source["status"] == "success":
            bundle = read_market(store, source, date(year, 1, 1), END[year], fetch_missing)
        for key in NAMES:
            identity = dict(year=year, strategy=key, code=source["code"], name=source["name"])
            if bundle is None:
                # 复用 #11 的资格审计，跳过和失败不作为现金账户。
                study.accounts.append({**identity, **{f: source[f] for f in ("status", "reason_code", "reason_detail")}})
            else:
                study.record(identity, bundle, source)
    study.finish()
    return study


def verdict(periods, key):
    for p in periods:
        by_name = {r["strategy"]: r for r in p.summary}
        current, base = by_name[key], by_name["ma_cross"]
        for metric in ("win_rate", "profitable_ratio", "mean_net_return"):
            if current[metric] is None or base[metric] is None or current[metric] <= base[metric]:
                return False
    return True


def _csv(path, rows):
    columns = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _safe_csv_text(v) if isinstance(v, str) else v for k, v in row.items()})


def export_tables(folder, periods):
    for filename, field_name in (("summary", "summary"), ("accounts", "accounts"),
                                 ("signals", "signals"), ("closed_trades", "closed")):
        _csv(folder / f"{filename}.csv", [row for p in periods for row in getattr(p, field_name)])
    for p in periods:
        _csv(folder / f"{p.year}_nav.csv", p.nav)
        _csv(folder / f"{p.year}_distribution.csv", p.distribution)


def publish(folder, periods):
    from aquant.report.pattern_html import render_study

    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    passed = [NAMES[k] for k in NAMES if k != "ma_cross" and verdict(periods, k)]
    with TemporaryDirectory(dir=folder) as temp:
        stage = Path(temp)
        export_tables(stage, periods)
        page = render_study(periods, NAMES, passed)
        (stage / "index.html").write_text(page, encoding="utf-8", newline="\n")
        for output in sorted(stage.iterdir()):
            output.replace(folder / output.name)
    return folder / "index.html"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", default="docs/reports/issue13_daily_patterns/inputs")
    parser.add_argument("--db-2025", default="data/2025.duckdb")
    parser.add_argument("--db-2026", default="data/2026.duckdb")
    parser.add_argument("--output-dir", default="reports/issue13")
    parser.add_argument("--fetch-missing", action="store_true", help="允许从免费 BaoStock 补取缺失快照，仍须通过校验")
    args = parser.parse_args()
    periods = []
    for year, db in ((2025, args.db_2025), (2026, args.db_2026)):
        print(f"正在验证 {year} 年样本并运行四套策略……", flush=True)
        periods.append(run_period(year, args.inputs, db, args.fetch_missing))
    print(f"完成。离线报告位于 {publish(args.output_dir, periods)}")


if __name__ == "__main__":
    main()
