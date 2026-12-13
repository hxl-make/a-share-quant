"""用标准库核对 17 个 PR 的原始研究材料，包括输入、表格、截图及说明。"""

import csv
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRS = {12, 14, 16, 18, 20, 22, 24, 27, 28, 30, 32, 34, 36, 38, 40, 42, 44}


def verify(root=ROOT):
    paths, sources, errors = set(), set(), []
    with (root / "docs/issue45_manifest.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            name = row["path"]
            path = (root / name).resolve()
            if name in paths or not path.is_relative_to((root / "docs").resolve()):
                raise ValueError(f"重复或无效的文件名 {name}")
            paths.add(name)
            sources.update(map(int, row["source_pr"].split()))
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                errors.append(name)
    if errors:
        raise ValueError("以下原始文件缺失或字节不同，请核对换行和来源。\n" + "\n".join(errors))
    if len(paths) != 366 or sources != PRS:
        raise ValueError("原始文件数量或合并请求清单不完整。")
    print(f"已核对 {len(sources)} 个 PR 的 {len(paths)} 份原始文件。")


if __name__ == "__main__":
    verify()
