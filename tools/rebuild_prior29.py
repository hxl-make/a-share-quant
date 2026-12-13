"""从 #29 原报告与冻结行情重建 #31 的旧交易分析，只写 reports/issue31_prior.csv。"""

import argparse
import csv
import hashlib
import io
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aquant.engine.ledger import DailyLedgerEngine
from aquant.strategies import Strategy
from aquant.strategies.behavior import observe
from aquant.strength_study import END, EXTERNAL, STRENGTH_ROOT, load_instruments


# #29 提交 7be94ae7a23cf48918e5cdf3d9c0f76046a3cfd2。忽略 BOM 和 Git 行尾转换。
SOURCE_SHA = {
    "closed.csv": "b622247951005f94fcca661d9ba82c2843ff12a5ea2994e871c8d067805b8cad",
    "trades.csv": "9e47cc0747cd8dce180237b804f3b37c6b6d1a9275bec5388e7671d7727c7130",
}


def read_source(folder, name):
    data = (folder / name).read_text(encoding="utf-8-sig")
    if hashlib.sha256(data.encode()).hexdigest() != SOURCE_SHA[name]:
        raise ValueError(f"{name} 与 #29 冻结报告不符。")
    return [r for r in csv.DictReader(io.StringIO(data)) if r["strategy"].startswith("rot_")]


class PriorObserver(Strategy):
    name = "prior_evidence"

    def __init__(self):
        self.days = defaultdict(dict)

    def on_close(self, view, portfolio):
        c = view.aligned_closes
        if len(c) < 21:
            return []
        p = observe(view)
        if not p.valid_window:
            return []
        streak = 0
        for i in range(1, 21):
            if c[-i] <= c[-i - 1]:
                break
            streak += 1
        self.days[str(view.as_of)][view.symbol] = dict(
            ret=c[-1] / c[-2] - 1, r5=c[-1] / c[-6] - 1, r20=c[-1] / c[-21] - 1,
            above=c[-1] / p.high20 - 1, streak=streak, up5=sum(c[-i] > c[-i - 1] for i in range(1, 6)),
            amount=p.amount, vs=p.amount / p.avg_amount, c=c[-1],
        )
        return []


def features(year, db):
    observer = PriorObserver()
    for x in load_instruments(year, db, root=STRENGTH_ROOT).values():
        DailyLedgerEngine().run(x.config, observer, x.bars, x.corp_actions, x.security_info, x.trading_calendar)
    # 排名分母包含未买入的有效股票，价格和因子仅使用信号日当时可见的信息。
    for day in observer.days.values():
        for field in ("r5", "ret", "r20"):
            order = sorted(day, key=lambda s: (-day[s][field], -day[s]["amount"], s))
            for rank, symbol in enumerate(order, 1):
                day[symbol][f"{field}_rank"] = rank
                day[symbol][f"{field}_place"] = Decimal(rank) / len(day)
    return observer.days


def rebuild(year, db, closed, trades):
    panel = features(year, db)
    rows = []
    for r in closed:
        if r["year"] != str(year):
            continue
        key = r["year"], r["strategy"], r["symbol"]
        buy = trades[key + (r["entry_date"], "BUY")]
        sell = trades[key + (r["exit_date"], "SELL")]
        p = panel[r["entry_signal"]][r["symbol"]]
        if (buy["signal_date"] != r["entry_signal"] or Decimal(buy["close_t"]) != p["c"]
                or Decimal(buy["signal_amount"]) != p["amount"]):
            raise ValueError(f"旧买入信号与冻结行情不符 {key} {r['entry_signal']}")
        fees = Decimal(buy["total_fee"]) + Decimal(sell["total_fee"])
        slippage = Decimal(buy["slippage"]) + Decimal(sell["slippage"])
        base, net = Decimal(r["entry_cost_total"]), Decimal(r["net_pnl"])
        gross = net + fees + slippage
        rows.append(dict(
            year=year, strategy=r["strategy"], symbol=r["symbol"], name=r["name"], signal_date=r["entry_signal"],
            buy_date=r["entry_date"], sell_date=r["exit_date"], entry_cost_total=base, fees=fees, slippage=slippage,
            net_pnl=net, gross_pnl=gross, net_rate=net / base, cost_rate=(fees + slippage) / base,
            gross_rate=gross / base, **p,
        ))
    rows.sort(key=lambda a: (-a["net_pnl"], a["strategy"], a["symbol"], a["buy_date"]))
    n = (len(rows) + 19) // 20
    for i, row in enumerate(rows):
        row["bucket"] = "top" if i < n else "bottom" if i >= len(rows) - n else "middle"
    print(f"{year} 年平仓 {len(rows)} 笔，最高、最低净利组各 {n} 笔。", flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="#29 报告目录，包含原始 closed.csv、trades.csv")
    for year in END:
        parser.add_argument(f"--db-{year}", type=Path, default=Path(f"data/{year}.duckdb"))
    args = parser.parse_args()
    closed = read_source(args.report, "closed.csv")
    trades = {(r["year"], r["strategy"], r["symbol"], r["trade_date"], r["side"]): r
              for r in read_source(args.report, "trades.csv")}
    rows = []
    for year in END:
        db = getattr(args, f"db_{year}")
        if not db.is_file():
            parser.error(f"缺少 {year} 年冻结数据库 {db}")
        rows.extend(rebuild(year, db, closed, trades))

    data = io.StringIO(newline="")
    writer = csv.DictWriter(data, rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    digest = hashlib.sha256(data.getvalue().encode()).hexdigest()
    original = STRENGTH_ROOT / "inputs" / "prior29.csv"
    if digest != EXTERNAL[original.name] or data.getvalue() != original.read_text(encoding="utf-8-sig"):
        raise ValueError(f"重建结果与 #31 冻结输入不符，SHA-256 为 {digest}。")
    output = Path("reports/issue31_prior.csv")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(data.getvalue(), encoding="utf-8-sig", newline="")
    print(f"已核对 {len(rows)} 笔，SHA-256（UTF-8 无 BOM、LF）为 {digest}。已写入 {output}")


if __name__ == "__main__":
    main()
