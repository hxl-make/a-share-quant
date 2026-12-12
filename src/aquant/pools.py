"""股票池拉取、完整性校验与冻结 JSON 持久化（支持同花顺 Top100、东财人气 Top100 与 热股100+随机科技股900 组合池）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import re
import shutil
import socket
import tempfile
import time
from typing import Any, Callable, Optional, Sequence
import uuid
from zoneinfo import ZoneInfo

import baostock as bs
import requests

from aquant.config import AquantError, classify_symbol_prefix, normalize_symbol
from aquant.data.baostock_src import _consume_result_rows, _raise_if_result_error

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

THS_HOT_URL = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock"
EM_HOT_URL = "https://emappdata.eastmoney.com/stockrank/getAllCurrentList"
EM_ULIST_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
SINA_NODE_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
)
SINA_COUNT_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeStockCount"
)

TECH_DEFINITION_VERSION = "sina-sw-hardtech-v1"
SAMPLING_ALGORITHM_VERSION = "py-random-sample-v1"

# 申万硬科技代理口径（全市场真实科技股，非官方认证）：电子、计算机、通信（申万一级）+ 军工电子Ⅱ、自动化设备（申万二级）
TECH_SINA_NODES: tuple[tuple[str, str], ...] = (
    ("sw_dz", "申万一级-电子"),
    ("sw_jsj", "申万一级-计算机"),
    ("sw_tx", "申万一级-通信"),
    ("sw2_650500", "申万二级-军工电子Ⅱ"),
    ("sw2_640700", "申万二级-自动化设备"),
)

DEFAULT_POOL_SEED = 20261211


class PoolFetchError(AquantError):
    """股票池拉取或完整性校验失败。"""


class PoolRateLimitError(PoolFetchError):
    """上游返回 HTTP 403/429 时立即停止并触发暂停。"""


@dataclass(frozen=True)
class PoolItem:
    code: str
    raw_code: str
    name: str
    rank: int
    source: str
    fetched_at: str
    segment: str = "single"
    industry_tag: str = ""
    board_prefix: str = ""
    source_rank: Optional[int] = None
    sample_order: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "raw_code": self.raw_code,
            "name": self.name,
            "rank": self.rank,
            "source": self.source,
            "fetched_at": self.fetched_at,
            "segment": self.segment,
            "industry_tag": self.industry_tag,
            "board_prefix": self.board_prefix,
            "source_rank": self.source_rank,
            "sample_order": self.sample_order,
        }


@dataclass(frozen=True)
class FrozenPool:
    schema_version: int
    pool_id: str
    source: str
    rank_type: str
    request_params: dict[str, Any]
    requested_limit: int
    actual_count: int
    fetched_started_at: str
    fetched_finished_at: str
    fetched_date_shanghai: str
    source_asof: Optional[str]
    raw_response_files: tuple[str, ...]
    items: tuple[PoolItem, ...]
    raw_response_hashes: dict[str, str] = field(default_factory=dict)

    def to_dict(self, include_pool_id: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "source": self.source,
            "rank_type": self.rank_type,
            "request_params": self.request_params,
            "requested_limit": self.requested_limit,
            "actual_count": self.actual_count,
            "fetched_started_at": self.fetched_started_at,
            "fetched_finished_at": self.fetched_finished_at,
            "fetched_date_shanghai": self.fetched_date_shanghai,
            "source_asof": self.source_asof,
            "raw_response_files": list(self.raw_response_files),
            "raw_response_hashes": dict(self.raw_response_hashes),
            "items": [item.to_dict() for item in self.items],
        }
        if include_pool_id:
            data["pool_id"] = self.pool_id
        return data


def _now_iso_shanghai() -> str:
    return datetime.now(SHANGHAI_TZ).isoformat(timespec="seconds")


def compute_pool_id(payload_without_id: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload_without_id,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _new_session() -> requests.Session:
    session = requests.Session()
    # 绕过系统失效代理变量，避免直连请求被本地死代理拦截
    session.trust_env = False
    return session


def _request_json(
    session: requests.Session,
    method: str,
    url: str,
    *,
    params: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: float = 15.0,
    max_retries: int = 2,
) -> Any:
    last_err: Optional[Exception] = None
    req_headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) aquant/0.2"}
    if headers:
        req_headers.update(headers)

    for attempt in range(max_retries + 1):
        try:
            resp = session.request(
                method=method,
                url=url,
                params=params,
                json=json_body,
                headers=req_headers,
                timeout=timeout,
            )
            if resp.status_code in (403, 429):
                raise PoolRateLimitError(
                    f"股票池接口返回 HTTP {resp.status_code}，已按限流规则立即停止: {url}"
                )
            resp.raise_for_status()
            return resp.json()
        except PoolRateLimitError:
            raise
        except Exception as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(1.0 * (2**attempt))

    raise PoolFetchError(f"请求股票池接口失败 ({url}): {last_err}") from last_err


def _normalize_pool_code(raw_code: str, market_hint: Optional[Any] = None) -> str:
    s = str(raw_code).strip().upper()
    if re.fullmatch(r"(SH|SZ|BJ)\.?(\d{6})", s) or re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", s):
        return normalize_symbol(s)
    if re.fullmatch(r"\d{6}", s):
        # 结合市场代码或沪深北编码前缀规范化，支持 300/688/920 等非主板代码入池后统一判定跳过
        if market_hint is not None:
            mh = str(market_hint).strip()
            if mh in ("17", "1", "SH"):
                return f"{s}.SH"
            if mh in ("33", "0", "SZ"):
                return f"{s}.SZ"
            if mh in ("151", "BJ"):
                return f"{s}.BJ"
        if s.startswith(("600", "601", "603", "605", "688", "689")):
            return f"{s}.SH"
        if s.startswith(("000", "001", "002", "003", "300", "301")):
            return f"{s}.SZ"
        if s.startswith(("4", "8", "92")):
            return f"{s}.BJ"
    return normalize_symbol(s)


def _save_raw_response(
    raw_dir: Optional[Path],
    filename: str,
    payload: Any,
    raw_hashes: Optional[dict[str, str]] = None,
) -> Optional[str]:
    if raw_dir is None:
        return None
    raw_dir.mkdir(parents=True, exist_ok=True)
    target = raw_dir / filename
    raw_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    target.write_bytes(raw_bytes)
    if raw_hashes is not None:
        raw_hashes[filename] = hashlib.sha256(raw_bytes).hexdigest()
    return str(target.name)


def _parse_strict_rank(raw_val: Any, *, source_name: str, row_idx: int) -> int:
    """严格校验热榜源自带排名：禁止缺字段或用数组位置伪造排名。"""
    if raw_val is None or isinstance(raw_val, bool):
        raise PoolFetchError(f"{source_name}第 {row_idx} 条缺少有效源排名（{raw_val!r}），拒绝生成冻结池。")
    if isinstance(raw_val, int):
        rank = raw_val
    elif isinstance(raw_val, str):
        s = raw_val.strip()
        if not s or not s.isdigit():
            raise PoolFetchError(f"{source_name}第 {row_idx} 条源排名格式非法（{raw_val!r}），拒绝生成冻结池。")
        rank = int(s)
    else:
        raise PoolFetchError(f"{source_name}第 {row_idx} 条源排名类型非法（{raw_val!r}），拒绝生成冻结池。")
    if rank <= 0:
        raise PoolFetchError(f"{source_name}第 {row_idx} 条源排名必须为正整数（当前 {rank}），拒绝生成冻结池。")
    return rank


def _fetch_ths_hot(
    session: requests.Session,
    limit: int,
    raw_dir: Optional[Path] = None,
    raw_hashes: Optional[dict[str, str]] = None,
) -> tuple[list[PoolItem], dict[str, Any], list[str]]:
    if limit <= 0 or limit > 100:
        raise PoolFetchError(
            f"同花顺日榜公开接口上限为 100 只，无法满足 requested_limit={limit}。"
            "（严禁重复或合成补数；若需 1000 只池请使用 --source hot100_tech900）。"
        )

    params = {"stock_type": "a", "type": "day", "list_type": "normal"}
    fetched_at = _now_iso_shanghai()
    payload = _request_json(session, "GET", THS_HOT_URL, params=params)
    raw_files: list[str] = []
    rf = _save_raw_response(raw_dir, "ths_hot_day.json", payload, raw_hashes=raw_hashes)
    if rf:
        raw_files.append(rf)

    status_code = payload.get("status_code")
    if status_code not in (0, "0", None):
        raise PoolFetchError(f"同花顺日榜业务错误: status_code={status_code}, msg={payload.get('status_msg')}")

    stock_list = ((payload.get("data") or {}).get("stock_list")) or []
    if not isinstance(stock_list, list) or len(stock_list) < limit:
        raise PoolFetchError(
            f"同花顺日榜返回条数不足：请求 {limit} 只，实际返回 {len(stock_list) if isinstance(stock_list, list) else 0} 只。"
        )

    items: list[PoolItem] = []
    seen_codes: set[str] = set()
    seen_ranks: set[int] = set()
    for idx, row in enumerate(stock_list[:limit], start=1):
        if not isinstance(row, dict):
            raise PoolFetchError(f"同花顺日榜第 {idx} 条数据格式非法。")
        raw_code = str(row.get("code", "")).strip()
        if not raw_code:
            raise PoolFetchError(f"同花顺日榜第 {idx} 条缺少证券代码。")
        code = _normalize_pool_code(raw_code, market_hint=row.get("market"))
        if code in seen_codes:
            raise PoolFetchError(f"同花顺日榜存在重复代码 {code}，拒绝生成冻结池。")
        seen_codes.add(code)

        source_rank = _parse_strict_rank(row.get("order"), source_name="同花顺日榜", row_idx=idx)
        if source_rank in seen_ranks:
            raise PoolFetchError(f"同花顺日榜存在重复源排名 order={source_rank}，拒绝生成冻结池。")
        seen_ranks.add(source_rank)

        name = str(row.get("name") or "").strip() or "名称未知"
        _, board_prefix = classify_symbol_prefix(code)
        items.append(
            PoolItem(
                code=code,
                raw_code=raw_code,
                name=name,
                rank=idx,
                source="ths",
                fetched_at=fetched_at,
                segment="hot",
                industry_tag="hot_rank",
                board_prefix=board_prefix,
                source_rank=source_rank,
                sample_order=None,
            )
        )

    if seen_ranks != set(range(1, limit + 1)):
        raise PoolFetchError(
            f"同花顺日榜源排名覆盖不完整（期望 1..{limit}，实际 {sorted(seen_ranks)[:5]}...），拒绝生成冻结池。"
        )

    return items, {"url": THS_HOT_URL, "params": params}, raw_files


def _to_eastmoney_secid(canonical_code: str) -> str:
    code, ex = canonical_code.split(".")
    market_num = "1" if ex == "SH" else "0"
    return f"{market_num}.{code}"


def _enrich_names_from_push2(
    session: requests.Session,
    codes: list[str],
    raw_dir: Optional[Path] = None,
    raw_hashes: Optional[dict[str, str]] = None,
) -> tuple[dict[str, str], list[str]]:
    names: dict[str, str] = {}
    raw_files: list[str] = []
    chunk_size = 50
    for chunk_idx in range(0, len(codes), chunk_size):
        chunk = codes[chunk_idx : chunk_idx + chunk_size]
        secids = ",".join(_to_eastmoney_secid(c) for c in chunk)
        params = {
            "fltt": "2",
            "invt": "2",
            "fields": "f12,f13,f14",
            "secids": secids,
        }
        try:
            payload = _request_json(
                session,
                "GET",
                EM_ULIST_URL,
                params=params,
                headers={"Referer": "https://quote.eastmoney.com/"},
                timeout=10.0,
                max_retries=1,
            )
            rf = _save_raw_response(
                raw_dir,
                f"em_ulist_{chunk_idx // chunk_size + 1}.json",
                payload,
                raw_hashes=raw_hashes,
            )
            if rf:
                raw_files.append(rf)
            diff = ((payload.get("data") or {}).get("diff")) or []
            for row in diff:
                f12 = str(row.get("f12") or "").strip()
                f13 = str(row.get("f13") or "").strip()
                f14 = str(row.get("f14") or "").strip()
                if not f12 or not f14:
                    continue
                if f13 == "1":
                    canon = f"{f12}.SH"
                elif f13 == "0":
                    canon = f"{f12}.SZ" if not f12.startswith(("4", "8", "92")) else f"{f12}.BJ"
                else:
                    canon = _normalize_pool_code(f12)
                names[canon] = f14
        except PoolRateLimitError:
            raise
        except Exception:
            # 补名失败时保留候选代码并标注“名称未知”，绝不删掉候选
            continue
    return names, raw_files


def _fetch_eastmoney_hot(
    session: requests.Session,
    limit: int,
    raw_dir: Optional[Path] = None,
    raw_hashes: Optional[dict[str, str]] = None,
) -> tuple[list[PoolItem], dict[str, Any], list[str]]:
    if limit <= 0:
        raise PoolFetchError(f"requested_limit 必须大于 0，当前为 {limit}")
    if limit > 100:
        # 按实际请求校验：尝试真实分页并核验服务端是否真正返回 > 100 只，不足即明确报错
        page_size = 100
    else:
        page_size = limit

    headers = {
        "Content-Type": "application/json",
        "Referer": "https://vipmoney.eastmoney.com/collect/stockranking/pages/ranking9_3/list.html",
        "Origin": "https://vipmoney.eastmoney.com",
    }
    raw_rows: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    seen_ranks: set[int] = set()
    raw_files: list[str] = []
    page_no = 1
    page_times: list[dict[str, Any]] = []

    while len(raw_rows) < limit:
        body = {
            "appId": "appId01",
            "globalId": "786e4c21-70dc-435a-93bb-38",
            "marketType": "",
            "pageNo": page_no,
            "pageSize": min(page_size, limit - len(raw_rows)) if limit <= 100 else page_size,
        }
        t_req = _now_iso_shanghai()
        payload = _request_json(session, "POST", EM_HOT_URL, json_body=body, headers=headers)
        rf = _save_raw_response(
            raw_dir,
            f"em_hot_p{page_no}.json",
            payload,
            raw_hashes=raw_hashes,
        )
        if rf:
            raw_files.append(rf)

        if payload.get("code") not in (0, "0", None):
            raise PoolFetchError(
                f"东财人气榜业务错误 (pageNo={page_no}): code={payload.get('code')}, msg={payload.get('msg')}"
            )
        rows = payload.get("data") or []
        page_times.append({"pageNo": page_no, "count": len(rows), "fetched_at": t_req})
        if not rows:
            break

        new_in_page = 0
        for row in rows:
            if not isinstance(row, dict):
                raise PoolFetchError(f"东财人气榜 pageNo={page_no} 记录格式非法。")
            sc = str(row.get("sc") or "").strip()
            if not sc:
                raise PoolFetchError(f"东财人气榜 pageNo={page_no} 返回缺少 sc 代码。")
            canon = _normalize_pool_code(sc)
            if canon in seen_codes:
                raise PoolFetchError(
                    f"东财人气榜 pageNo={page_no} 出现重复或回绕代码 {canon}，拒绝生成冻结池。"
                )
            seen_codes.add(canon)
            rk = _parse_strict_rank(row.get("rk"), source_name=f"东财人气榜 pageNo={page_no}", row_idx=len(raw_rows) + 1)
            if rk in seen_ranks:
                raise PoolFetchError(
                    f"东财人气榜 pageNo={page_no} 出现重复源排名 rk={rk}，拒绝生成冻结池。"
                )
            seen_ranks.add(rk)
            raw_rows.append({"canon": canon, "raw_code": sc, "rk": rk, "fetched_at": t_req})
            new_in_page += 1
            if len(raw_rows) >= limit:
                break
        if new_in_page == 0:
            break
        page_no += 1
        time.sleep(0.2)

    if len(raw_rows) < limit:
        raise PoolFetchError(
            f"东财人气榜实际仅返回 {len(raw_rows)} 只唯一代码，未满足请求数量 {limit}。"
            "（公开人气榜服务端仅提供前 100 名；严禁重复、回绕或合成补数。"
            "若需 1000 只真实股票池请使用 --source hot100_tech900）。"
        )
    if seen_ranks != set(range(1, limit + 1)):
        raise PoolFetchError(
            f"东财人气榜源排名覆盖不完整（期望 1..{limit}），拒绝生成冻结池。"
        )

    names_map, ulist_files = _enrich_names_from_push2(
        session, [r["canon"] for r in raw_rows], raw_dir=raw_dir, raw_hashes=raw_hashes
    )
    raw_files.extend(ulist_files)

    items: list[PoolItem] = []
    for idx, row in enumerate(raw_rows, start=1):
        canon = row["canon"]
        _, board_prefix = classify_symbol_prefix(canon)
        items.append(
            PoolItem(
                code=canon,
                raw_code=row["raw_code"],
                name=names_map.get(canon, "名称未知"),
                rank=idx,
                source="eastmoney",
                fetched_at=row["fetched_at"],
                segment="hot",
                industry_tag="hot_rank",
                board_prefix=board_prefix,
                source_rank=row["rk"],
                sample_order=None,
            )
        )

    return (
        items,
        {"url": EM_HOT_URL, "page_size": page_size, "pages": page_times},
        raw_files,
    )


def _parse_sina_node_count(raw_cnt: Any, node_code: str) -> int:
    if isinstance(raw_cnt, bool):
        raise PoolFetchError(f"新浪分类节点 {node_code} 总数接口返回非法类型: {raw_cnt!r}")
    if isinstance(raw_cnt, int):
        cnt = raw_cnt
    elif isinstance(raw_cnt, str) and raw_cnt.strip().isdigit():
        cnt = int(raw_cnt.strip())
    else:
        raise PoolFetchError(f"新浪分类节点 {node_code} 总数接口返回格式异常: {raw_cnt!r}")
    if cnt <= 0:
        raise PoolFetchError(f"新浪分类节点 {node_code} 声明总数为 {cnt}，拒绝接受空节点。")
    return cnt


def _fetch_sina_tech_universe(
    session: requests.Session,
    raw_dir: Optional[Path] = None,
    raw_hashes: Optional[dict[str, str]] = None,
) -> tuple[list[dict[str, str]], list[str]]:
    """拉取新浪申万科技板块全市场真实 A 股成分并逐节点核对总数与分页完整性。"""
    merged: dict[str, dict[str, str]] = {}
    raw_files: list[str] = []

    for node_code, node_label in TECH_SINA_NODES:
        cnt_raw = _request_json(
            session,
            "GET",
            SINA_COUNT_URL,
            params={"node": node_code},
            headers={"Referer": "https://vip.stock.finance.sina.com.cn/"},
            timeout=15.0,
        )
        expected_count = _parse_sina_node_count(cnt_raw, node_code)
        rf_cnt = _save_raw_response(
            raw_dir,
            f"sina_{node_code}_count.json",
            {"node": node_code, "count": expected_count},
            raw_hashes=raw_hashes,
        )
        if rf_cnt:
            raw_files.append(rf_cnt)

        page = 1
        node_rows: list[dict[str, Any]] = []
        node_seen: set[str] = set()
        while True:
            params = {
                "page": str(page),
                "num": "100",
                "sort": "symbol",
                "asc": "1",
                "node": node_code,
            }
            data = _request_json(
                session,
                "GET",
                SINA_NODE_URL,
                params=params,
                headers={"Referer": "https://vip.stock.finance.sina.com.cn/"},
                timeout=15.0,
            )
            if not isinstance(data, list):
                raise PoolFetchError(f"新浪分类接口 {node_code} page={page} 返回格式异常。")
            if page == 1 and not data:
                raise PoolFetchError(
                    f"新浪分类节点 {node_code} ({node_label}) 首屏返回为空，拒绝生成冻结池。"
                )
            if not data:
                break

            node_rows.extend(data)
            fetched_at = _now_iso_shanghai()
            for row in data:
                if not isinstance(row, dict):
                    raise PoolFetchError(
                        f"新浪分类节点 {node_code} page={page} 记录格式非法: {row!r}"
                    )
                raw_sym = str(row.get("symbol") or "").strip()
                raw_name = str(row.get("name") or "").strip()
                if not raw_sym or not raw_name:
                    raise PoolFetchError(
                        f"新浪分类节点 {node_code} page={page} 存在缺字段记录（symbol/name 不可为空）。"
                    )
                canon = _normalize_pool_code(raw_sym)
                if canon in node_seen:
                    raise PoolFetchError(
                        f"新浪分类节点 {node_code} page={page} 出现同行业重复或翻页回绕代码 {canon}，拒绝生成冻结池。"
                    )
                node_seen.add(canon)

                if canon not in merged:
                    merged[canon] = {
                        "code": canon,
                        "raw_code": raw_sym,
                        "name": raw_name,
                        "industry_tag": f"{node_code}({node_label})",
                        "fetched_at": fetched_at,
                    }
                else:
                    existing_tag = merged[canon]["industry_tag"]
                    tag_part = f"{node_code}({node_label})"
                    if tag_part not in existing_tag:
                        merged[canon]["industry_tag"] = f"{existing_tag};{tag_part}"

            if len(data) < 100:
                break
            page += 1
            time.sleep(0.25)

        if len(node_seen) != expected_count:
            raise PoolFetchError(
                f"新浪分类节点 {node_code} ({node_label}) 实际拉取唯一标的数量 ({len(node_seen)}) "
                f"与源声明总数 ({expected_count}) 不一致（疑似缺页或截断），拒绝生成冻结池。"
            )

        rf = _save_raw_response(
            raw_dir,
            f"sina_{node_code}.json",
            node_rows,
            raw_hashes=raw_hashes,
        )
        if rf:
            raw_files.append(rf)
        time.sleep(0.25)

    ordered = [merged[k] for k in sorted(merged.keys())]
    return ordered, raw_files


def _default_hs300_fetcher(as_of_str: str, socket_timeout: float = 30.0) -> list[dict[str, str]]:
    """使用 BaoStock 查询指定历史日期的沪深 300 成分股名单。"""
    prev_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(socket_timeout)
    try:
        lg = bs.login()
        _raise_if_result_error(lg, "login", "登录响应")
        try:
            rs = bs.query_hs300_stocks(date=as_of_str)
            return _consume_result_rows(rs, "query_hs300_stocks")
        finally:
            try:
                bs.logout()
            except Exception:
                pass
    finally:
        socket.setdefaulttimeout(prev_timeout)


def _fetch_hs300_pool(
    *,
    as_of_str: str,
    limit: int,
    raw_dir: Optional[Path] = None,
    raw_hashes: Optional[dict[str, str]] = None,
    hs300_fetcher: Optional[Callable[[str], list[dict[str, str]]]] = None,
) -> tuple[list[PoolItem], dict[str, Any], list[str], Optional[str]]:
    if limit <= 0 or limit > 300:
        raise PoolFetchError(
            f"沪深 300 成分上限为 300 只，不支持 requested_limit={limit}。"
        )
    fetcher = hs300_fetcher or _default_hs300_fetcher
    rows = fetcher(as_of_str)
    raw_files: list[str] = []
    rf = _save_raw_response(
        raw_dir,
        f"hs300_{as_of_str.replace('-', '')}.json",
        {"as_of": as_of_str, "rows": rows},
        raw_hashes=raw_hashes,
    )
    if rf:
        raw_files.append(rf)

    if not isinstance(rows, list) or len(rows) < limit:
        raise PoolFetchError(
            f"沪深 300 成分在 {as_of_str} 返回条数不足：请求 {limit} 只，实际返回 {len(rows) if isinstance(rows, list) else 0} 只。"
        )

    fetched_at = _now_iso_shanghai()
    items: list[PoolItem] = []
    seen_codes: set[str] = set()
    update_dates: set[str] = set()
    for idx, row in enumerate(rows[:limit], start=1):
        if not isinstance(row, dict):
            raise PoolFetchError(f"沪深 300 第 {idx} 条数据格式非法。")
        raw_code = str(row.get("code") or "").strip()
        if not raw_code:
            raise PoolFetchError(f"沪深 300 第 {idx} 条缺少证券代码。")
        canon = _normalize_pool_code(raw_code)
        if canon in seen_codes:
            raise PoolFetchError(f"沪深 300 在 {as_of_str} 存在重复代码 {canon}，拒绝生成冻结池。")
        seen_codes.add(canon)
        upd = str(row.get("updateDate") or "").strip()
        try:
            effective = date.fromisoformat(upd)
        except ValueError as exc:
            raise PoolFetchError(f"沪深 300 {canon} 缺少有效的成分日期 updateDate={upd!r}。") from exc
        if effective.isoformat() != upd or effective > date.fromisoformat(as_of_str):
            raise PoolFetchError(f"沪深 300 {canon} 成分日期 {upd} 与查询时点 {as_of_str} 不符。")
        update_dates.add(upd)
        name = str(row.get("code_name") or row.get("name") or "").strip() or "名称未知"
        _, board_prefix = classify_symbol_prefix(canon)
        items.append(
            PoolItem(
                code=canon,
                raw_code=raw_code,
                name=name,
                rank=idx,
                source="baostock_hs300",
                fetched_at=fetched_at,
                segment="hs300",
                industry_tag=f"updateDate={upd}",
                board_prefix=board_prefix,
                source_rank=idx,
                sample_order=None,
            )
        )

    source_asof = max(update_dates)
    req_meta: dict[str, Any] = {
        "as_of": as_of_str,
        "update_dates": sorted(update_dates),
        "raw_count": len(rows),
    }
    return items, req_meta, raw_files, source_asof


def _publish_pool_and_raw(
    *,
    out: Path,
    raw_dir: Path,
    staging_raw_dir: Path,
    pool_bytes: bytes,
) -> None:
    """在全部抓取与校验完成后原子发布池文件与原始响应证据目录（失败绝不覆盖旧证据）。"""
    tmp_out = out.with_name(f".{out.name}.{hashlib.sha256(pool_bytes).hexdigest()[:8]}.tmp")
    tmp_out.write_bytes(pool_bytes)

    backup_raw_dir: Optional[Path] = None
    installed_new_raw = False
    if raw_dir.exists():
        backup_raw_dir = out.parent / f".{raw_dir.name}.bak.{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        raw_dir.replace(backup_raw_dir)
    try:
        staging_raw_dir.replace(raw_dir)
        installed_new_raw = True
        tmp_out.replace(out)
    except Exception:
        if tmp_out.exists():
            tmp_out.unlink(missing_ok=True)
        if installed_new_raw and raw_dir.exists():
            shutil.rmtree(raw_dir)
        if backup_raw_dir is not None and backup_raw_dir.exists() and not raw_dir.exists():
            backup_raw_dir.replace(raw_dir)
        raise
    else:
        if backup_raw_dir is not None and backup_raw_dir.exists():
            shutil.rmtree(backup_raw_dir, ignore_errors=True)


def build_frozen_pool_from_items(
    *,
    source: str,
    rank_type: str,
    request_params: dict[str, Any],
    requested_limit: int,
    items: Sequence[PoolItem],
    output_path: str | Path,
    source_asof: Optional[str] = None,
    raw_files: Sequence[str] = (),
    raw_hashes: Optional[dict[str, str]] = None,
    started_at: Optional[str] = None,
) -> FrozenPool:
    """将已校验条目序列化并原子写入冻结股票池 JSON（供 pool-fetch 与选股器共用）。"""
    all_codes = [it.code for it in items]
    if len(set(all_codes)) != len(all_codes):
        raise PoolFetchError("生成股票池存在重复证券代码，拒绝写入。")
    if len(items) != requested_limit:
        raise PoolFetchError(
            f"生成股票池数量 ({len(items)}) 与请求 ({requested_limit}) 不一致，拒绝写入。"
        )

    finished_at = _now_iso_shanghai()
    st = started_at or finished_at
    sh_date = datetime.now(SHANGHAI_TZ).date().isoformat()
    draft = FrozenPool(
        schema_version=1,
        pool_id="",
        source=source,
        rank_type=rank_type,
        request_params=request_params,
        requested_limit=requested_limit,
        actual_count=len(items),
        fetched_started_at=st,
        fetched_finished_at=finished_at,
        fetched_date_shanghai=sh_date,
        source_asof=source_asof,
        raw_response_files=tuple(raw_files),
        raw_response_hashes=dict(raw_hashes or {}),
        items=tuple(items),
    )
    pool_id = compute_pool_id(draft.to_dict(include_pool_id=False))
    frozen = FrozenPool(
        schema_version=draft.schema_version,
        pool_id=pool_id,
        source=draft.source,
        rank_type=draft.rank_type,
        request_params=draft.request_params,
        requested_limit=draft.requested_limit,
        actual_count=draft.actual_count,
        fetched_started_at=draft.fetched_started_at,
        fetched_finished_at=draft.fetched_finished_at,
        fetched_date_shanghai=draft.fetched_date_shanghai,
        source_asof=draft.source_asof,
        raw_response_files=draft.raw_response_files,
        raw_response_hashes=draft.raw_response_hashes,
        items=draft.items,
    )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    pool_bytes = json.dumps(
        frozen.to_dict(include_pool_id=True), ensure_ascii=False, indent=2
    ).encode("utf-8")
    tmp_out = out.with_name(f".{out.name}.{pool_id[:8]}.tmp")
    tmp_out.write_bytes(pool_bytes)
    tmp_out.replace(out)
    return frozen


def fetch_and_freeze_pool(
    source: str,
    limit: int,
    output_path: str | Path,
    *,
    hot_source: str = "ths",
    seed: int = DEFAULT_POOL_SEED,
    as_of: Optional[str | date] = None,
    session_factory: Callable[[], requests.Session] = _new_session,
    hs300_fetcher: Optional[Callable[[str], list[dict[str, str]]]] = None,
) -> FrozenPool:
    """显式拉取并冻结股票池文件（只在此命令运行，batch/resume/replay 永不重拉榜）。"""
    src = source.strip().lower()
    if src not in ("ths", "eastmoney", "hot100_tech900", "hs300"):
        raise ValueError(
            f"未知股票池来源 {source!r}，可选: ths / eastmoney / hot100_tech900 / hs300"
        )
    if src == "hot100_tech900":
        if limit != 1000:
            raise PoolFetchError(
                f"hot100_tech900 组合池固定口径为 热门100 + 随机科技900 = 1000 只，不支持 requested_limit={limit}。"
            )
        hs = hot_source.strip().lower()
        if hs not in ("ths", "eastmoney"):
            raise ValueError(f"hot100_tech900 的 --hot-source 仅支持 ths 或 eastmoney，当前为 {hot_source!r}")
    else:
        hs = src

    as_of_str: Optional[str] = None
    if src == "hs300":
        if as_of is None:
            raise PoolFetchError("拉取 hs300 历史成分股池必须指定 --as-of YYYY-MM-DD（如 2025-12-31）。")
        as_of_str = as_of.isoformat() if isinstance(as_of, date) else str(as_of).strip()
        datetime.strptime(as_of_str, "%Y-%m-%d")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    raw_dir = out.parent / f"{out.stem}_raw"
    staging_raw_dir = Path(tempfile.mkdtemp(prefix=f".{out.stem}_raw_tmp_", dir=str(out.parent)))
    raw_hashes: dict[str, str] = {}
    started_at = _now_iso_shanghai()
    sh_date = datetime.now(SHANGHAI_TZ).date().isoformat()
    session = session_factory()
    source_asof: Optional[str] = None

    try:
        try:
            if src == "ths":
                items, req_meta, raw_files = _fetch_ths_hot(
                    session, limit=limit, raw_dir=staging_raw_dir, raw_hashes=raw_hashes
                )
                rank_type = "ths_day_hot"
                request_params: dict[str, Any] = {"source": "ths", "limit": limit, **req_meta}
            elif src == "eastmoney":
                items, req_meta, raw_files = _fetch_eastmoney_hot(
                    session, limit=limit, raw_dir=staging_raw_dir, raw_hashes=raw_hashes
                )
                rank_type = "eastmoney_popularity"
                request_params = {"source": "eastmoney", "limit": limit, **req_meta}
            elif src == "hs300":
                assert as_of_str is not None
                items, req_meta, raw_files, source_asof = _fetch_hs300_pool(
                    as_of_str=as_of_str,
                    limit=limit,
                    raw_dir=staging_raw_dir,
                    raw_hashes=raw_hashes,
                    hs300_fetcher=hs300_fetcher,
                )
                rank_type = "hs300_constituents"
                request_params = {"source": "hs300", "limit": limit, **req_meta}
            else:
                if hs == "ths":
                    hot_items, hot_meta, hot_raw = _fetch_ths_hot(
                        session, limit=100, raw_dir=staging_raw_dir, raw_hashes=raw_hashes
                    )
                else:
                    hot_items, hot_meta, hot_raw = _fetch_eastmoney_hot(
                        session, limit=100, raw_dir=staging_raw_dir, raw_hashes=raw_hashes
                    )

                hot_codes = {item.code for item in hot_items}
                if len(hot_codes) != 100:
                    raise PoolFetchError(f"热门股部分去重后仅 {len(hot_codes)} 只，未满 100 只。")

                tech_universe, tech_raw = _fetch_sina_tech_universe(
                    session, raw_dir=staging_raw_dir, raw_hashes=raw_hashes
                )
                tech_candidates = [row for row in tech_universe if row["code"] not in hot_codes]
                if len(tech_candidates) < 900:
                    raise PoolFetchError(
                        f"剔除热门 100 后全市场科技股候选仅 {len(tech_candidates)} 只，不足 900 只。"
                    )

                rng = random.Random(int(seed))
                sampled_tech = rng.sample(tech_candidates, 900)

                items = list(hot_items)
                for sample_idx, row in enumerate(sampled_tech, start=1):
                    code = row["code"]
                    _, board_prefix = classify_symbol_prefix(code)
                    items.append(
                        PoolItem(
                            code=code,
                            raw_code=row["raw_code"],
                            name=row["name"],
                            rank=100 + sample_idx,
                            source=f"sina_sw_tech(seed={int(seed)})",
                            fetched_at=row["fetched_at"],
                            segment="tech",
                            industry_tag=row["industry_tag"],
                            board_prefix=board_prefix,
                            source_rank=None,
                            sample_order=sample_idx,
                        )
                    )

                raw_files = hot_raw + tech_raw
                rank_type = f"{hs}_hot100_plus_sina_sw_tech900"
                request_params = {
                    "source": "hot100_tech900",
                    "hot_source": hs,
                    "hot_count": 100,
                    "hot_meta": hot_meta,
                    "tech_definition": TECH_DEFINITION_VERSION,
                    "sampling_algorithm": SAMPLING_ALGORITHM_VERSION,
                    "tech_source": "sina_market_center_sw",
                    "tech_nodes": [{"node": n, "label": lbl} for n, lbl in TECH_SINA_NODES],
                    "tech_universe_total": len(tech_universe),
                    "hot_overlap_excluded": len(tech_universe) - len(tech_candidates),
                    "tech_eligible_candidates": len(tech_candidates),
                    "tech_sample_count": 900,
                    "seed": int(seed),
                }
        finally:
            session.close()

        # 最终唯一性与数量完整性强校验
        all_codes = [it.code for it in items]
        if len(set(all_codes)) != len(all_codes):
            raise PoolFetchError("生成股票池存在重复证券代码，拒绝写入。")
        if len(items) != limit:
            raise PoolFetchError(f"生成股票池数量 ({len(items)}) 与请求 ({limit}) 不一致，拒绝写入。")

        finished_at = _now_iso_shanghai()
        draft = FrozenPool(
            schema_version=1,
            pool_id="",
            source=src,
            rank_type=rank_type,
            request_params=request_params,
            requested_limit=limit,
            actual_count=len(items),
            fetched_started_at=started_at,
            fetched_finished_at=finished_at,
            fetched_date_shanghai=sh_date,
            source_asof=source_asof,
            raw_response_files=tuple(raw_files),
            raw_response_hashes=dict(raw_hashes),
            items=tuple(items),
        )
        pool_id = compute_pool_id(draft.to_dict(include_pool_id=False))
        frozen = FrozenPool(
            schema_version=draft.schema_version,
            pool_id=pool_id,
            source=draft.source,
            rank_type=draft.rank_type,
            request_params=draft.request_params,
            requested_limit=draft.requested_limit,
            actual_count=draft.actual_count,
            fetched_started_at=draft.fetched_started_at,
            fetched_finished_at=draft.fetched_finished_at,
            fetched_date_shanghai=draft.fetched_date_shanghai,
            source_asof=draft.source_asof,
            raw_response_files=draft.raw_response_files,
            raw_response_hashes=draft.raw_response_hashes,
            items=draft.items,
        )

        pool_bytes = json.dumps(
            frozen.to_dict(include_pool_id=True), ensure_ascii=False, indent=2
        ).encode("utf-8")
        _publish_pool_and_raw(
            out=out,
            raw_dir=raw_dir,
            staging_raw_dir=staging_raw_dir,
            pool_bytes=pool_bytes,
        )
        return frozen
    finally:
        if staging_raw_dir.exists():
            shutil.rmtree(staging_raw_dir, ignore_errors=True)


def parse_and_verify_pool_bytes(
    pool_bytes: bytes,
    *,
    source_label: str = "<bytes>",
) -> FrozenPool:
    """从原始字节解析冻结股票池 JSON 并校验 pool_id、数量与代码唯一性。"""
    raw = json.loads(pool_bytes.decode("utf-8"))
    if not isinstance(raw, dict):
        raise PoolFetchError(f"股票池文件格式非法: {source_label}")

    recorded_id = str(raw.get("pool_id") or "").strip()
    if not recorded_id:
        raise PoolFetchError(f"股票池文件缺少 pool_id: {source_label}")

    without_id = {k: v for k, v in raw.items() if k != "pool_id"}
    expected_id = compute_pool_id(without_id)
    if recorded_id != expected_id:
        raise PoolFetchError(
            f"股票池文件校验失败（内容被修改或损坏）: pool_id={recorded_id}, expected={expected_id}"
        )

    raw_items = raw.get("items") or []
    items: list[PoolItem] = []
    seen: set[str] = set()
    for row in raw_items:
        raw_item_code = str(row["code"])
        canon = _normalize_pool_code(raw_item_code)
        if raw_item_code != canon:
            raise PoolFetchError(
                f"股票池条目代码 {raw_item_code!r} 非规范格式（期望 {canon!r}），拒绝在保留原 pool_id 下静默改写内容: {source_label}"
            )
        if canon in seen:
            raise PoolFetchError(f"股票池包含重复代码 {canon}: {source_label}")
        seen.add(canon)
        _, default_board = classify_symbol_prefix(canon)
        if "board_prefix" in row and str(row["board_prefix"]) != default_board:
            raise PoolFetchError(
                f"股票池条目 {canon} board_prefix={row['board_prefix']!r} 与代码前缀推断 {default_board!r} 不一致: {source_label}"
            )
        items.append(
            PoolItem(
                code=canon,
                raw_code=str(row.get("raw_code", canon)),
                name=str(row.get("name", "名称未知")),
                rank=int(row["rank"]),
                source=str(row.get("source", raw.get("source", ""))),
                fetched_at=str(row.get("fetched_at", raw.get("fetched_finished_at", ""))),
                segment=str(row.get("segment", "single")),
                industry_tag=str(row.get("industry_tag", "")),
                board_prefix=str(row.get("board_prefix", default_board)),
                source_rank=row.get("source_rank"),
                sample_order=row.get("sample_order"),
            )
        )

    actual_count = int(raw["actual_count"])
    if actual_count != len(items):
        raise PoolFetchError(
            f"股票池 actual_count={actual_count} 与实际条目数 {len(items)} 不一致: {source_label}"
        )

    return FrozenPool(
        schema_version=int(raw["schema_version"]),
        pool_id=recorded_id,
        source=str(raw["source"]),
        rank_type=str(raw["rank_type"]),
        request_params=dict(raw.get("request_params") or {}),
        requested_limit=int(raw["requested_limit"]),
        actual_count=actual_count,
        fetched_started_at=str(raw["fetched_started_at"]),
        fetched_finished_at=str(raw["fetched_finished_at"]),
        fetched_date_shanghai=str(raw.get("fetched_date_shanghai") or ""),
        source_asof=raw.get("source_asof"),
        raw_response_files=tuple(str(x) for x in (raw.get("raw_response_files") or ())),
        raw_response_hashes={
            str(k): str(v) for k, v in (raw.get("raw_response_hashes") or {}).items()
        },
        items=tuple(items),
    )


def load_and_verify_pool_with_bytes(pool_path: str | Path) -> tuple[FrozenPool, bytes]:
    """单次读取股票池文件字节，同时完成完整性校验并返回原始字节以供冻结。"""
    p = Path(pool_path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"股票池文件不存在: {p}")

    raw_bytes = p.read_bytes()
    pool = parse_and_verify_pool_bytes(raw_bytes, source_label=str(p))
    return pool, raw_bytes


def load_and_verify_pool(pool_path: str | Path) -> FrozenPool:
    """加载冻结股票池 JSON 并校验 pool_id、数量与代码唯一性。"""
    pool, _ = load_and_verify_pool_with_bytes(pool_path)
    return pool
