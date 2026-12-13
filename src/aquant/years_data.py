"""#41 时点样本。只检查日历、行情、公司行为与范围，不以交易结果筛样本。"""

import csv
import hashlib
import io
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from aquant.config import DataIntegrityError, UnsupportedScopeError, classify_symbol_prefix
from aquant.data.baostock_src import _map_security_type
from aquant.engine.ledger import DailyLedgerEngine
from aquant.engine.portfolio import Instrument
from aquant.models import BacktestConfig, CorporateAction, DailyBar, SecurityInfo
from aquant.runner import classify_lifecycle_skip
from aquant.strategies import Strategy
from aquant.strength_study import CASH

ROOT = Path("docs/reports/issue41_years")
DATA = Path("data/issue41")
# 依次为成分的时点、20 日预热首日、首个交易日、最后一个交易日、计入统计的天数。
PERIODS = {
    2023: ("2022-12-12", "2022-12-05", "2023-01-03", "2023-12-29", 242),
    2024: ("2023-12-25", "2023-12-04", "2024-01-02", "2024-12-31", 242),
    2025: ("2024-12-30", "2024-12-04", "2025-01-02", "2025-12-31", 243),
    2026: ("2025-12-29", "2025-12-04", "2026-01-05", "2026-11-30", 219),
}
HS300_SHA = {
    2023: "256a396f58c6c7d640bcd767fb07fbe4dd25d253073da24b026c003611758834",
    2024: "0b2dc589af87f1e88039f5579fd9b0fbd6512f2900aa310581cedd3b2b7e01cc",
    2025: "6125a8b03add290d3aa07895443769f1bc16d29921b83f4e94dd7a5f58ebd718",
    2026: "916011c3c9eb47327b4bb407cdfc3aa1971ae019f3f909dce318bea1c3572b0d",
}
# 从 #37 b1584bb4f1b30fbb5b1917a432522c46b923a4cc 的对应文件计算，统一 LF。
RULE_SHA = {
    "config.py": "3680680bd1fb02ed170585f649e48b59432415c03bbec02dcc9e11ef7748a2d3",
    "models.py": "7493146b6e797f4803d12782823b4a406bf5f4a878cdafa918fcc7dee718c271",
    "engine/ledger.py": "f282cb94c6bf9fc7c5350a7cd39bf7eeb5053243307f6ac0009ad9fb691cf258",
    "engine/portfolio.py": "08eb3884b18360d88d1ef1b6f3b9096bd328a0a648fb090bd362d117c7bda872",
    "engine/rules.py": "a88e754400a207120ebcb137696448ab1bee5970e3dd1fa5fe1d1defd733f60c",
    "strategies/behavior.py": "6c0d1c540bce0a6dbe53d429ce894d46d20caeea4c8bf07148169545588bdc8c",
    "strategies/ma_cross.py": "b79000ad0f14d50595c43b658fbe0ec39f7025acdd6becd113d04958b381f474",
    "strategies/rotation.py": "5056e8d803fb50559aef2ea7719afe477c443e9340f5b79ea92ae7d1d4c5184f",
    "strength.py": "d947a7eb8b8bd65c9a410270b4127aee7745b5940346379cd36604775801508a",
    "payoff.py": "5ec078b99130e3baed20de4adc78c6f86d807a6bd84d7df0e8cc2f8720294d1f",
    "data/baostock_src.py": "96b3410f4cd7be1bc0f06395db20ece7932886273f101768338fa33e5d266420",
}
FIELDS = "code name board status reason bars actions suspended st_days market_sha256".split()
DECIMALS = set(("open high low close preclose amount cash_div_per_share bonus_ratio transfer_ratio "
                "allotment_ratio allotment_price ex_ref_price price_factor").split())


def file_digest(path):
    return hashlib.sha256(path.read_text(encoding="utf-8-sig").encode()).hexdigest()


def verify_rules():
    for name, expected in RULE_SHA.items():
        if file_digest(Path(__file__).parent / name) != expected:
            raise ValueError(f"{name} 与 #37 冻结版本不符，停止样本外验证。")


def constituents(year, path=None):
    path = path or ROOT / "inputs" / f"hs300_{year}.csv"
    if file_digest(path) != HS300_SHA[year]:
        raise ValueError("沪深 300 时点成分清单已变化。")
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if (len(rows) != 300 or len({r["code"] for r in rows}) != 300
            or {r["updateDate"] for r in rows} != {PERIODS[year][0]}):
        raise ValueError("年末成分日期或数量有误。")
    return rows


def decode(row):
    for k, v in row.items():
        if v is None:
            continue
        if k.endswith("_date"):
            row[k] = date.fromisoformat(v)
        if k in DECIMALS:
            row[k] = Decimal(v)
    return row


def calendar(root, year):
    _, start, first, end, count = PERIODS[year]
    raw = json.loads((root / "calendar.json").read_text())
    days = tuple(date.fromisoformat(x) for x in raw if start <= x <= end)
    if (len(days) != 20 + count or tuple(sorted(set(days))) != days
            or str(days[0]) != start or days[19].year != year - 1 or str(days[20]) != first
            or str(days[-1]) != end):
        raise ValueError(f"{year} 需要 20 天预热和 {count} 个有效统计日。")
    return days


class _Validate(Strategy):
    name = "check_input"

    def on_close(self, view, portfolio):
        return []


def inventory(root, year):
    """返回完整 300 行输入表和合格证券。缺本地文件直接停，禁止另选证券补足。"""
    verify_rules()
    days = calendar(root, year)
    start, end = days[0], days[-1]
    basics = json.loads((root / "basic.json").read_text(encoding="utf-8"))
    rows, pool = [], {}
    for item in constituents(year):
        code = item["code"]
        symbol = code[3:] + "." + code[:2].upper()
        ex, board = classify_symbol_prefix(symbol)
        row = dict(code=symbol, name=item["code_name"], board=board, status="skipped", reason="",
                   bars=0, actions=0, suspended=0, st_days=0, market_sha256="")
        rows.append(row)
        if board != "MAINBOARD":
            row["reason"] = {"STAR": "科创板", "CHINEXT": "创业板"}.get(board, "非支持前缀") + "，超出原账本主板范围"
            continue
        raw = json.loads((root / "raw" / f"{year}-{symbol}.json").read_text(encoding="utf-8"), object_hook=decode)
        basic = basics[code]
        if raw["symbol"] != symbol or basic["code"] != code:
            raise ValueError(f"{symbol} 证券、行情、成分代码不一致。")
        ipo = date.fromisoformat(basic["ipoDate"])
        out = date.fromisoformat(basic["outDate"]) if basic["outDate"] else None
        # 时点名称只作展示，样本期之后的退市日期与现时交易状态不参与计算。
        security = SecurityInfo(symbol, row["name"], ex, _map_security_type(basic["type"]), board,
                                ipo, out if out and out <= end else None)
        bars = tuple(DailyBar(**b) for b in raw["bars"])
        actions = tuple(CorporateAction(**a) for a in raw["actions"])
        if (any(b.symbol != symbol or not start <= b.trade_date <= end for b in bars)
                or any(a.symbol != symbol or not start <= a.ex_date <= end for a in actions)):
            raise ValueError(f"{symbol} 的日线或公司行为混入其他证券或区间。")
        data = json.dumps([vars(security), days, raw], sort_keys=True, ensure_ascii=False,
                          default=str, separators=(",", ":"))
        row.update(bars=len(bars), actions=len(actions), suspended=sum(b.is_suspended for b in bars),
                   st_days=sum(b.is_st for b in bars), market_sha256=hashlib.sha256(data.encode()).hexdigest())
        skip = classify_lifecycle_skip(symbol, start, end, security, bars, days)
        if skip:
            row.update(status="skipped", reason=skip[1])
            continue
        if raw["warnings"]:
            row.update(status="failed", reason=" ".join(raw["warnings"]))
            continue
        config = BacktestConfig(symbol, start, end, CASH)
        try:
            DailyLedgerEngine().run(config, _Validate(), bars, actions, security, days)
        except UnsupportedScopeError as e:
            row.update(status="skipped", reason=str(e))
        except DataIntegrityError as e:
            row.update(status="failed", reason=str(e))
        else:
            row["status"] = "success"
            pool[symbol] = Instrument(config, bars, actions, security, days)
    if not pool:
        raise ValueError("无合格证券。")
    return rows, pool


def as_csv(rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()
