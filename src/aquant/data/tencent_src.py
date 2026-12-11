"""腾讯公开历史日线备用源（仅补原始价量，遵守限频/退避与 403 立即停用规则）。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import time
from typing import Optional

import requests

from aquant.config import DataIntegrityError, SourceRateLimitError, normalize_symbol, to_tencent_code
from aquant.models import DailyBar

TENCENT_FQKLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"


class EndpointForbiddenError(SourceRateLimitError, RuntimeError):
    """上游返回 HTTP 403 时立即停止访问该端点。"""


def fetch_raw_bars_from_tencent(
    canonical_symbol: str,
    start_date: date,
    end_date: date,
    timeout: float = 10.0,
    max_retries: int = 2,
) -> tuple[DailyBar, ...]:
    """拉取腾讯不复权历史日线（仅作原始价格/成交量备用源，不含公司行为与 ST 状态）。"""
    sym = normalize_symbol(canonical_symbol)
    tx_code = to_tencent_code(sym)

    # 分年请求以避开单次条数上限
    all_rows: dict[date, list] = {}
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) aquant/0.1"}

    for year in range(start_date.year, end_date.year + 1):
        seg_start = max(start_date, date(year, 1, 1))
        seg_end = min(end_date, date(year, 12, 31))
        param = f"{tx_code},day,{seg_start.isoformat()},{seg_end.isoformat()},320,"
        payload = _request_json_with_backoff(
            TENCENT_FQKLINE_URL,
            params={"param": param},
            headers=headers,
            timeout=timeout,
            max_retries=max_retries,
        )
        stock_data = (payload.get("data") or {}).get(tx_code) or {}
        day_rows = stock_data.get("day") or []
        for item in day_rows:
            if not isinstance(item, list) or len(item) < 6:
                continue
            td = datetime.strptime(str(item[0]), "%Y-%m-%d").date()
            if start_date <= td <= end_date:
                all_rows[td] = item

    if not all_rows:
        raise DataIntegrityError(sym, None, f"腾讯备用源未返回 {start_date}..{end_date} 区间日线。")

    bars: list[DailyBar] = []
    prev_close: Optional[Decimal] = None
    for td in sorted(all_rows.keys()):
        item = all_rows[td]
        # 腾讯日线数组顺序：[date, open, close, high, low, volume(手)]
        op = Decimal(str(item[1]))
        cl = Decimal(str(item[2]))
        hi = Decimal(str(item[3]))
        lo = Decimal(str(item[4]))
        vol_hands = Decimal(str(item[5]))
        vol_shares = int((vol_hands * Decimal("100")).to_integral_value())

        bars.append(
            DailyBar(
                symbol=sym,
                trade_date=td,
                open=op,
                high=hi,
                low=lo,
                close=cl,
                preclose=prev_close,
                volume=vol_shares,
                amount=Decimal("0"),  # 腾讯该端点不返回精确成交额
                is_suspended=(vol_shares == 0),
                is_st=False,
                source="tencent_fallback",
            )
        )
        prev_close = cl

    return tuple(bars)


def _request_json_with_backoff(
    url: str,
    params: dict[str, str],
    headers: dict[str, str],
    timeout: float,
    max_retries: int,
) -> dict:
    last_err: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=timeout)
            if resp.status_code == 403:
                raise EndpointForbiddenError(f"端点返回 HTTP 403，已按规则停用请求: {url}")
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if (retry_after and retry_after.isdigit()) else 2.0 * (attempt + 1)
                if attempt < max_retries:
                    time.sleep(min(wait, 15.0))
                    continue
                resp.raise_for_status()
            resp.raise_for_status()
            return resp.json()
        except EndpointForbiddenError:
            raise
        except Exception as exc:
            last_err = exc
            if attempt < max_retries:
                time.sleep(1.5 * (2**attempt))

    raise RuntimeError(f"腾讯备用源请求失败: {last_err}") from last_err
