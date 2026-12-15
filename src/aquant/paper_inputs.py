"""#47 逐日输入。盘后整池齐备才结算，缺数不能通过删股修补。"""

import csv
import hashlib
import json
from dataclasses import asdict
from datetime import date
from decimal import Decimal

from aquant.config import classify_symbol_prefix
from aquant.data.baostock_src import BaoStockFetchResult
from aquant.engine.portfolio import Instrument
from aquant.models import BacktestConfig, CorporateAction, DailyBar, SecurityInfo
from aquant.paper_feed import validate_market
from aquant.rolling_inputs import INVENTORY_SHA
from aquant.years_data import ROOT, constituents, decode, file_digest


def encode(obj):
    return json.dumps(obj, default=str, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def universe(rows, year):
    """仅在年末取下一年名单。2026 沿用 #41 于 11 月 30 日已核实的样本。"""
    dates = {date.fromisoformat(r["updateDate"]) for r in rows}
    if (len(rows) != 300 or len({r["code"] for r in rows}) != 300 or len(dates) != 1
            or not all((d.year, d.month) == (year - 1, 12) for d in dates)):
        raise ValueError(f"{year} 需要上年末 300 只互不重复的时点成分，请核实成分日期。")
    names = {}
    for row in rows:
        code = row["code"]
        symbol = code[3:] + "." + code[:2].upper()
        if code[:3] not in ("sh.", "sz.") or not row["code_name"] or symbol in names:
            raise ValueError("沪深 300 名单代码、名称异常。")
        if classify_symbol_prefix(symbol)[1] == "MAINBOARD":
            names[symbol] = row["code_name"]
    if year == 2026:
        path = ROOT / "inputs/2026.csv"
        if file_digest(path) != INVENTORY_SHA[year] or rows != constituents(year):
            raise ValueError("#41 的 2026 年名单或资格清单有变化。")
        with path.open(encoding="utf-8-sig", newline="") as f:
            active = {r["code"] for r in csv.DictReader(f) if r["status"] == "success"}
        if len(active) != 245 or not active <= names.keys():
            raise ValueError("2026 合格股集合异常。")
        names = {s: names[s] for s in sorted(active)}
    if len(names) < 5:
        raise ValueError("成分池不足五只。")
    return names


def read_market(item):
    return BaoStockFetchResult(
        SecurityInfo(**item["security_info"]),
        tuple(DailyBar(**r) for r in item["bars"]),
        tuple(date.fromisoformat(d) for d in item["trading_calendar"]),
        tuple(CorporateAction(**r) for r in item["corp_actions"]),
        tuple(item["warnings"]),
    )


def market(feed, folder, symbol, sessions):
    """同一批次失败后复用已下载的完整证券。缓存不代表一次入账。"""
    path = folder / f"{symbol}.json"
    if path.exists():
        record = json.loads(path.read_text(encoding="utf-8"))
        if digest(encode(record["data"])) != record["sha256"]:
            raise ValueError(f"下载缓存损坏 {path}")
        data = read_market(json.loads(encode(record["data"]), object_hook=decode))
    else:
        data = feed.market(symbol, sessions)
    if (data.security_info.symbol != symbol or list(data.trading_calendar) != sessions
            or len(data.bars) != len(sessions)):
        raise ValueError(f"{symbol} 行情或交易日不完整。")
    validate_market(data)
    if not path.exists():
        item = asdict(data)
        temp = path.with_suffix(".tmp")
        temp.write_text(encode(dict(data=item, sha256=digest(encode(item)))), encoding="utf-8")
        temp.replace(path)
    return data


def collect(feed, root, days, calendar, symbols, existing):
    """拉取连续一批开市日。留池股仅追加缺口，新股一次取足 20 个开市日预热。"""
    existing = set(existing)  # 发布每日日结时 history.series 也会追加股票
    start = calendar.index(days[0])
    if start < 20:
        raise ValueError("日历不足 20 个预热开市日。")
    warm = calendar[start - 20:start]
    sessions = [warm[-1], *days]
    closes = feed.index(sessions[0], sessions[-1])
    if set(closes) != set(sessions) or any(not x.is_finite() or x <= 0 for x in closes.values()):
        raise ValueError("沪深 300 指数缺日或价格无效。")
    folder = root / "downloads" / f"{days[0]}_{days[-1]}"
    folder.mkdir(parents=True, exist_ok=True)
    data = {}
    for symbol in sorted(symbols):
        dates = list(days) if symbol in existing else warm + list(days)
        data[symbol] = market(feed, folder, symbol, dates)
    for i, day in enumerate(days):
        rows = {}
        for symbol, bundle in data.items():
            j = i if symbol in existing else i + 20
            first = not i and symbol not in existing
            bars = bundle.bars[:j + 1] if first else bundle.bars[j:j + 1]
            actions = [asdict(a) for a in bundle.corp_actions if bars[0].trade_date <= a.ex_date <= day]
            row = dict(bars=[asdict(b) for b in bars], actions=actions)
            if first:
                info = asdict(bundle.security_info)
                if info["out_date"] and info["out_date"] > day:
                    info["out_date"] = None
                row["security"] = info
            rows[symbol] = row
        yield dict(day=str(day), index=str(closes[day]), prev_index=str(closes[sessions[i]]),
                   prev_day=str(sessions[i]), rows=rows)


class History:
    """由只增的日快照恢复同一账户。交易日分组后再交给冻结引擎逐日复算。"""

    def __init__(self):
        self.days, self.index, self.series = [], {}, {}
        self.names = {2026: universe(constituents(2026), 2026)}
        self.result = None

    def required(self, year):
        symbols = set(self.names[year])
        if self.days and year > self.days[-1].year:
            # 调出首日保留整组旧股，次日起只跟踪仍有仓位或未结现金的调出股。
            symbols.update(self.names[year - 1])
        elif self.result:
            symbols.update(r["symbol"] for r in self.result.holdings if r["date"] == self.days[-1])
            symbols.update(r["symbol"] for r in self.result.dividends
                           if r["gross_cash_amount"] > 0 and r["settled_date"] is None)
        return symbols

    def append(self, frame):
        day, prev = date.fromisoformat(frame["day"]), date.fromisoformat(frame["prev_day"])
        if (prev >= day or (self.days and (prev != self.days[-1] or self.index[prev] != Decimal(frame["prev_index"])))):
            raise ValueError("指数前收或日历与已存日结不符。")
        if any(not Decimal(frame[key]).is_finite() or Decimal(frame[key]) <= 0 for key in ("index", "prev_index")):
            raise ValueError("指数收盘无效。")
        if "next_pool" in frame:
            self.names[day.year + 1] = universe(frame["next_pool"], day.year + 1)
        self.index[prev], self.index[day] = Decimal(frame["prev_index"]), Decimal(frame["index"])
        for symbol, row in frame["rows"].items():
            if symbol not in self.series:
                self.series[symbol] = (SecurityInfo(**row["security"]), [], [])
            _, bars, actions = self.series[symbol]
            if bars and bars[-1].close != row["bars"][0]["preclose"] and not row["actions"]:
                raise ValueError(f"{symbol} {day} 跨批次前收不连续，请核对公司行为。")
            bars.extend(DailyBar(**b) for b in row["bars"])
            actions.extend(CorporateAction(**a) for a in row["actions"])
        self.days.append(day)

    def run(self):
        from aquant.paper_engine import run

        spans = []
        for symbol, (info, bars, actions) in self.series.items():
            dates = tuple(b.trade_date for b in bars)
            cfg = BacktestConfig(symbol, dates[0], dates[-1])
            spans.append(Instrument(cfg, bars, actions, info, dates))
        self.result, leaders = run(spans, {y: set(v) for y, v in self.names.items()}, self.days)
        return self.result, leaders
