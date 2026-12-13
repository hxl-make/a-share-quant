"""年度名单只切换可交易集合，留池证券保留从首次预热开始的整段时间轴。"""

import csv
import hashlib
from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from aquant.engine.portfolio import Instrument
from aquant.models import DailyBar
from aquant.engine.ledger import DailyLedgerEngine
from aquant.strength import _Observer, rank_day
from aquant.strength_study import rank_evidence
from aquant.years_data import PERIODS, ROOT, as_csv, calendar, file_digest, inventory

INVENTORY_SHA = {
    2023: "e93e79166e3d96e562e6f4404b08b13579051c70f5eb58eac3fe60baa1f7c5f4",
    2024: "0d639b86489dce3a3dc1a1e81998409a6335fa2c38eefe89851c9b01d07698b0",
    2025: "96dac5330b862c844a2bed61e70faf41e1a29e47d2606d996eb0b3a4f13df4c7",
    2026: "648b3ffb8bb87eb6d913bcb95a29f3a7b382a4f69e827d07714bcc300c886b2e",
}
EXIT_SHA = "038a30c1b6bddbf12515906b781131749510e56e31edd2feba9b883991184e70"
LEGACY = Path("docs/issue41_sources/legacy.csv")
LEGACY_SHA = "189f3242fea8cd48449ae6b4b9a4b5ce2dd47df5a083f3d64323c7f28a4d18cc"


def exit_bars(root):
    """仅供调出标的清仓。原始首日无公司行为，异常或不足时拒绝结束持仓。"""
    path = root / "exit.csv"
    if file_digest(path) != EXIT_SHA:
        raise ValueError("调出股首个开市日的行情摘要不符。")
    result = {}
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            s, d = r["symbol"], date.fromisoformat(r["trade_date"])
            if r["adjustflag"] != "3" or r["price_factor"] or str(d) != PERIODS[d.year][2]:
                raise ValueError(f"{d} {s} 调出首日的除权或日期异常。")
            result[d.year, s] = DailyBar(
                s, d, *(Decimal(r[k]) for k in ("open", "high", "low", "close", "preclose")),
                int(r["volume"]), Decimal(r["amount"]), r["tradestatus"] == "0", r["isST"] == "1",
                source="baostock_archive",
            )
    return result


def extend(old, new):
    # 只追加新一年的交易日。跨年重叠的 20 天不能被重复记账。
    if ([b.trade_date for b in old.bars[-20:]] != [b.trade_date for b in new.bars[:20]]
            or [b.close for b in old.bars[-20:]] != [b.close for b in new.bars[:20]]):
        raise ValueError("跨年预热日期或价格有差异。")
    first = new.trading_calendar[20]
    return Instrument(replace(old.config, end_date=new.config.end_date),
                      tuple(old.bars) + tuple(new.bars[20:]),
                      tuple(old.corp_actions) + tuple(a for a in new.corp_actions if a.ex_date >= first),
                      old.security_info, tuple(old.trading_calendar) + tuple(new.trading_calendar[20:]))


def prepare(root):
    if file_digest(LEGACY) != LEGACY_SHA:
        raise ValueError("历史对照表已变化。")
    spans, active, eligible, names = [], {}, {}, {}
    days = []
    tails = exit_bars(root)
    for y in PERIODS:
        rows, pool = inventory(root, y)
        digest = hashlib.sha256(as_csv(rows).encode()).hexdigest()
        if digest != INVENTORY_SHA[y] or file_digest(ROOT / "inputs" / f"{y}.csv") != digest:
            raise ValueError(f"{y} 清单或行情摘要与已冻结样本不符。")
        daily = calendar(root, y)[20:]
        days.extend(daily)
        eligible[y] = set(pool)
        for symbol in sorted(set(active) - set(pool)):
            old = active.pop(symbol)
            tail = tails.pop((y, symbol))
            if old.bars[-1].close != tail.preclose or tail.trade_date != daily[0]:
                raise ValueError(f"{symbol} 调出首日前收与年末不符。")
            spans.append(replace(old, config=replace(old.config, end_date=tail.trade_date),
                                 bars=tuple(old.bars) + (tail,),
                                 trading_calendar=tuple(old.trading_calendar) + (tail.trade_date,)))
        for symbol, x in pool.items():
            names.setdefault(symbol, x.security_info.name)
            active[symbol] = extend(active[symbol], x) if symbol in active else x
        print(y, len(pool), "只合格股票", len(daily), "个交易日", flush=True)
    if tails:
        raise ValueError("存在未使用的调出行情。")
    spans.extend(active.values())
    return spans, eligible, names, days


def panel(spans, eligible, days):
    # 按与交易完全一致的连续时间轴对齐价格，过滤调出后的清仓日。
    by_day = defaultdict(list)
    for x in sorted(spans, key=lambda item: (item.config.symbol, item.config.start_date)):
        DailyLedgerEngine().run(x.config, _Observer(by_day), x.bars, x.corp_actions,
                                x.security_info, x.trading_calendar)
    ranks, leaders = [], []
    for day in days:
        rows = [r for r in by_day.pop(day) if r["symbol"] in eligible[day.year]]
        if len(rows) < 5:
            raise ValueError(f"{day} 有效全池不足五只。")
        leaders.extend(r for r in rank_day(rows) if r["strategy"] == "strong_reclaim")
        ranks.extend(dict(year=day.year, **{k: r[k] for k in (
            "date", "symbol", "score_reclaim", "amount_rank", "rank_reclaim")})
                     for r in rank_evidence(day.year, rows))
    return ranks, leaders
