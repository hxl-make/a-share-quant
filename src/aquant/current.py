"""#45 当前研究配置。展示冻结规则，使用本地 #41 快照可单独回放 E。"""

import argparse
import csv
from pathlib import Path

from aquant.payoff import ENTRY, WEIGHTS
from aquant.rolling import CAPITAL, NAMES, rolling_portfolio
from aquant.rolling_inputs import panel, prepare
from aquant.years_data import ROOT, file_digest, verify_rules

CURRENT_STRATEGY = "c_weight"
BASELINE = "ma_cross"
COMPARISON = "ma_anchor_break"

# #37 的信号、退出和撮合文件继续使用原校验值。此处补齐连续组合、
# 年度样本、分配和价格对齐的实现。变更规则先开新 Issue，另计样本外。
FROZEN = {
    "years_data.py": "ada5fd330f7ed41bf9cd9bb64894a4b80d0969bde24e6d8fb700455aef11046d",
    "rolling_inputs.py": "f075ead32cb8718850ad7b10a8394269246d99fc1f55bbafafcf2ae53c50e1b2",
    "rolling.py": "e85949dd681375e1b53f10bc0c5b30b4bf1134e02760c82781c1c851dc987d72",
    "strength_study.py": "c7c9963b382d516ddc0469a0ffe4ef0306c618822e9b3d241304f267dbdf036c",
    "runner.py": "6ae2677245b362d594c7691cd906b575c508e539e21de07c5c9c1d2d025af651",
    "factors/adjust.py": "4ec9efaa5f098273e1f0c287e2928109d8582e625cec2c1f1dd5bacaf7c48d41",
}


def verify_current():
    verify_rules()
    for name, expected in FROZEN.items():
        if file_digest(Path(__file__).parent / name) != expected:
            raise ValueError(f"{name} 与 #45 定版不同，停止回放。")
    if (NAMES != (BASELINE, COMPARISON, CURRENT_STRATEGY)
            or ENTRY[CURRENT_STRATEGY] != "strong_reclaim"):
        raise ValueError("当前配置与 E 名次预算不一致。")


def check_history(daily):
    with (ROOT / "daily.csv").open(encoding="utf-8-sig", newline="") as f:
        expected = [(r["date"], r["equity"]) for r in csv.DictReader(f)
                    if r["strategy"] == CURRENT_STRATEGY]
    actual = [(str(r["date"]), str(r["equity"])) for r in daily]
    if len(expected) != 946 or actual != expected:
        raise ValueError("E 的日期或逐日权益与 #41 不一致。")
    return actual[-1][1]


def replay(data):
    """仅回放已观察的历史区间。传入 #41 行情目录，按原始全池名次执行。"""
    verify_current()
    spans, eligible, _, days = prepare(data)
    _, leaders = panel(spans, eligible, days)
    result = rolling_portfolio(spans, eligible, CURRENT_STRATEGY, leaders)
    return check_history(result.daily)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, metavar="DIR", help="传入 #41 本地快照目录，核对 E 的 946 日权益")
    args = parser.parse_args()
    if args.replay is not None:
        end = replay(args.replay)
        print(f"历史回放 2023-01-03 至 2026-11-30，946 日权益全部一致，{CAPITAL} 元 → {end} 元。")
    else:
        verify_current()
    weights = " / ".join(f"{x:.0%}" for x in WEIGHTS)
    print(f"当前研究配置 E 名次预算（{CURRENT_STRATEGY}），全池前五预算 {weights}。")
    print(f"基线 {BASELINE}，对照 {COMPARISON}。冻结校验通过，待 2027 年新数据验证。")


if __name__ == "__main__":
    main()
