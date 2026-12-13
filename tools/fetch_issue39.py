"""取沪深 300 年末时点成分、证券信息、日历和 20 天预热加全年不复权数据。"""
import csv
import json
import os
import socket
import argparse
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path

import baostock as bs

from aquant.config import classify_symbol_prefix, to_baostock_code
from aquant.data import baostock_src as src
from aquant.oos_data import DATA, constituents

START = date(2023, 12, 4)
END = date(2024, 12, 31)


def save(path, obj):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


def login():
    socket.setdefaulttimeout(30)
    src._raise_if_result_error(bs.login(), "login", "login")


def logout():
    try:
        bs.logout()
    except Exception:
        pass


def query(symbol):
    code = to_baostock_code(symbol)
    bars = src._query_raw_bars(symbol, code, START.isoformat(), END.isoformat())
    if not bars:
        raise ValueError(f"{symbol} 缺少日线")
    actions, warnings = src._query_corp_actions(symbol, code, START, END, bars=bars)
    return dict(symbol=symbol, bars=[asdict(b) for b in bars],
                actions=[asdict(a) for a in actions], warnings=warnings)


def prepare(root):
    root.mkdir(exist_ok=True, parents=True)
    if (root / "paused").exists():
        raise RuntimeError("上次免费源提示暂停，请先核实服务可用性。")
    login()
    try:
        path = root / "hs300.csv"
        if not path.exists():
            rows = src._consume_result_rows(bs.query_hs300_stocks(date="2023-12-31"), "hs300")
            with path.open("x", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, ["updateDate", "code", "code_name"], lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
        codes = {r["code"] for r in constituents(path)}
        if not (root / "calendar.json").exists():
            save(root / "calendar.json", src._query_trade_calendar("2023-11-01", "2024-12-31"))
        if not (root / "basic.json").exists():
            basic = src._consume_result_rows(bs.query_stock_basic(), "stock_basic")
            records = {r["code"]: r for r in basic if r["code"] in codes}
            if set(records) != codes:
                raise ValueError("证券信息不全。")
            save(root / "basic.json", records)
    finally:
        logout()


def collect(root):
    folder = root / "raw"
    folder.mkdir(exist_ok=True)
    with (root / "hs300.csv").open(encoding="utf-8-sig", newline="") as f:
        items = [r["code"][3:]+"."+r["code"][:2].upper() for r in csv.DictReader(f)]
    codes = [x for x in items if classify_symbol_prefix(x)[1] == "MAINBOARD"]
    start = time.monotonic()
    login()
    try:
        for i, symbol in enumerate(codes):
            path = folder / f"{symbol}.json"
            if path.exists():
                continue
            for attempt in range(3):
                if (root / "paused").exists():
                    raise RuntimeError("免费源暂停，停止新请求。")
                try:
                    item = query(symbol)
                    save(path, item)
                    if i % 5 == 0 or item["warnings"]:
                        print(i, symbol, len(item["bars"]), item["warnings"],
                              round(time.monotonic() - start, 1), flush=True)
                    break
                except src.SourceRateLimitError as e:
                    (root / "paused").write_text(str(e), encoding="utf-8")
                    raise
                except Exception as e:
                    print(symbol, repr(e), flush=True)
                    logout()
                    if attempt == 2:
                        raise
                    time.sleep(3 * (1 + attempt))
                    login()
            time.sleep(0.2)
    finally:
        logout()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()
    prepare(args.data)
    collect(args.data)
