"""#25 按预登记从两个公告源冻结输入。只需 Python 标准库，不读取行情或收益。"""

import argparse
import csv
import hashlib
import html
import io
import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "docs/reports/issue25_announcements/inputs"
END = {"2025": "2025-12-31", "2026": "2026-11-30"}
RULES = {
    "业绩明示向好": ("category_yjygjxz_szsh", "012111", {"001002004001"}),
    "减持计划": ("减持", "011501", {"001002007004003"}),
    "首次回购": ("回购", "011513", {"001002007003009004", "001002007003009005"}),
}
QUERIES = {x[0] for x in RULES.values()}
EXCLUDE = re.compile(
    "修正|更正|补充|修订|变更|取消|调整|撤销|延[期长]|进展情况说明|风险提示|法律意见|核查意见|澄清|致歉|勘误"
)
COLUMNS = "year code notice_date category title em_id cn_id".split()


def normalize(text):
    clean = html.unescape(re.sub("<[^>]*>", "", text))
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", clean)).split(":", 1)[-1].lower()


def classify(title):
    if EXCLUDE.search(title):
        return None
    if ("业绩" in title and re.search("预增|扭亏|预盈", title)
            and not re.search("预减|预亏|下修", title)):
        return "业绩明示向好"
    if ("减持" in title and re.search("预披露|计划", title)
            and not re.search("被动|司法|强制|质押|终止|结束|完成|结果|进展|届满|到期|期满|完毕|过半|"
                              "实施|提前|未减持|不减持|违规|增持|超期|减持后", title)):
        return "减持计划"
    if (re.search("首次.{0,15}回购", title)
            and not re.search("注销|激励|限制性|授予|员工持股|首次公开|前十|预案|方案|提议|"
                              "拟回购|提示性|未实施|尚未", title)):
        return "首次回购"
    return None


def check(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def serialize(rows, fields=None):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields or list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def key(row):
    return row["year"], row["code"], row["date"], normalize(row["title"])


def index(rows):
    result = defaultdict(list)
    for row in rows:
        k = key(row)
        if classify(k[-1]):
            result[k].append(row)
    return result


def status(row):
    title = normalize(row["title"])
    category = classify(title)
    check(category == row["category"] and title == normalize(row["cn_title"]), "公告类型或标题不一致")
    day = row["notice_date"]
    check(day == row["cn_time"][:10] and row["cn_time"].endswith("+08:00"), "两源日期不一致")
    check(row["cn_path"].startswith("finalpage/" + day + "/" + row["cn_id"] + "."), "巨潮 PDF 目录不一致")
    query, cn_code, em_codes = RULES[category]
    reasons = []
    if not em_codes.intersection(row["em_codes"].split("|")):
        reasons.append("东财分类不符")
    if cn_code not in row["cn_types"].split("|"):
        reasons.append("巨潮分类不符")
    if row["cn_query"] != query:
        reasons.append("巨潮查询范围不符")
    if not row["eiTime"]:
        reasons.append("东财 eiTime 缺失")
    for field in ("eiTime", "display_time"):
        if row[field] and date.fromisoformat(row[field][:10]) > date.fromisoformat(day):
            reasons.append("东财 " + field + " 日期晚于公告日")
    return "、".join(reasons)


def match(em, cn, universe):
    cn_by_id = {}
    for r in cn:
        if r["category"] in QUERIES:
            cn_by_id.setdefault((r["code"], r["id"]), r)
    left, right = index(em), index(cn_by_id.values())
    check(left.keys() == right.keys(), f"标题初筛存在单源记录 {sorted(left.keys() ^ right.keys())[:3]}")
    audit = []
    for k in sorted(left):
        check(len(left[k]) == len(right[k]) == 1, f"公告匹配存在歧义 {k}")
        e, c = left[k][0], right[k][0]
        year, symbol, day, title = k
        row = dict(
            year=year, code=universe[year][symbol], notice_date=day, category=classify(title),
            title=e["title"], em_id=e["id"], cn_id=c["id"], em_categories=e["category"],
            em_codes=e["category_code"], display_time=e["display_time"], eiTime=e["eiTime"],
            cn_title=c["title"], cn_types=c["ann_type"], cn_query=c["category"],
            cn_time=c["time"], cn_path=c["path"], em_page=e["page_id"], cn_page=c["page_id"],
        )
        row["excluded_reason"] = status(row)
        audit.append(row)
    return sorted(audit, key=lambda r: (r["year"], r["code"], r["notice_date"], r["em_id"]))


def load_pool(inputs):
    return {y: {r["code"][:6]: r["code"] for r in read(inputs / f"{y}.csv")
                if r["status"] == "success"} for y in END}


def approved(audit):
    return [{k: row[k] for k in COLUMNS} for row in audit if not row["excluded_reason"]]


def pages_from(source):
    # 东财 GET /api/security/ann，ann_type=A、sr=-1。巨潮 POST /new/hisAnnouncement/query。
    # 每 API 独立分组。前者每页 100，后者 30。巨潮空组也请求第 1 页。
    for row in read(source / "east/pages.csv"):
        check(int(row["http"]) == 200 and row["size"] == "100", "东财请求异常")
        year = row["year"]
        check(row["begin"] == year + "-01-01" and row["end"] == END[year], "东财时期异常")
        yield dict(page_id="em/" + row["key"], query="eastmoney", year=year, group=row["key"][5:8],
                   page=row["page"], rows=row["rows"], total=row["total"], codes=row["stocks"].replace(",", " "),
                   observed_utc=row["observed_utc"], sha256=row["sha256"])
    for row in read(source / "cn/pages.csv"):
        q = row["keyword"]
        if q not in QUERIES:
            continue
        group = row["group"].zfill(2)
        tag = f"cn/{q}/{row['year']}-{group}-{row['page'].zfill(3)}"
        yield dict(page_id=tag, query=q, year=row["year"], group=group, page=row["page"], rows=row["count"],
                   total=row["total"], codes=row["codes"], observed_utc=row["utc"], sha256=row["sha256"])


def verify_pages(pages, universe):
    batches, coverage = defaultdict(list), defaultdict(list)
    lengths, records = Counter(), Counter()
    for p in pages:
        q, y = p["query"], p["year"]
        lengths[q] += 1
        records[q] += int(p["rows"])
        batches[q, y, p["group"]].append(p)
        check(re.fullmatch("[0-9a-f]{64}", p["sha256"]), "响应摘要格式错误")
        check(datetime.fromisoformat(p["observed_utc"]).utcoffset() == timedelta(), "缺少 UTC 采集时间")
    for (q, y, g), segment in batches.items():
        initial = segment[0]
        total = int(initial["total"])
        size = 100 if q == "eastmoney" else 30
        expected = max(1, (total + size - 1) // size)
        check(expected == len(segment), f"{q} {y} 第 {g} 组页数异常")
        coverage[q, y].extend(initial["codes"].split())
        for i, row in enumerate(segment):
            check(int(row["page"]) == i + 1 and int(row["total"]) == total and row["codes"] == initial["codes"]
                  and int(row["rows"]) == min(size, total - i * size), f"分页不连续 {row['page_id']}")
    for q, n, total in (("eastmoney", 791, 75511), ("category_yjygjxz_szsh", 34, 675),
                        ("减持", 38, 702), ("回购", 96, 2531)):
        check((lengths[q], records[q]) == (n, total), f"{q} 披露总数有误")
        for y in END:
            check(sorted(coverage[q, y]) == sorted(universe[y]), f"{q} {y} 请求代码缺失或重复")


def attach_pages(source, pages, em, cn):
    # 仅原始快照模式需要响应文件。核对每页哈希、记录数和进入筛选的原始字段。
    east = {r["id"]: r for r in em}
    china = {(r["category"], r["id"]): r for r in cn}
    check(len(east) == len(em) == 75511 and len(china) == len(cn) == 3908, "源记录缺失或重复")
    by_year = defaultdict(set)
    cst = timezone(timedelta(hours=8))
    for p in pages:
        q, y = p["query"], p["year"]
        tag = p["page_id"]
        path = ("east/raw/" if q == "eastmoney" else "cn/archive/") + tag.split("/", 1)[1] + ".json"
        check(re.fullmatch(r"(em/\d{4}-\d{3}-p\d{3}|cn/[^/]+/\d{4}-\d{2}-\d{3})", tag),
              f"来源页标识格式不符 {tag}")
        raw = (source / path).read_bytes()
        check(hashlib.sha256(raw).hexdigest() == p["sha256"], f"原始响应摘要不匹配 {tag}")
        payload = json.loads(raw)
        codes = p["codes"].split()
        if q == "eastmoney":
            cells = payload["data"]["list"]
            total = payload["data"]["total_hits"]
        else:
            cells = payload["announcements"] or []
            total = payload["totalAnnouncement"]
        check(len(cells) == int(p["rows"]) and int(total) == int(p["total"]), f"原始页数量不符 {tag}")
        for item in cells:
            if q == "eastmoney":
                row = east.pop(item["art_code"])
                actual = dict(code=item["codes"][0]["stock_code"], title=item["title"],
                              date=item["notice_date"][:10], display_time=item.get("display_time") or "",
                              eiTime=item.get("eiTime") or "",
                              category="|".join(x["column_name"] for x in item["columns"]),
                              category_code="|".join(x["column_code"] for x in item["columns"]))
                check(len(item["codes"]) == 1 and actual["category_code"] and actual["title"], f"东财字段异常 {tag}")
                by_year[y].add(actual["code"])
            else:
                row = china.pop((q, str(item["announcementId"])))
                stamp = datetime.fromtimestamp(item["announcementTime"] / 1000, cst)
                actual = dict(code=item["secCode"], title=item["announcementTitle"],
                              date=stamp.date().isoformat(), time=stamp.isoformat(),
                              ann_type=item.get("announcementType") or "", path=item["adjunctUrl"])
            check(row["year"] == y and row["code"] in codes and y + "-01-01" <= row["date"] <= END[y]
                  and all(row[k] == v for k, v in actual.items()), f"源字段不符 {tag} {row['id']}")
            row["page_id"] = tag
    check(not east and not china and [len(by_year[y]) for y in END] == [351, 242], "来源覆盖不足")


def verify(audit, pages, notices, universe):
    verify_pages(pages, universe)
    refs = {r["page_id"]: r for r in pages}
    check(len(refs) == len(pages) == 959, "页标识重复")
    check(len({r["em_id"] for r in audit}) == len({r["cn_id"] for r in audit}) == len(audit) == 542,
          "公告编号重复或缺失")
    observed = set()
    for row in audit:
        y, symbol, day = row["year"], row["code"], row["notice_date"]
        check(symbol == universe[y][symbol[:6]] and y + "-01-01" <= day <= END[y], "公告股票或日期错误")
        unique = (symbol, day, normalize(row["title"]))
        check(unique not in observed, f"同股同日同题重复 {unique}")
        observed.add(unique)
        for name, q in (("em_page", "eastmoney"), ("cn_page", row["cn_query"])):
            page = refs[row[name]]
            check(page["query"] == q and page["year"] == y and symbol[:6] in page["codes"].split()
                  and int(page["rows"]) > 0, f"公告未关联有效页 {row[name]}")
        check(row["excluded_reason"] == status(row), f"分类或剔除判定漂移 {row['em_id']}")
    check(approved(audit) == notices and len(notices) == 539, "入选公告和审核记录不一致")
    for y, expected in (("2025", [42, 278, 52]), ("2026", [67, 32, 68])):
        counts = Counter(r["category"] for r in notices if r["year"] == y)
        check([counts[k] for k in RULES] == expected, f"公告分类计数异常 {y}")
    return {"notices.csv": serialize(notices), "audit.csv": serialize(audit), "pages.csv": serialize(pages)}


def prepare(inputs, source):
    universe = load_pool(inputs)
    if source:
        em = read(source / "east/rows.csv")
        cn = [row for row in read(source / "cn/rows.csv") if row["category"] in QUERIES]
        pages = list(pages_from(source))
        attach_pages(source, pages, em, cn)
        audit = match(em, cn, universe)
        notices = approved(audit)
    else:
        audit, pages, notices = [read(inputs / f"{name}.csv") for name in ("audit", "pages", "notices")]
    output = verify(audit, pages, notices, universe)
    return output


# 摘要按无 BOM、LF 行尾的 UTF-8 文本计算，兼容不同平台的 Git 检出。
EXPECTED = {
    "notices.csv": "f017de2149db8137cff6da639ac8b4ba992b6ef5af54a3fceabb95de2ca72624",
    "audit.csv": "b8b6dad49128da03e378bd9238b8410b712475bd1043817f9c58099d64e63c9e",
    "pages.csv": "c67aab0e6175f3c221de7bf7ba2dc718a93d765a3cd09e12a04bf26568e7778c",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=ROOT, help="含 2025.csv、2026.csv 的冻结输入目录")
    parser.add_argument("--source", type=Path, help="用本地快照重建。须有 east 和 cn 两目录，含 rows.csv、"
                        "pages.csv 及原始响应 east/raw、cn/archive。缺省只校验仓库中冻结的审计与输入表。")
    args = parser.parse_args()
    if not args.source:
        for name, digest in EXPECTED.items():
            check(sha((args.inputs / name).read_text(encoding="utf-8-sig")) == digest, f"文件摘要不符 {name}")
    output = prepare(args.inputs, args.source)
    for name, text in output.items():
        check(sha(text) == EXPECTED[name], f"重建摘要不符 {name}")
    if args.source:
        for name, text in output.items():
            (args.inputs / name).write_text(text, encoding="utf-8-sig", newline="\n")
        print("原始响应和来源列表逐条核对通过，已重建公告输入。")
    else:
        print("离线核对冻结摘录及分页清单，不验证未附原始响应或首发版本。")
    print("东财 791 页、巨潮 168 页。初筛 542，排除 3，采用 539 条（2025 年 372、2026 年 167）。")


if __name__ == "__main__":
    main()
