"""用 Issue #11 的原始扫描记录补全 Issue #8 成功表，保留两套排名各自的含义。"""

import csv
from collections import Counter
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Any


# 成功表按代码排序并拼接“代码,分段\n”，与 tools/verify_issue8_scan.py 使用同一校验口径。
SUCCESS_SHA256 = "c570e0ce65a5aa2754d4be87c24b3afc14c81f3333f482e68535b46eccfbf77a"
# f7dd161 的 data/original_scan_2025_nonsuccess_649.csv。兼容 Git 在 Windows 上转换行尾。
NONSUCCESS_SHA256 = "57d22b6969a0af05d4af67b5868af95b3303cf99109643f15661db05052ad01c"
SCAN_FIELDS = ("code", "name", "pool_rank", "segment", "status", "reason_code", "reason_detail")


def merge_original_scan(path: str | Path, stocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只合并已核实的两份历史输入，不为未复跑的账户创建选股、交易或收益数据。"""
    source = Path(path).read_text(encoding="utf-8-sig")
    if sha256(source.encode()).hexdigest() != NONSUCCESS_SHA256:
        raise ValueError("649 条原始记录与 Issue #11 提供的文件不一致，请核对来源及完整错误信息。")
    rows = list(csv.DictReader(StringIO(source)))
    payload = "".join(f"{r['code']},{r['segment']}\n" for r in sorted(stocks, key=lambda r: r["code"]))
    if sha256(payload.encode()).hexdigest() != SUCCESS_SHA256:
        raise ValueError("2025 年复跑代码和分段与 Issue #8 的 351 只成功股不一致。")
    for stock in stocks:
        if stock["baseline_status"] != "success" or stock["lowvol_status"] != "success":
            raise ValueError(f"{stock['code']} 未成功复跑两套策略，不能纳入复现报告。")
        # 复跑序号源于净收益排序，无法据此还原成功股在原始千股池中的排名。
        rows.append({
            **stock, "pool_rank": None, "status": "success", "reason_code": "ok", "reason_detail": "",
            "rerun_rank": stock["pool_rank"], "rerun_reason_detail": stock["reason_detail"],
        })
    if (len({r["code"] for r in rows}) != 1000
            or Counter(r["status"] for r in rows) != {"success": 351, "skipped": 647, "failed": 2}
            or Counter(r["segment"] for r in rows) != {"hot": 100, "tech": 900}):
        raise ValueError("原始扫描的代码、状态或热门股与科技股分段计数不完整。")
    return sorted(rows, key=lambda r: r["code"])
