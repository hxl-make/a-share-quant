"""从平仓和成交表复核 #26 的参照诊断。只用标准库，同样可读取 #23 原始报表。"""

import csv
import sys
from collections import Counter
from decimal import Decimal as D
from pathlib import Path


DEFAULT = Path(__file__).resolve().parents[1] / "docs/reports/issue26_dual"


def read(folder, name):
    with (folder / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r["strategy"] == "ma_anchor_break"]


def explain(year, orders, closes):
    fills = {(r["code"], r["side"], r["trade_date"]): r for r in orders if r["status"] == "filled"}
    paired = set()
    gains, losses, costs, slips = (D(0) for _ in range(4))
    flipped = 0
    entries = Counter()
    exits = Counter()
    count = (len(closes) + 19) // 20
    ordered = sorted(closes, key=lambda r: -D(r["net_pnl"]))
    for i, row in enumerate(ordered):
        buy = fills[row["code"], "BUY", row["entry_date"]]
        sell = fills[row["code"], "SELL", row["exit_date"]]
        # 本次没有一笔入场对应多次卖出的情形。若出现，不能整笔重复归集买入费用。
        key = row["code"], row["entry_date"]
        if key in paired:
            raise ValueError("需要对分批平仓重新分摊费用。")
        paired.add(key)
        pnl = D(row["net_pnl"])
        if i < count:
            entries[buy["trigger"]] += 1
        fee = D(buy["fee"]) + D(sell["fee"])
        slip = ((D(buy["price"]) - D(buy["raw_open"])) * D(buy["quantity"])
                + (D(sell["raw_open"]) - D(sell["price"])) * D(sell["quantity"]))
        costs += fee
        slips += slip
        flipped += pnl <= 0 < pnl + fee + slip
        gains += max(pnl, 0)
        losses += max(-pnl, 0)
        exits["止损" if "止损" in sell["reason"] else "死叉"] += pnl
    wins = sum(D(r["net_pnl"]) > 0 for r in closes)
    negatives = sum(D(r["net_pnl"]) < 0 for r in closes)
    cutoff = (losses / negatives) / (gains / wins + losses / negatives)
    top = sum(D(r["net_pnl"]) for r in ordered[:count])
    rejects = Counter((r["name"], r["reject_code"]) for r in orders
                      if r["trigger"] == "extra" and r["status"] == "rejected")
    print(f"{year} 年 {wins}/{len(closes)} 笔盈利，按平均盈亏估算的平仓保本胜率 {cutoff:.2%}")
    print(f"金额前 {count} 笔中 {entries['golden']} 笔纯金叉，合计 {top}/{gains} = {top/gains:.2%}")
    print(f"退出净额 {dict(exits)}，纯突破拒单 {dict(rejects)}")
    print(f"平仓费用 {costs:.2f}，滑点 {slips:.2f}，两项加回后合计 {gains-losses+costs+slips:.2f}，"
          f"其中 {flipped} 笔从非正变为正。只分解已成交记录，不模拟无摩擦执行。")


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    signals, trades = read(root, "signals"), read(root, "closed_trades")
    for period in ("2025", "2026"):
        explain(period, [r for r in signals if r["year"] == period], [r for r in trades if r["year"] == period])
