"""批量回测离线汇总 HTML 与 UTF-8 CSV 报告生成（零外链、确定性字节输出、强制前视偏差提示）。"""

from __future__ import annotations

from collections import Counter
import csv
import json
from pathlib import Path
from typing import Any, Sequence

from jinja2 import Environment, select_autoescape

from aquant import ENGINE_VERSION

BATCH_REPORT_VERSION = "0.2.1"

BATCH_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>aquant 批量回测汇总报告 - {{ manifest.strategy_name }} ({{ manifest.start_date }} ~ {{ manifest.end_date }})</title>
<style>
  :root {
    --bg: #f6f8fb;
    --card: #ffffff;
    --text: #1c2434;
    --muted: #64748b;
    --border: #e2e8f0;
    --primary: #1d4ed8;
    --pos: #15803d;
    --neg: #b91c1c;
    --warn-bg: #fffbeb;
    --warn-border: #f59e0b;
    --warn-text: #92400e;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: "Microsoft YaHei", "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    line-height: 1.55;
  }
  .container { max-width: 1420px; margin: 0 auto; }
  h1 { margin: 0 0 6px; font-size: 24px; }
  h2 { margin: 26px 0 12px; font-size: 18px; border-left: 4px solid var(--primary); padding-left: 10px; }
  .subtitle { color: var(--muted); font-size: 13px; margin-bottom: 16px; }
  .bias-banner {
    background: var(--warn-bg); border: 2px solid var(--warn-border); color: var(--warn-text);
    border-radius: 10px; padding: 14px 18px; margin-bottom: 18px; font-size: 14px; font-weight: 600;
  }
  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 16px 20px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  }
  .meta-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 10px 18px; font-size: 13px;
  }
  .meta-item .k { color: var(--muted); display: block; font-size: 12px; }
  .meta-item .v { font-weight: 600; word-break: break-all; }
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 12px; margin-bottom: 16px;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 15px;
  }
  .kpi .label { color: var(--muted); font-size: 12px; }
  .kpi .val { font-size: 21px; font-weight: 700; margin: 4px 0; }
  .kpi .sub { color: var(--muted); font-size: 11px; }
  .pos { color: var(--pos); }
  .neg { color: var(--neg); }
  .table-scroll { overflow-x: auto; max-height: 760px; overflow-y: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td {
    text-align: left; padding: 7px 9px; border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }
  th { background: #f8fafc; color: #334155; font-weight: 600; position: sticky; top: 0; z-index: 1; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  td.wrap { white-space: normal; min-width: 220px; max-width: 380px; }
  .badge {
    display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600;
  }
  .badge-success { background: #dcfce7; color: #166534; }
  .badge-skipped { background: #fef3c7; color: #92400e; }
  .badge-failed { background: #fee2e2; color: #991b1b; }
  .badge-pending { background: #e2e8f0; color: #475569; }
  .breakdown-list { margin: 6px 0 0; padding-left: 18px; font-size: 13px; }
  .footer {
    color: var(--muted); font-size: 12px; margin-top: 24px; padding-top: 12px;
    border-top: 1px solid var(--border);
  }
</style>
</head>
<body>
<div class="container">
  <h1>aquant 批量回测汇总报告</h1>
  <div class="subtitle">
    策略：<strong>{{ manifest.strategy_name }}</strong> | 回测区间：{{ manifest.start_date }} ~ {{ manifest.end_date }} | 引擎：{{ engine_version }} | 仅限本地免费研究回测
  </div>

  <div class="bias-banner">
    [前视偏差与幸存者偏差提示] {{ bias_warning }}
  </div>

  <div class="kpi-grid">
    <div class="kpi">
      <div class="label">原始入池总数</div>
      <div class="val">{{ stats.total_count }}</div>
      <div class="sub">代码初筛主板 {{ stats.mainboard_prefix_count }} 只 | 非主板 {{ stats.non_mainboard_prefix_count }} 只</div>
    </div>
    <div class="kpi">
      <div class="label">回测成功 (success)</div>
      <div class="val pos">{{ stats.success_count }}</div>
      <div class="sub">占原始池 {{ stats.success_coverage_str }}（含 0 成交 {{ stats.zero_trade_count }} 只）</div>
    </div>
    <div class="kpi">
      <div class="label">范围/生命周期跳过 (skipped)</div>
      <div class="val">{{ stats.skipped_count }}</div>
      <div class="sub">占比 {{ stats.skipped_pct_str }}（不混入收益排名）</div>
    </div>
    <div class="kpi">
      <div class="label">异常失败 (failed)</div>
      <div class="val neg">{{ stats.failed_count }}</div>
      <div class="sub">未完成 pending/running: {{ stats.pending_count }}</div>
    </div>
    <div class="kpi">
      <div class="label">成功标的正收益占比</div>
      <div class="val">{{ stats.positive_return_str }}</div>
      <div class="sub">盈利 {{ stats.positive_count }} / 成功 {{ stats.success_count }}（单股独立账户，不可相加）</div>
    </div>
  </div>

  <div class="card">
    <div class="meta-grid">
      <div class="meta-item"><span class="k">股票池 ID (pool_id)</span><span class="v">{{ pool.pool_id }}</span></div>
      <div class="meta-item"><span class="k">股票池来源 / 排名口径</span><span class="v">{{ pool.source }} / {{ pool.rank_type }}</span></div>
      <div class="meta-item"><span class="k">池抓取起止时间</span><span class="v">{{ pool.fetched_started_at }} ~ {{ pool.fetched_finished_at }}</span></div>
      <div class="meta-item"><span class="k">官方发布时间 (source_asof)</span><span class="v">{{ pool.source_asof or "无官方发布时间（以本地观测抓取时间为准）" }}</span></div>
      <div class="meta-item"><span class="k">策略参数</span><span class="v">{{ strategy_params_text }}</span></div>
      <div class="meta-item"><span class="k">账户与交易口径</span><span class="v">每只独立初始资金 {{ manifest.initial_cash }} 元，滑点 {{ manifest.slippage_ticks }} 档；T+1/涨跌停/100股手/2015-08-01 起按日费率表</span></div>
    </div>
  </div>

  {% if skipped_breakdown or failed_breakdown %}
  <div class="card">
    <div class="meta-grid">
      <div>
        <strong>跳过原因分布（共 {{ stats.skipped_count }} 只）</strong>
        {% if skipped_breakdown %}
        <ul class="breakdown-list">
          {% for code_name, cnt in skipped_breakdown %}
          <li><code>{{ code_name }}</code>: {{ cnt }} 只</li>
          {% endfor %}
        </ul>
        {% else %}
        <div class="subtitle" style="margin:6px 0 0;">无跳过标的</div>
        {% endif %}
      </div>
      <div>
        <strong>失败原因分布（共 {{ stats.failed_count }} 只）</strong>
        {% if failed_breakdown %}
        <ul class="breakdown-list">
          {% for code_name, cnt in failed_breakdown %}
          <li><code>{{ code_name }}</code>: {{ cnt }} 只</li>
          {% endfor %}
        </ul>
        {% else %}
        <div class="subtitle" style="margin:6px 0 0;">无失败标的</div>
        {% endif %}
      </div>
    </div>
  </div>
  {% endif %}

  <h2>一、全部标的扫描明细（成功按未四舍五入净收益率降序、代码升序排列）</h2>
  <div class="card">
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>排名</th>
            <th>代码</th>
            <th>名称</th>
            <th>原榜名次 / 抽样序号</th>
            <th>分区/行业</th>
            <th>状态</th>
            <th>原因码</th>
            <th class="num">净收益率</th>
            <th class="num">最大回撤</th>
            <th class="num">夏普比率</th>
            <th class="num">扣费胜率</th>
            <th class="num">成交笔数</th>
            <th class="num">总费用(元)</th>
            <th class="num">期末净值(元)</th>
            <th>快照 ID / 采集时间 / 截止日</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {% for row in rows %}
          <tr>
            <td class="num">{{ row.display_order }}</td>
            <td>{{ row.code }}</td>
            <td>{{ row.display_name }}</td>
            <td class="num">{{ row.pool_rank }}</td>
            <td>{{ row.segment_label }}</td>
            <td><span class="badge badge-{{ row.badge_kind }}">{{ row.status }}</span></td>
            <td><code>{{ row.reason_code }}</code></td>
            <td class="num {{ row.net_return_class }}">{{ row.net_return_str }}</td>
            <td class="num">{{ row.max_drawdown_str }}</td>
            <td class="num">{{ row.sharpe_str }}</td>
            <td class="num">{{ row.win_rate_str }}</td>
            <td class="num">{{ row.trade_count_str }}</td>
            <td class="num">{{ row.total_fees_str }}</td>
            <td class="num">{{ row.final_equity_str }}</td>
            <td>{{ row.snapshot_summary }}</td>
            <td class="wrap">{{ row.reason_detail }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>

  <div class="footer">
    规则声明：每只标的采用独立同额资金账本回测，严禁直接相加称作组合收益；skipped / failed 标的未填假零收益；报告版本 {{ report_version }}。
  </div>
</div>
</body>
</html>
"""


def build_bias_warning(pool: dict[str, Any], manifest: dict[str, Any]) -> str:
    src = pool.get("source", "")
    rank_type = pool.get("rank_type", "")
    fetched_at = pool.get("fetched_finished_at", "")
    start_d = manifest.get("start_date", "")
    end_d = manifest.get("end_date", "")
    return (
        f"本报告使用【来源={src}（{rank_type}），抓取时间={fetched_at}】的股票池，"
        f"回测【{start_d} ~ {end_d}】。"
        "股票池在回测结束之后选定，存在事后选样／前视偏差，也不能消除幸存者偏差。"
        "结果仅供当前候选的历史特征比较，不能解释为当时可执行策略或预期收益。"
    )


def _safe_csv_text(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _sort_key(item: dict[str, Any]) -> tuple[int, float, str, int]:
    status = str(item.get("status", "pending"))
    code = str(item.get("code", ""))
    rank = int(item.get("pool_rank") or 0)
    if status == "success":
        nr = item.get("net_return")
        if nr is None:
            return (0, 1.0, code, rank)
        return (0, -float(nr), code, rank)
    if status == "skipped":
        return (1, 0.0, code, rank)
    if status == "failed":
        return (2, 0.0, code, rank)
    return (3, 0.0, code, rank)


def _fmt_pct(val: Any) -> str:
    if val is None:
        return "无可用值"
    return f"{float(val) * 100:.2f}%"


def _fmt_float(val: Any, digits: int = 3) -> str:
    if val is None:
        return "无可用值"
    return f"{float(val):.{digits}f}"


def generate_batch_reports(
    *,
    manifest: dict[str, Any],
    pool: dict[str, Any],
    items: Sequence[dict[str, Any]],
    html_path: str | Path,
    csv_path: str | Path,
) -> tuple[Path, Path]:
    """生成离线批量汇总 HTML 与 UTF-8 CSV（仅使用冻结元数据，确保离线重算逐字节一致）。"""
    ordered = sorted(items, key=_sort_key)
    bias_warning = build_bias_warning(pool, manifest)

    total_count = len(ordered)
    mainboard_prefix_count = sum(1 for it in ordered if it.get("board_prefix") == "MAINBOARD")
    non_mainboard_prefix_count = total_count - mainboard_prefix_count

    success_items = [it for it in ordered if it.get("status") == "success"]
    skipped_items = [it for it in ordered if it.get("status") == "skipped"]
    failed_items = [it for it in ordered if it.get("status") == "failed"]
    pending_items = [it for it in ordered if it.get("status") not in ("success", "skipped", "failed")]

    zero_trade_count = sum(1 for it in success_items if int(it.get("trade_count") or 0) == 0)
    positive_count = sum(
        1 for it in success_items if it.get("net_return") is not None and float(it["net_return"]) > 0.0
    )

    stats = {
        "total_count": total_count,
        "mainboard_prefix_count": mainboard_prefix_count,
        "non_mainboard_prefix_count": non_mainboard_prefix_count,
        "success_count": len(success_items),
        "skipped_count": len(skipped_items),
        "failed_count": len(failed_items),
        "pending_count": len(pending_items),
        "zero_trade_count": zero_trade_count,
        "positive_count": positive_count,
        "success_coverage_str": f"{(len(success_items) / total_count * 100):.2f}%" if total_count else "0.00%",
        "skipped_pct_str": f"{(len(skipped_items) / total_count * 100):.2f}%" if total_count else "0.00%",
        "positive_return_str": (
            f"{(positive_count / len(success_items) * 100):.2f}%" if success_items else "无可用值"
        ),
    }

    skipped_breakdown = sorted(Counter(str(it.get("reason_code", "")) for it in skipped_items).items())
    failed_breakdown = sorted(Counter(str(it.get("reason_code", "")) for it in failed_items).items())

    render_rows: list[dict[str, Any]] = []
    success_rank = 0
    for it in ordered:
        status = str(it.get("status", "pending"))
        is_success = status == "success"
        if is_success:
            success_rank += 1
            disp_order = str(success_rank)
        else:
            disp_order = "-"

        nr = it.get("net_return")
        if is_success and nr is not None:
            nr_val = float(nr)
            nr_cls = "pos" if nr_val > 0 else ("neg" if nr_val < 0 else "")
        else:
            nr_cls = ""

        sec_name = str(it.get("security_name") or "").strip()
        pool_name = str(it.get("pool_name") or "").strip()
        disp_name = sec_name or pool_name or "名称未知"

        snap_id = str(it.get("snapshot_id") or "")
        snap_ts = str(it.get("snapshot_created_at") or "")
        snap_cut = str(it.get("snapshot_cutoff_date") or "")
        snap_summary = f"{snap_id} / {snap_ts} / {snap_cut}" if snap_id else "-"

        seg = str(it.get("segment") or "")
        ind = str(it.get("industry_tag") or "")
        seg_label = f"{seg}:{ind}" if (seg and ind) else (seg or ind or "-")

        src_rk = it.get("source_rank")
        smp_ord = it.get("sample_order")
        if src_rk is not None:
            pool_rank_label = f"热榜#{src_rk}"
        elif smp_ord is not None:
            pool_rank_label = f"随机#{smp_ord}"
        else:
            pool_rank_label = str(int(it.get("pool_rank") or 0))

        render_rows.append(
            {
                "display_order": disp_order,
                "code": str(it.get("code", "")),
                "display_name": disp_name,
                "pool_rank": pool_rank_label,
                "segment_label": seg_label,
                "status": status,
                "badge_kind": status if status in ("success", "skipped", "failed") else "pending",
                "reason_code": str(it.get("reason_code") or ""),
                "net_return_str": _fmt_pct(nr) if is_success else "-",
                "net_return_class": nr_cls,
                "max_drawdown_str": _fmt_pct(it.get("max_drawdown")) if is_success else "-",
                "sharpe_str": _fmt_float(it.get("sharpe_ratio")) if is_success else "-",
                "win_rate_str": _fmt_pct(it.get("win_rate")) if is_success else "-",
                "trade_count_str": str(it.get("trade_count")) if (is_success and it.get("trade_count") is not None) else "-",
                "total_fees_str": str(it.get("total_fees")) if (is_success and it.get("total_fees") is not None) else "-",
                "final_equity_str": str(it.get("final_equity")) if (is_success and it.get("final_equity") is not None) else "-",
                "snapshot_summary": snap_summary,
                "reason_detail": str(it.get("reason_detail") or ""),
            }
        )

    env = Environment(autoescape=select_autoescape(["html", "xml"]))
    template = env.from_string(BATCH_HTML_TEMPLATE)
    strategy_params_text = json.dumps(
        manifest.get("strategy_params") or {}, ensure_ascii=False, sort_keys=True
    )
    html_content = template.render(
        manifest=manifest,
        pool=pool,
        stats=stats,
        rows=render_rows,
        bias_warning=bias_warning,
        skipped_breakdown=skipped_breakdown,
        failed_breakdown=failed_breakdown,
        strategy_params_text=strategy_params_text,
        engine_version=manifest.get("engine_version", ENGINE_VERSION),
        report_version=BATCH_REPORT_VERSION,
    )

    h_out = Path(html_path)
    h_out.parent.mkdir(parents=True, exist_ok=True)
    h_tmp = h_out.with_suffix(h_out.suffix + ".tmp")
    h_tmp.write_text(html_content, encoding="utf-8", newline="\n")
    h_tmp.replace(h_out)

    c_out = Path(csv_path)
    c_out.parent.mkdir(parents=True, exist_ok=True)
    c_tmp = c_out.with_suffix(c_out.suffix + ".tmp")
    with c_tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(
            [
                "sort_rank",
                "code",
                "name",
                "pool_rank",
                "source_rank",
                "sample_order",
                "pool_source",
                "segment",
                "industry_tag",
                "status",
                "reason_code",
                "net_return",
                "max_drawdown",
                "sharpe_ratio",
                "win_rate",
                "trade_count",
                "total_fees",
                "final_equity",
                "snapshot_id",
                "snapshot_created_at",
                "snapshot_cutoff_date",
                "pool_id",
                "pool_fetched_at",
                "strategy_name",
                "engine_version",
                "reason_detail",
                "bias_warning",
            ]
        )
        s_rank = 0
        for it in ordered:
            status = str(it.get("status", "pending"))
            is_success = status == "success"
            if is_success:
                s_rank += 1
                sort_rank_val = str(s_rank)
            else:
                sort_rank_val = ""

            sec_name = str(it.get("security_name") or "").strip()
            pool_name = str(it.get("pool_name") or "").strip()
            disp_name = sec_name or pool_name or "名称未知"

            writer.writerow(
                [
                    sort_rank_val,
                    str(it.get("code", "")),
                    _safe_csv_text(disp_name),
                    str(it.get("pool_rank", "")),
                    "" if it.get("source_rank") is None else str(it.get("source_rank")),
                    "" if it.get("sample_order") is None else str(it.get("sample_order")),
                    _safe_csv_text(it.get("pool_item_source", "")),
                    _safe_csv_text(it.get("segment", "")),
                    _safe_csv_text(it.get("industry_tag", "")),
                    status,
                    str(it.get("reason_code", "")),
                    "" if (not is_success or it.get("net_return") is None) else repr(float(it["net_return"])),
                    "" if (not is_success or it.get("max_drawdown") is None) else repr(float(it["max_drawdown"])),
                    "" if (not is_success or it.get("sharpe_ratio") is None) else repr(float(it["sharpe_ratio"])),
                    "" if (not is_success or it.get("win_rate") is None) else repr(float(it["win_rate"])),
                    "" if (not is_success or it.get("trade_count") is None) else str(it["trade_count"]),
                    "" if (not is_success or it.get("total_fees") is None) else str(it["total_fees"]),
                    "" if (not is_success or it.get("final_equity") is None) else str(it["final_equity"]),
                    str(it.get("snapshot_id") or ""),
                    str(it.get("snapshot_created_at") or ""),
                    str(it.get("snapshot_cutoff_date") or ""),
                    str(pool.get("pool_id") or ""),
                    str(pool.get("fetched_finished_at") or ""),
                    str(manifest.get("strategy_name") or ""),
                    str(manifest.get("engine_version") or ENGINE_VERSION),
                    _safe_csv_text(it.get("reason_detail") or ""),
                    _safe_csv_text(bias_warning),
                ]
            )
    c_tmp.replace(c_out)
    return h_out, c_out
