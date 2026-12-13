"""#33 仅做登记的笛卡尔积诊断。每格都是独立的百万现金账户。"""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from itertools import product

from aquant._issue33.portfolio import run_portfolio
from aquant._issue33.strategy import ExitRules, build_panel
from aquant._issue33.study import ROOT, add_result, load_instruments
from aquant.strength_study import CASH, EXPORT, load_pool, rank_evidence


SIGNAL = "strong_reclaim"
BENCH = "ma_anchor_break"
AXES = ((3, 5, 7), (2, 3, 4), (2, 3, 4), (4, 5, 6))
DETAIL = tuple(k for k in EXPORT if k not in ("leaders", "ranks"))


@dataclass(frozen=True)
class Cell:
    top: int = 5
    days: int = 3
    loss: int = 3
    profit: int = 5

    def __post_init__(self):
        if any(v not in axis for v, axis in zip(vars(self).values(), AXES, strict=True)):
            raise ValueError("诊断参数超出预先公布的范围。")

    @property
    def label(self):
        return f"r{self.top}_d{self.days}_l{self.loss}_p{self.profit}"

    @property
    def adjacent(self):
        return int(sum(getattr(self, k) != v for k, v in vars(Cell()).items()) == 1)

    def fields(self):
        return dict(top=self.top, days_limit=self.days, loss_pct=self.loss, profit_pct=self.profit)


ORIGIN = Cell()
CELLS = tuple(Cell(*v) for v in product(*AXES))


def first_four(closed):
    if len(closed) < 4:
        raise ValueError("原点平仓数不足四笔。")
    ordered = sorted(closed, key=lambda r: (-r["net_pnl"], r["symbol"], r["entry_date"]))
    return {(r["entry_signal"], r["symbol"]) for r in ordered[:4]}


def prepare(year, db, fetch_missing=False):
    pool = load_instruments(year, db, fetch_missing)
    names = {r["code"]: r["name"] for r in load_pool(ROOT / "inputs", year) if r["status"] == "success"}
    panel, leaders = build_panel(pool, top=7)
    sizes = Counter(r["date"] for r in panel)
    leaders = [r for r in leaders if r["strategy"] == SIGNAL]
    ranks = [{k: r[k] for k in ("year", "date", "symbol", "score_reclaim", "amount_rank", "rank_reclaim")}
             for r in rank_evidence(year, panel)]
    reference = run_portfolio(pool, BENCH, CASH)
    for day in reference.daily:
        day["pool_size"] = sizes[day["date"]]
    checks = {k: [] for k in DETAIL}
    benchmark = add_result(checks, year, BENCH, reference, names)
    common = dict(ranks=ranks, leaders=[dict(year=year, name=names[r["symbol"]], **r) for r in leaders],
                  benchmark=checks["daily"])
    # 先从全池算完各交易日的榜单。只省掉全期没有任何可能订单的空账本。
    # 这些账本没有初始股数和现金，不可能产生持仓、股息或交易费用。
    usable = [r for r in leaders if r["qualified"]]
    active = {r["symbol"] for r in usable}
    small = {s: pool[s] for s in sorted(active)}
    data = (year, names, sizes, benchmark, small, usable)
    base = account(data, ORIGIN, full_pool=pool)
    if account(data, ORIGIN) != base:
        raise ValueError("省略全期无候选的空账本改变了原点，停止。")
    skip = first_four(base["closed"])
    stress = account(data, ORIGIN, blocked=skip)
    print(f"{year} 年已核对原点、空账本和屏蔽四笔情形，{len(active)} 只触发过前七形态。", flush=True)
    return data, common, base, stress


def account(data, cell, *, blocked=None, full_pool=None):
    year, names, sizes, benchmark, pool, usable = data
    allowed = [r for r in usable if r["pool_rank"] <= cell.top and
               (not blocked or (r["date"], r["symbol"]) not in blocked)]
    if full_pool is None:
        active = {r["symbol"] for r in allowed}
        full_pool = {s: pool[s] for s in sorted(active)}
    result = run_portfolio(full_pool, SIGNAL, CASH, 5, Decimal("0.20"), leaders=allowed, top=cell.top,
                           exits=ExitRules(cell.days, cell.loss, cell.profit))
    for row in result.daily:
        row["pool_size"] = sizes[row["date"]]
    tables = {k: [] for k in DETAIL}
    row = add_result(tables, year, SIGNAL, result, names, cell.days)
    label = "drop4" if blocked else cell.label
    for records in tables.values():
        for item in records:
            item["scenario"] = label
    tables["summary"][0].update(
        **cell.fields(), beats_return=int(row["end_equity"] > benchmark["end_equity"]),
        beats_win=int(min(row["closed"], benchmark["closed"]) > 0 and
                      row["wins"] * benchmark["closed"] > benchmark["wins"] * row["closed"]),
    )
    return tables


def _initialize(data):
    global _worker_data
    _worker_data = data


def _one_cell(cell):
    return account(_worker_data, cell)


def scenarios(prepared, workers):
    data, _, base, stress = prepared
    others = [c for c in CELLS if c != ORIGIN]
    yield base
    if workers == 1:
        for cell in others:
            yield account(data, cell)
    else:
        with ProcessPoolExecutor(workers, initializer=_initialize, initargs=(data,)) as executor:
            yield from executor.map(_one_cell, others)
    yield stress
