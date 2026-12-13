"""Issue #17 从沪深股票日线重建逐日情绪指标。默认只读，显式允许时可补取缺失文件。"""

import argparse
import csv
import hashlib
from bisect import bisect_left
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path("docs/reports/issue17_sentiment")
CALENDAR_SHA = "6f295a6938523b3e5034012bb663786c33634b67683191fbb65447ec04650620"
UNIVERSE_SHA = "d4d408ebcd011035cc1a964116972d0ef0b7a061aa72f6119a909b7391aab223"
MARKET_SHA = "835d40684478a2e300c09e2604bfd98774a5318544a513bf906bb82d319194b5"
PHASES = ("冰点", "高潮", "修复", "发酵", "退潮", "分歧", "无观测")
COUNTERS = (
    "listed", "rows", "missing", "ipo_excluded", "suspended", "st", "invalid", "outside",
    "eligible", "up", "down", "flat", "limit_up", "limit_down", "max_streak", "repeaters",
    "prior_count", "observed", "losers", "continued", "broken", "excluded", "premium_units",
)
SCALE = 10**12
CENT = Decimal("0.01")


def checked_csv(path, expected):
    """统一 BOM 和 Windows 行尾后验证冻结快照。"""
    text = Path(path).read_text(encoding="utf-8-sig")
    if hashlib.sha256(text.encode()).hexdigest() != expected:
        raise ValueError(f"{path} 与登记研究的冻结输入不符。")
    return list(csv.DictReader(text.splitlines(), strict=True))


def classify(row, previous):
    """仅使用当日计数和昨日溢价的符号，不按全年分位或后续走势标注。"""
    up, down = row["up"], row["down"]
    if not (up + down) or not row["observed"]:
        return "无观测"
    positive = row["premium_units"] > 0
    if 3 * up <= down and not positive:
        return "冰点"
    if up >= 3 * down and positive:
        return "高潮"
    if previous and previous["observed"] and previous["premium_units"] <= 0 and positive:
        return "修复"
    if up > down and positive:
        return "发酵"
    if up <= down and not positive:
        return "退潮"
    return "分歧"


def _prices(bar, ratio):
    """返回有效价格与收盘板状态，或该日无法参与比较的原因。"""
    close, ref, status, st = bar
    if status == "0":
        return "suspended"
    if st == "1":
        return "st"
    if status != "1" or st != "0":
        return "invalid"
    try:
        price, prior = Decimal(close), Decimal(ref)
    except InvalidOperation:
        return "invalid"
    if not price.is_finite() or not prior.is_finite() or price <= 0 or prior <= 0:
        return "invalid"
    high = (prior * (1 + ratio)).quantize(CENT, rounding=ROUND_HALF_UP)
    low = (prior * (1 - ratio)).quantize(CENT, rounding=ROUND_HALF_UP)
    if not low <= price <= high:
        return "outside"
    return price, prior, price == high, price == low


def _collect(day, bar, ratio, new_listing, streak):
    day["listed"] += 1
    if bar is None:
        day["missing"] += 1
        return 0
    day["rows"] += 1
    if new_listing:
        day["ipo_excluded"] += 1
        return 0
    values = _prices(bar, ratio)
    if isinstance(values, str):
        day[values] += 1
        return 0
    close, ref, at_high, at_low = values
    day["eligible"] += 1
    day["up" if close > ref else "down" if close < ref else "flat"] += 1
    day["limit_up"] += at_high
    day["limit_down"] += at_low
    if streak:
        day["observed"] += 1
        day["losers"] += close < ref
        day["continued" if at_high else "broken"] += 1
        day["premium_units"] += int(((close / ref - 1) * SCALE).to_integral_value(rounding=ROUND_HALF_UP))
    current = streak + 1 if at_high else 0
    day["max_streak"] = max(day["max_streak"], current)
    day["repeaters"] += current >= 2
    return current


def _finish(days):
    previous = None
    for day in days:
        stamp = day["trade_date"]
        if not day["listed"] or 100 * day["rows"] < 99 * day["listed"]:
            raise ValueError(f"{stamp} 已上市股票行情覆盖率低于 99%，停止核验。")
        if previous and stamp[:4] != previous["trade_date"][:4]:
            previous = None
        day["prior_count"] = previous["limit_up"] if previous else 0
        n = day["observed"]
        day["excluded"] = day["prior_count"] - n
        if day["excluded"] < 0 or day["continued"] != day["repeaters"]:
            raise ValueError(f"{stamp} 连板与昨日板组不符。")
        m = day["up"] + day["down"]
        day["breadth"] = day["up"] / m if m else None
        day["premium"] = day["premium_units"] / (n * SCALE) if n else None
        day["loss_ratio"] = day["losers"] / n if n else None
        day["phase"] = classify(day, previous)
        previous = day
    return days


def aggregate(calendar, universe, read_stock):
    """日历前五个交易日只用于计算上市年龄，禁止跨年带入连板和溢价。"""
    dates = calendar[5:]
    days = [dict(trade_date=d, **dict.fromkeys(COUNTERS, 0)) for d in dates]
    for security in universe:
        code, ipo, end = (security[k] for k in ("code", "ipo_date", "out_date"))
        start = bisect_left(dates, ipo)
        stop = bisect_left(dates, end) if end else len(dates)
        # 若上市日早于日历最早一天，则在首个研究日已满足五日间隔。
        eligible_from = bisect_left(calendar, ipo)
        ratio = Decimal("0.20") if code.startswith(("sh.68", "sz.30")) else Decimal("0.10")
        history = read_stock(code)
        streak = 0
        for j in range(start, stop):
            if j == start or dates[j][:4] != dates[j-1][:4]:
                streak = 0
            streak = _collect(days[j], history.get(dates[j]), ratio, j < eligible_from, streak)
    return _finish(days)


def parse_bars(text, code):
    data = {}
    for row in csv.reader(text.splitlines(), strict=True):
        if len(row) != 5 or row[0] in data:
            raise ValueError(f"{code} 日线列数错误或交易日重复。")
        data[row[0]] = row[1:]
    if not data:
        raise ValueError(f"{code} 缺少全部行情。")
    return data


def _download(bs, code):
    result = bs.query_history_k_data_plus(
        code, "date,close,preclose,tradestatus,isST", start_date="2025-01-01", end_date="2026-11-30",
        frequency="d", adjustflag="3",
    )
    lines = []
    while result.error_code == "0" and result.next():
        lines.append(",".join(result.get_row_data()) + "\n")
    if result.error_code != "0":
        raise RuntimeError(f"{code} {result.error_code} {result.error_msg}")
    return "".join(lines)


def fetch_missing_bars(universe, folder):
    """单连接按需抓取，已就绪文件保留。若遇源端错误则停止，重试可以续跑。"""
    import time
    import baostock as bs

    folder.mkdir(parents=True, exist_ok=True)
    absent = [s["code"] for s in universe if not (folder / f"{s['code']}.csv").is_file()]
    if not absent:
        return
    result = bs.login()
    if result.error_code != "0":
        raise RuntimeError(result.error_msg)
    try:
        for i, code in enumerate(absent, 1):
            content = _download(bs, code)
            parse_bars(content, code)
            with TemporaryDirectory(dir=folder) as tmp:
                path = Path(tmp) / f"{code}.csv"
                path.write_bytes(content.encode())
                path.replace(folder / path.name)
            if i % 50 == 0:
                print(f"补取 {i}/{len(absent)}", flush=True)
            time.sleep(.2)
    finally:
        bs.logout()


def build(inputs, folder, fetch_missing=False):
    days = [r["trade_date"] for r in checked_csv(inputs / "calendar.csv", CALENDAR_SHA)]
    universe = checked_csv(inputs / "universe.csv", UNIVERSE_SHA)
    if fetch_missing:
        fetch_missing_bars(universe, folder)

    def read_stock(code):
        path = folder / f"{code}.csv"
        if not path.is_file():
            raise ValueError(f"缺少 {path}。请使用冻结文件或显式指定 --fetch-missing。")
        return parse_bars(path.read_text(encoding="utf-8-sig"), code)

    return aggregate(days, universe, read_stock)


def save_market(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def load_market(path):
    rows = checked_csv(path, MARKET_SHA)
    for r in rows:
        for field in COUNTERS:
            r[field] = int(r[field])
        for field in ("breadth", "premium", "loss_ratio"):
            r[field] = float(r[field]) if r[field] else None
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=ROOT / "inputs")
    parser.add_argument("--bars", type=Path, default=Path("data/market"))
    parser.add_argument("--output", type=Path, default=Path("reports/market.csv"))
    parser.add_argument("--fetch-missing", action="store_true")
    args = parser.parse_args()
    rows = build(args.inputs, args.bars, args.fetch_missing)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent) as tmp:
        result = Path(tmp) / "market.csv"
        save_market(result, rows)
        load_market(result)
        result.replace(args.output)
    print(f"沪深情绪指标已校验，共 {len(rows)} 日。输出至 {args.output}")


if __name__ == "__main__":
    main()
