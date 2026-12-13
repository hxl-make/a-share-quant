"""#33 反攻领先的归因、事后删单压力和全部 81 格的敏感性诊断。默认只读本地数据。"""

import argparse
import csv
import hashlib
import io
import shutil
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from aquant._issue33.study import ROOT
from aquant.reclaim_chance import build_chance
from aquant.reclaim_context import CONTEXT_SHA, build_context
from aquant.reclaim_grid import CELLS, DETAIL, ORIGIN, prepare, scenarios
from aquant.strength_study import END, EXPORT, INPUT_SHA


# #31 提交 1063f08 中只取反攻领先、保留原列原序。UTF-8 无 BOM，LF。
PRIOR_SHA = {
    "summary": "0444d006ac852601bdc294a1e9b1847e75889c92ab9d1d3f9bbec43dd732eebf",
    "closed": "096181f70ff3e456c7045a342ba09bb12b5991fd6b245a793d227132aa558f10",
    "daily": "6a230989455f2e255358ec30176aba4eaa084629db6e1e841d9a519fdecec8d9",
    "dividends": "0f57ac6796eb10cf7481fc2d7afe932b4fb4f8d24cdabdf562cef1b4a5e394eb",
    "holdings": "bd5e28fcabc10e00b8ca09cf396824f37938878d440fe04fd2e6f3133d180f14",
    "monthly": "23089c7f41b00ff0a6f4afd0bdb4c4aa7c2600d79db885d92f8d852a49009474",
    "orders": "8869d6d8a5f432d216445f54e19564c6bbedd0e3f3816167566783e63ada0979",
    "squeezed": "9a021c8a1ac898df0a4278f8edd8bf1e41bd0d0fd9601e91a6204d7e976bfc2e",
    "trades": "381c3bad3f6818a63b968e1af8325cb294629c064e57f0e3fa0eb067c14df7db",
}
BENCH_SHA = "9d4651fabc2fa85bc00c31ad7e95828d2e4329a0ce603388ddf6da9b0f42385d"
INPUTS = {
    **{f"{y}.csv": digest for y, digest in INPUT_SHA.items()},
    "portfolio21.csv": "7932a2b1a2f3b995c90b98c562b060baa726963711999341564e75c687182b52",
    "strength31.csv": "db2cd424c322414aed82c1f1abe92a2aa4901f046477b742795ea560391753b4",
    **CONTEXT_SHA,
}


def validate_inputs():
    for name, expected in INPUTS.items():
        content = (ROOT / "inputs" / name).read_text(encoding="utf-8-sig")
        if hashlib.sha256(content.encode()).hexdigest() != expected:
            raise ValueError(f"冻结输入发生变化 {name}")


def original_rows(key, records, expected):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, ["year", "strategy", *EXPORT[key]], extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    if hashlib.sha256(stream.getvalue().encode()).hexdigest() != expected:
        raise ValueError(f"{key} 与历史账户逐项比对失败。")
    stream.seek(0)
    return list(csv.DictReader(stream))


def compare(rows):
    index = {(r["year"], r["scenario"]): r for r in rows}
    wanted = {(y, s) for y in END for s in ["drop4", *(cell.label for cell in CELLS)]}
    if set(index) != wanted or len(rows) != len(wanted):
        raise ValueError("存在缺失、重复或额外账户。")
    for cell in CELLS:
        hits = 0
        row = dict(scenario=cell.label, **cell.fields(), adjacent=cell.adjacent)
        for y in END:
            r = index[y, cell.label]
            if any(r[k] != v for k, v in cell.fields().items()):
                raise ValueError("网格编号与参数不一致。")
            row[f"net_{y}"], row[f"win_{y}"] = r["net_return"], r["win_rate"]
            hits += r["beats_return"] + r["beats_win"]
        yield dict(**row, hits=hits, passed=int(hits == 4))


def attribution(concentration):
    """分解每笔期望变化。对两种分解顺序取平均，交互项由两边均分。"""
    a, b = sorted(concentration, key=lambda r: r["year"])
    if a["flat"] or b["flat"]:
        raise ValueError("存在持平交易，须单列第三组。")

    def diff(key):
        return b[key] - a[key]

    def mid(key):
        return (b[key] + a[key]) / 2

    terms = {
        "win_rate": diff("win_rate") * (mid("avg_win") - mid("avg_loss")),
        "avg_win": mid("win_rate") * diff("avg_win"),
        "avg_loss": (1 - mid("win_rate")) * diff("avg_loss"),
    }
    if abs(sum(terms.values()) - diff("expect_pnl")) > Decimal("1e-18"):
        raise ValueError("平仓期望归因不平。")
    return [dict(component=k, value_2025=a[k], value_2026=b[k], contribution=v) for k, v in terms.items()]


def assemble(yearly):
    validate_inputs()
    tables = defaultdict(list)
    for year, common, results in yearly:
        for name, rows in common.items():
            tables[name].extend(rows)
        for i, ledger in enumerate(results, 1):
            for k in DETAIL:
                tables[k].extend(ledger[k])
            if i % 20 == 0 or i == len(CELLS) + 1:
                print(f"{year} 年已核算 {i}/{len(CELLS)+1} 个独立账户。", flush=True)

    original_rows("daily", tables["benchmark"], BENCH_SHA)
    prior = {key: original_rows(key, (r for r in tables[key] if r["scenario"] == ORIGIN.label), digest)
             for key, digest in PRIOR_SHA.items()}
    print("#21 每日账本及 #31 原点九张表逐字段一致。", flush=True)
    tables["grid"] = list(compare(tables["summary"]))
    tables.update(build_chance(prior["daily"], prior["monthly"], prior["closed"]))
    tables["attribution"] = attribution(tables["concentration"])
    tables.update(build_context(ROOT / "inputs", prior["closed"], prior["orders"]))
    print("四项均满足的诊断格数", sum(r["passed"] for r in tables["grid"]), "/", len(CELLS))
    return tables


def publish(output, tables, render=True):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as tmp:
        stage = Path(tmp)
        (stage / "inputs").mkdir()
        for name in INPUTS:
            shutil.copyfile(ROOT / "inputs" / name, stage / "inputs" / name)
        for name, rows in tables.items():
            if name in DETAIL:
                fields = ["year", "strategy", *EXPORT[name], "scenario"]
                if name == "summary":
                    fields.extend([*ORIGIN.fields(), "beats_return", "beats_win"])
            else:
                fields = list(rows[0])
            with (stage / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fields, lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
        if render:
            from aquant.report.reclaim_html import write_html

            write_html(stage)
        if output.resolve() != ROOT.resolve():
            (output / "inputs").mkdir(exist_ok=True)
            for path in (stage / "inputs").iterdir():
                path.replace(output / "inputs" / path.name)
        for path in stage.iterdir():
            if path.is_file():
                path.replace(output / path.name)


def simulate(args):
    for year in END:
        current = prepare(year, getattr(args, f"db_{year}"), args.fetch_missing)
        yield year, current[1], scenarios(current, args.workers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for year in END:
        parser.add_argument(f"--db-{year}", type=Path, default=Path(f"data/{year}.duckdb"))
    parser.add_argument("--output-dir", type=Path, default=Path("reports/issue33"))
    parser.add_argument("--workers", type=int, default=4, help="并行账户数，设为 1 可串行复算")
    parser.add_argument("--fetch-missing", action="store_true", help="允许补取缺失的免费日线，仍须与冻结数据一致")
    args = parser.parse_args()
    if not 1 <= args.workers <= 16:
        parser.error("并行账户数须在 1 至 16 之间。")
    publish(args.output_dir, assemble(simulate(args)))


if __name__ == "__main__":
    main()
