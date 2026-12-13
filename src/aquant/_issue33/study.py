"""#33 以持仓上限判定是否逾期。第六个参数是天数，不参与本金计算。"""

from pathlib import Path

from aquant.strength import STRONG
from aquant.strength_study import (
    exposure, load_instruments as load_snapshot_pool, match_positions, metrics, monthly_rows, summarize,
)


ROOT = Path("docs/reports/issue33_reclaim")


def load_instruments(year, db, fetch_missing=False):
    return load_snapshot_pool(year, db, fetch_missing, root=ROOT)


def add_result(tables, year, strategy, result, names, days_limit=3):
    orders = result.orders
    for order in orders:
        order["name"] = names[order["symbol"]]
    trades = [o for o in orders if o["status"] == "filled"]
    squeezed = [o for o in orders if o["status"] == "squeezed"]
    closed = match_positions(result.daily, result.holdings, trades, names)
    # #33 没有追加仓位，保留注册时的平仓表结构。
    for row in closed:
        for field in ("add_date", "add_price", "add_quantity"):
            if row.pop(field, None) is not None:
                raise ValueError("#33 不允许加仓。")
    if strategy in (*STRONG, 'rot_reclaim') and any(r["hold_days"] - r["delay_days"] > days_limit for r in closed):
        raise ValueError("发现未按期发出退出意图的交易。")
    summary = summarize(result, len(names), trades, squeezed)
    summary.update(metrics(summary, result.daily, trades, closed))
    summary["overdue"] = sum(r["hold_days"] > days_limit for r in closed)
    summary.update(exposure(strategy, result.daily, closed))
    month = list(monthly_rows(result.daily, trades))
    rows = dict(vars(result), trades=trades, squeezed=squeezed, closed=closed, monthly=month, summary=[summary])
    for key, group in rows.items():
        tables[key].extend(dict(year=year, strategy=strategy, **r) for r in group)
    return summary
