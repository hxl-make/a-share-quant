"""低波动选股回测的离线 HTML 和逐股、分组 CSV。"""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence

from jinja2 import Environment

from aquant import ENGINE_VERSION
from aquant.report.batch_html import _fmt_pct, _safe_csv_text
from aquant.report.issue8_scan import SCAN_FIELDS, merge_original_scan
from aquant.report.performance_charts import (
    CHART_SCRIPT, CHART_STYLE, CHART_TEMPLATE, DISTRIBUTION_FIELDS, NAV_FIELDS, build_charts,
)

LOWVOL20_REPORT_VERSION = "0.2.4"

GROUP_LABELS = (
    ("baseline_all_comparable", "基线 ma_cross"),
    ("lowvol_selected", "入选组"),
    ("unselected_tradable_baseline", "未入选可交易组"),
    ("high_vol_excluded_baseline", "其中，波动率超阈值"),
    ("lowvol_all_comparable_with_cash", "全池含现金"),
)
REASONS = {
    "selected": "入选",
    "excluded_high_vol": "波动率超阈值",
    "excluded_st": "窗口含 ST",
    "excluded_suspended": "窗口含停牌",
    "excluded_missing_history": "历史不完整",
    "excluded_invalid_price": "价格无效",
    "excluded_non_mainboard": "超出主板范围",
    "excluded_data_failed": "选股数据缺失",
}
STATUS_LABELS = {"success": "成功", "skipped": "跳过", "failed": "失败"}

# 只作研究背景，实际计数与结论均从本次输入生成。
BIAS_NOTE = (
    "Issue #8 的热门股与科技股来自 2026-12-11 的榜单和抽样。用该名单回看 2025 年，"
    "存在前视偏差与幸存者偏差。盈利账户占比衡量各独立账户的净收益是否为正，平仓胜率按扣费后的交易笔数计算。"
)

REPORT_TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }}</title>
<style>
  :root {
    --ink:#132f46; --muted:#4c6274; --line:#d8e3e9; --teal:#006b63; --red:#9c3431;
    font-family:Inter,"Microsoft YaHei","PingFang SC",sans-serif;
    font-size:14px; line-height:1.65; color:var(--ink);
    background:#f2f6f8; font-variant-numeric:tabular-nums;
  }
  * {box-sizing:border-box}
  body {margin:0}
  main {max-width:1510px;margin:auto;padding:30px clamp(14px,3vw,48px)}
  h1,h2,h3,p,ul {margin:0}
  h1 {font-size:clamp(23px,3vw,34px);letter-spacing:.01em;line-height:1.3;margin:5px 0 12px}
  h2 {font-size:20px;line-height:1.5;margin:0 0 6px}
  h3 {font-size:15px;margin-bottom:4px}
  small,.note,footer {color:var(--muted);font-size:13px}
  p+p {margin-top:6px}
  a {color:#075878;text-underline-offset:3px}
  a:hover {text-decoration-thickness:2px}
  nav {display:flex;flex-wrap:wrap;gap:5px 20px;margin:10px 0}
  header,.card {background:white;border:1px solid var(--line);border-radius:12px;padding:clamp(14px,2vw,26px);margin-bottom:18px}
  header {border-top:5px solid var(--ink)}
  .rules {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(290px,100%),1fr));gap:16px 28px;margin:18px 0 10px}
  .rules div,.counts {font-size:13px}
  .rules div {border-top:1px solid var(--line);padding-top:12px}
  .caution {color:#624312;background:#fff7e4;padding:9px 13px;font-size:13px}
  .banner {padding:11px 15px;border-left:4px solid currentColor;margin:12px 0}
  .verdict-pass {background:#e5f6f1;color:#00574c}
  .verdict-fail {background:#fdf0ec;color:#882f2c}
  .verdict-neutral {background:#edf3f9;color:#25455e}
  .evidence {font-size:13px;margin:10px 0;overflow-wrap:anywhere}
  .counts {display:flex;flex-wrap:wrap;gap:4px 24px;margin-top:14px}
  .counts b {font-size:16px;margin-right:4px}
  details {margin:10px 0 0;font-size:12px;color:var(--muted);overflow-wrap:anywhere}
  summary {cursor:pointer;font-size:13px;width:fit-content}
  .scroll {overflow:auto;margin:14px 0 10px;max-height:75vh;border:1px solid var(--line);border-radius:7px}
  table {width:100%;font-size:13px;border-collapse:separate;border-spacing:0;line-height:1.5}
  th,td {text-align:right;padding:9px 10px;white-space:nowrap;border-bottom:1px solid var(--line)}
  th {position:sticky;top:0;z-index:1;color:white;background:#1c4059;font-weight:500}
  td {background:white}
  tr:last-child td {border-bottom:0}
  th:first-child,td:first-child {position:sticky;left:0;z-index:1}
  th:first-child {z-index:2}
  td:first-child,th:first-child,.text {text-align:left}
  td.reason {white-space:normal;min-width:260px;max-width:460px;font-size:12px;overflow-wrap:anywhere}
  td small {display:block;font-size:12px;color:var(--muted)}
  .stocks td {line-height:1.75}
  .stocks td span {display:block}
  .stocks td span+span {font-weight:600}
  .summary tbody tr:nth-child(2) td {background:#ecf7f5;font-weight:600}
  .summary tbody tr:nth-child(4) td {font-size:12px;color:var(--muted)}
  tbody tr:hover td {background:#edf4fb}
  .pos {color:var(--teal)} .neg {color:var(--red)}
  code {font-family:Consolas,monospace}
""" + CHART_STYLE + """
  {% if periods[0].scan %}
  #scan-filter[hidden] {display:none}
  #scan-filter {align-items:center;gap:8px 18px}
  #scan-filter :is(input,select) {border:1px solid #96afbf;border-radius:5px;padding:6px 10px;color:inherit;background:white;font:inherit}
  #scan-filter output {font-weight:bold;color:var(--teal)}
  .stocks tr:target {scroll-margin-top:50px}
  .stocks tr:target td {background:#fff1c8}
  {% endif %}
  @media print {
    main {padding:0}
    .scroll {max-height:none;overflow:visible;border:0}
    .card,header {padding:0;border:0}
    nav,details {display:none}
    th:first-child,td:first-child,th {position:static}
    table,td.reason,td small {font-size:8px}
    td,th {white-space:normal;padding:4px;color:#111;background:white}
    td.reason {min-width:120px}
    tr {break-inside:avoid}
    @page {size:A3 landscape;margin:10mm}
  }
</style>
</head>
<body>
<main>
<header>
  <small>{{ periods[-1].report.strategy_spec_id }} &nbsp; / &nbsp; 对照策略 ma_cross</small>
  <h1>{{ title }}</h1>
  <nav>
    {% for p in periods %}{% if p.charts %}<a href="#curves-{{ loop.index }}">{{ p.report.backtest_start[:4] }} 年{{ p.label }}曲线</a>{% endif %}{% endfor %}
  </nav>
  <div class="banner verdict-{{ periods[-1].tone }}">
    <strong>{{ periods[-1].conclusion }}</strong>
    {{ periods[-1].comparison }}
  </div>
  {% for p in periods %}
    {% if p.report.evidence_note %}<p class="evidence"><b>{{ p.label }}</b> · {{ p.report.evidence_note }}</p>{% endif %}
  {% endfor %}
  <div class="rules">
    <div>
      <h3>为什么检验低波动</h3>
      Issue #8 的 163 个亏损账户中，60 个按主要行情特征归为金叉后反复快速反转。
      按年初波动率分组，低波动组盈利账户占 60.67%，高波动组占 45.66%。
      量比和均线排列均未显示相同优势。
    </div>
    <div>
      <h3>怎样选股与交易</h3>
      {% set window = periods[-1].report.get("vol_window", 20) %}
      {% set threshold = periods[-1].report.get("vol_threshold", 0.03) %}
      开市前按上一交易日收盘数据冻结名单。沪深主板普通 A 股须连续 {{ window }} 个交易日可交易、非 ST，且收盘价与参考前收均为正有限值。
      对每日收盘价除以参考前收再减 1，求样本标准差（分母 {{ window-1 }}）。按未年化、未舍入值筛选，波动率 ≤{{ threshold|pct }} 时运行
      ma_cross。MA5 上穿 MA20 后次日开盘尝试买入，死叉或收盘较可比入场价下跌至少 8% 时，在下一个可卖开盘退出。单票仓位上限 50%。
    </div>
    <div>
      <h3>怎样判断效果</h3>
      原始分析将停牌日价格持平计算，实际筛选要求整窗可交易。年初选股曾提高入选组盈利比例，全池收益能否改善仍需独立检验。
      样本外比较入选组与未入选可交易组的盈利比例。入选组若没有领先，保留原基线。
    </div>
  </div>
  <p class="caution"><strong>前视偏差与幸存者偏差提示</strong>　{{ bias_warning }}</p>
</header>
{% for p in periods %}
<section class="card" id="summary-{{ loop.index }}">
  <h2>{{ p.heading }}</h2>
  <p class="note">{{ p.report.backtest_start }} 至 {{ p.report.backtest_end }}　·　选股截止日 {{ p.report.cutoff_date }}
    {% if p.report.source_asof %}　·　{{ "成分生效日" if p.report.pool_source == "hs300" else "股票池日期" }} {{ p.report.source_asof }}{% endif %}
    {% if p.report.initial_cash %}　·　每股独立本金 {{ p.report.initial_cash|money }} 元{% endif %}
  </p>
  {% if periods|length > 1 %}<p><strong>{{ p.conclusion }}</strong> {{ p.comparison }}</p>{% endif %}
  {% if p.origin_note %}<p class="evidence">{{ p.origin_note }}</p>{% endif %}
  <nav>
    {% if p.scan %}
    <a href="#original-scan-2025"><b>查原始 1,000 只及跳过、失败原因</b></a>
    <a href="2025_original_scan.csv">原始扫描全表 CSV</a>
    {% endif %}
    {% if periods|length > 1 %}<a href="{{ p.prefix }}comparison_report.html">打开分报告</a>{% endif %}
    <a href="#stocks-{{ loop.index }}">查看逐股原因与业绩</a>
    <a href="{{ p.prefix }}selection_list.csv">选股名单 CSV</a>
    <a href="{{ p.prefix }}per_stock_comparison.csv">逐股对照 CSV</a>
    <a href="{{ p.prefix }}group_summary.csv">分组汇总 CSV</a>
  </nav>
""" + CHART_TEMPLATE + """
  <div class="scroll" tabindex="0">
    <table class="summary">
      <thead><tr>
        <th>分组</th><th>账户数</th><th>占可比池</th><th>盈利账户</th><th>零成交</th>
        <th>净收益均值</th><th>净收益中位数</th><th>最大回撤中位数</th><th>最大回撤 P90</th><th>扣费平仓胜率</th>
      </tr></thead>
      <tbody>
        {% for g in p.groups %}
        <tr>
          <td>{{ g.group_label }}</td><td>{{ g.count }}</td><td>{{ g.coverage_ratio|pct }}</td>
          <td>{% if g.count %}{{ g.profitable_count }}/{{ g.count }}　{{ g.profitable_ratio|pct }}{% else %}无样本{% endif %}</td><td>{{ g.zero_trade_count }}</td>
          <td class="{{ g.mean_net_return|sign }}">{{ g.mean_net_return|pct }}</td>
          <td class="{{ g.median_net_return|sign }}">{{ g.median_net_return|pct }}</td>
          <td>{{ g.median_max_drawdown|pct }}</td><td>{{ g.p90_max_drawdown|pct }}</td>
          <td>{{ g.get("closed_trade_win_rate")|pct }}{% if g.closed_trade_total %} ({{ g.closed_trade_wins }}/{{ g.closed_trade_total }}){% endif %}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
  <p class="note">入选组按低波动策略执行，未入选可交易组展示照常运行基线的结果。全池含现金将未入选账户的收益和回撤计零。各股独立核算，跳过、失败和资格未知的记录单列。</p>
  {% if p.paired %}
  <p class="note">逐股净收益差（全池含现金减基线）的均值为 {{ p.paired.mean|points }}，中位数为 {{ p.paired.median|points }}。
    {{ p.paired.improved }} 只改善，{{ p.paired.worsened }} 只恶化，{{ p.paired.unchanged }} 只持平。</p>
  {% endif %}
  <div class="counts">
    <div><b>回测</b>{{ p.report.pool_total }} 只 = {{ p.success }} 成功 + {{ p.skipped }} 跳过 + {{ p.failed }} 失败</div>
    <div>pending={{ p.pending }}　running={{ p.running }}</div>
    <div><b>成功</b>{{ p.success }} 只 = {{ p.selected }} 入选可比 + {{ p.unselected }} 未入选可比 + {{ p.unknown }} 资格未知</div>
  </div>
  <p>盘前筛选　{{ p.selection_summary }}</p>
  <p>可比池入选覆盖率　{% if p.report.comparable_count %}{{ p.selected }}/{{ p.report.comparable_count }}（{{ p.report.coverage_ratio|pct }}）{% else %}无可比账户{% endif %}　·　{{ p.identity }}</p>
  <details>
    <summary>核对名单与回测状态</summary>
    <p>入选代码 SHA-256　<code>{{ p.report.selected_codes_sha256 }}</code></p>
    <p>冻结名单 ID　<code>{{ p.report.selection_id }}</code></p>
    {% if p.report.pool_id %}<p>原池 ID　<code>{{ p.report.pool_id }}</code></p>{% endif %}
    {% if p.report.baseline_reason_counts %}<p>基线　{{ p.report.baseline_reason_counts|tojson }}</p>{% endif %}
    {% if p.report.lowvol_reason_counts %}<p>低波动策略　{{ p.report.lowvol_reason_counts|tojson }}</p>{% endif %}
  </details>
</section>
{% endfor %}
{% for p in periods %}
<section class="card" id="stocks-{{ loop.index }}">
  <h2>{{ p.label }} · 逐股结果与选股原因（{{ p.stocks|length }} 只）</h2>
  <p class="note">同一只股票的上行为基线，下行为低波动策略。金额单位为元，缺失值用「—」表示。按代码或名称可用浏览器查找。</p>
  <nav><a href="#summary-{{ loop.index }}">返回分组对比</a><a href="{{ p.prefix }}per_stock_comparison.csv">下载逐股 CSV</a></nav>
  <div class="scroll" tabindex="0">
    <table class="stocks">
      <thead><tr>
        <th>代码与名称</th><th class="text">分组</th><th>20 日波动率</th>
        <th class="text">选股、排除与回测原因</th><th>策略</th><th>回测状态</th>
        <th>净收益</th><th>最大回撤</th><th>平仓胜率</th><th>成交笔数</th><th>费用</th><th>期末净值</th>
        <th>净收益差</th>
      </tr></thead>
      <tbody>
      {% for r in p.stocks %}
        <tr{% if p.scan %} id="rerun-{{ r.code }}"{% endif %}>
          <td><b>{{ r.code }}</b><small>{{ r.name }}</small></td>
          <td class="text">{{ r.group_role }}<small>{{ r.selection_label }}</small></td>
          <td>{{ r.vol20_pct or "—" }}</td>
          <td class="text reason">{{ r.reason_detail }}</td>
          <td><span>基线</span><span>低波动</span></td>
          <td><span>{{ r.baseline_status|status }}</span><span>{{ r.lowvol_status|status }}</span></td>
          {% for key, fmt in stock_fields %}
          <td>
            <span>{{ r['baseline_' ~ key]|format_value(fmt) }}</span>
            <span>{{ r['lowvol_' ~ key]|format_value(fmt) }}</span>
          </td>
          {% endfor %}
          <td class="{{ r.paired_net_return_diff|sign }}">{{ r.paired_net_return_diff|points }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
</section>
{% if p.scan %}
<section class="card" id="original-scan-2025">
  <h2>2025 年原始扫描 · 1,000 只逐股明细</h2>
  <p><strong>1,000 只 = 351 成功 + 647 跳过 + 2 失败</strong>　pending=0　running=0</p>
  <p>跳过的股票中，625 只超出主板范围，18 只触发 ST 规则，1 只在回测期内上市，3 只在期末后上市。
    万科A、鸿合科技因分红送转明细缺失而失败。跳过和失败的股票未参与低波动复跑，收益留空。</p>
  <p class="note">原池排名来自原始扫描文件。成功股仅有 Issue #8 的收益排序，另列为复跑序号。点击成功股代码可查看双策略明细。</p>
  <nav><a href="#summary-{{ loop.index }}">返回分组对比</a><a href="2025_original_scan.csv">下载 1,000 行 CSV</a></nav>
  <form id="scan-filter" class="counts" role="search" hidden>
    <label>搜索 <input type="search" placeholder="代码、名称或原因" aria-controls="scan-table"></label>
    <label>原始状态 <select aria-controls="scan-table">
      <option value="">全部</option><option value="success">成功</option>
      <option value="skipped">跳过</option><option value="failed">失败</option>
    </select></label>
    <output aria-live="polite">显示 1,000 只</output>
  </form>
  <div class="scroll" tabindex="0">
    <table id="scan-table">
      <thead><tr><th>代码与名称</th><th>分段</th><th>原池排名</th><th>复跑序号</th>
        <th>原始状态</th><th class="text">原始原因码</th><th class="text">原始跳过或失败原因</th>
        <th>基线净收益</th><th>低波动净收益</th></tr></thead>
      <tbody>
      {% for r in p.scan %}
        <tr data-status="{{ r.status }}">
          <td>{% if r.status == "success" %}<a href="#rerun-{{ r.code }}">{{ r.code }}</a>{% else %}{{ r.code }}{% endif %}<small>{{ r.name }}</small></td>
          <td>{{ "热门" if r.segment == "hot" else "科技" }}</td><td>{{ r.pool_rank or "—" }}</td>
          <td>{{ r.rerun_rank or "—" }}</td><td>{{ r.status|status }}</td>
          <td class="text">{{ r.reason_code }}</td><td class="text reason">{{ r.reason_detail or "—" }}</td>
          <td>{{ r.get("baseline_net_return")|format_value("pct") }}</td><td>{{ r.get("lowvol_net_return")|format_value("pct") }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
  <script>
    const filters = document.getElementById('scan-filter');
    const search = filters.querySelector('input');
    const state = filters.querySelector('select');
    const entries = Array.from(document.querySelectorAll('#scan-table tbody tr'));
    filters.hidden = false;
    filters.onsubmit = event => event.preventDefault();
    filters.oninput = () => {
      const query = search.value.trim().toLowerCase();
      let matches = 0;
      for (const row of entries) {
        row.hidden = (state.value && row.dataset.status !== state.value) ||
          !row.textContent.toLowerCase().includes(query);
        if (!row.hidden) matches++;
      }
      filters.querySelector('output').textContent = '显示 ' + matches.toLocaleString() + ' 只';
    };
  </script>
</section>
{% endif %}
{% endfor %}
<footer>离线研究报告　·　回测引擎 {{ engine_version }}　·　报表版本 {{ report_version }}</footer>
</main>
""" + CHART_SCRIPT + """
</body>
</html>
"""

STOCK_FIELDS = (
    ("net_return", "pct"),
    ("max_drawdown", "pct"),
    ("win_rate", "pct"),
    ("trade_count", "count"),
    ("total_fees", "money"),
    ("final_equity", "money"),
)

SELECTION_FIELDS = (
    "pool_rank", "code", "name", "segment", "selection_status", "selection_reason_code",
    "vol20", "vol20_pct", "threshold_pct", "cutoff_date", "snapshot_id", "reason_detail",
)
GROUP_FIELDS = (
    "group_key", "group_label", "count", "profitable_count", "profitable_ratio", "zero_trade_count",
    "coverage_ratio", "mean_net_return", "median_net_return", "median_max_drawdown", "p90_max_drawdown",
    "closed_trade_wins", "closed_trade_total", "closed_trade_win_rate",
    "selected_vs_unselected_profitable_ratio_diff", "selection_coverage_ratio",
)
ACCOUNT_FIELDS = (
    "status", "reason_code", "net_return", "max_drawdown", "win_rate", "trade_count",
    "closed_trade_count", "total_fees", "final_equity",
)
COMPARISON_FIELDS = (
    "pool_rank", "code", "name", "segment", "group_role", "selection_status", "selection_reason_code",
    "vol20", "vol20_pct",
    *(f"{side}_{key}" for side in ("baseline", "lowvol") for key in ACCOUNT_FIELDS),
    "paired_net_return_diff", "reason_detail", "baseline_snapshot_id", "lowvol_snapshot_id",
    "baseline_ledger_sha256", "lowvol_ledger_sha256",
)


def _format_value(value: Any, fmt: str) -> str:
    if value is None or value == "":
        return "—"
    if fmt == "money":
        return f"{float(value):,.2f}"
    if fmt == "pct":
        return _fmt_pct(value)
    return str(value)


def _points(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{100 * float(value):.2f} 个百分点"


def _sign(value: Optional[float]) -> str:
    if value is None or value == 0:
        return ""
    return "pos" if value > 0 else "neg"


def _verdict(report: dict[str, Any], label: str) -> tuple[str, str, str]:
    groups = report["groups"]
    selected = groups["lowvol_selected"]
    unselected = groups["unselected_tradable_baseline"]
    baseline = groups["baseline_all_comparable"]["mean_net_return"]
    cash = groups["lowvol_all_comparable_with_cash"]["mean_net_return"]
    if not selected["count"] or not unselected["count"]:
        return "neutral", f"{label}缺少可比的两组样本，无法判定筛选效果。", ""

    difference = selected["profitable_ratio"] - unselected["profitable_ratio"]
    comparison = (
        f"入选组盈利 {selected['profitable_count']}/{selected['count']}（{_fmt_pct(selected['profitable_ratio'])}），"
        f"未入选可交易组盈利 {unselected['profitable_count']}/{unselected['count']}（{_fmt_pct(unselected['profitable_ratio'])}），"
        f"相差 {_points(difference)}。全池含现金平均净收益 {_fmt_pct(cash)}，基线 {_fmt_pct(baseline)}。"
    )
    if difference > 0:
        return "pass", f"{label}入选组的盈利账户占比更高。", comparison
    direction = "持平" if difference == 0 else "反向"
    if label == "样本外":
        return "fail", f"样本外验证失败，两组盈利比例{direction}，保留 ma_cross 基线。", comparison
    return "fail", f"{label}两组盈利比例{direction}。", comparison


def _selection_rows(sel: dict[str, Any], cutoff: str) -> list[dict[str, Any]]:
    rows = []
    for item in sel["items"]:
        volatility = item.get("vol20")
        reason = item["reason_code"]
        rows.append({
            "pool_rank": item.get("pool_rank"),
            "code": item["code"],
            "name": item.get("name", ""),
            "segment": item.get("segment", ""),
            "selection_status": item["status"],
            "selection_reason_code": reason,
            "selection_label": REASONS.get(reason, reason),
            "vol20": volatility,
            "vol20_pct": "" if volatility is None else f"{float(volatility):.4%}",
            "threshold_pct": f"{float(sel.get('vol_threshold', 0.03)):.2%}",
            "cutoff_date": cutoff,
            "snapshot_id": item.get("snapshot_id", ""),
            "reason_detail": item.get("reason_detail", ""),
        })
    return sorted(rows, key=lambda r: (r["selection_status"] != "selected", r["code"]))


def _stock_rows(
    selections: list[dict[str, Any]],
    base_items: dict[str, dict[str, Any]],
    low_items: dict[str, dict[str, Any]],
    unresolved: set[str],
) -> list[dict[str, Any]]:
    rows = []
    for selection in selections:
        code = selection["code"]
        base = base_items[code]
        low = low_items[code]
        row = dict(selection)
        row["name"] = base.get("security_name") or base.get("pool_name") or selection["name"]
        for side, item in (("baseline", base), ("lowvol", low)):
            row[f"{side}_snapshot_id"] = item.get("snapshot_id")
            row[f"{side}_ledger_sha256"] = item.get("ledger_sha256")
            for field in ACCOUNT_FIELDS:
                valid = item["status"] == "success" or field in ("status", "reason_code")
                row[f"{side}_{field}"] = item.get(field) if valid else None

        reasons = [selection["reason_detail"]]
        row["paired_net_return_diff"] = None
        if base["status"] != "success":
            row["group_role"] = STATUS_LABELS[base["status"]]
            reasons.append(base.get("reason_detail") or base.get("reason_code"))
            if low.get("reason_detail") != base.get("reason_detail"):
                reasons.append(low.get("reason_detail"))
        elif code in unresolved:
            row["group_role"] = "资格未知"
            reasons.append("选股所需数据未核定，该账户单列并从绩效比较中排除。")
        else:
            if selection["selection_status"] == "selected":
                row["group_role"] = "入选组"
            else:
                row["group_role"] = "未入选可交易组"
                reasons.append("新策略保留现金。")
            row["paired_net_return_diff"] = float(low["net_return"]) - float(base["net_return"])
        row["reason_detail"] = " | ".join(part for part in reasons if part)
        rows.append(row)
    order = {"success": 0, "skipped": 1, "failed": 2}
    return sorted(rows, key=lambda r: (order[r["baseline_status"]], r["code"] in unresolved))


def _build_period_context(
    *,
    report_data: dict[str, Any],
    sel: dict[str, Any],
    base_items: dict[str, dict[str, Any]],
    low_items: dict[str, dict[str, Any]],
    label: str,
    prefix: str,
    curves: dict[str, list[dict]] | None = None,
) -> dict[str, Any]:
    selections = _selection_rows(sel, report_data["cutoff_date"])
    codes = {r["code"] for r in selections}
    if len(codes) != len(selections) or codes != set(base_items) or codes != set(low_items):
        raise ValueError("选股和两份回测明细必须按代码一一对应。")
    states = Counter(item["status"] for item in base_items.values())
    if set(states) - STATUS_LABELS.keys():
        raise ValueError("回测还有未完成的记录，无法生成正式报表。")
    if len(codes) != report_data["pool_total"] or any(
        base_items[c]["status"] != low_items[c]["status"] for c in codes
    ):
        raise ValueError("报表总池计数或两批终态不一致。")
    unresolved = {
        r["code"] for r in selections
        if r["selection_reason_code"] == "excluded_data_failed" and base_items[r["code"]]["status"] == "success"
    }
    unresolved.update(report_data.get("selection_unresolved_codes", []))
    comparable = report_data["comparable_count"]
    groups = report_data["groups"]
    selected = groups["lowvol_selected"]["count"]
    unselected = groups["unselected_tradable_baseline"]["count"]
    if selected + unselected != comparable or comparable + len(unresolved) != states["success"]:
        raise ValueError("入选、未入选及资格未知的账户总数与成功数不一致。")

    group_rows = []
    for key, name in GROUP_LABELS:
        row = dict(groups[key])
        row["group_key"] = key
        row["group_label"] = name
        row["coverage_ratio"] = row["count"] / comparable if comparable else None
        row["selection_coverage_ratio"] = report_data["coverage_ratio"]
        row["selected_vs_unselected_profitable_ratio_diff"] = report_data["selected_vs_unselected_profitable_ratio_diff"]
        group_rows.append(row)

    reason_counts = Counter(r["selection_reason_code"] for r in selections)
    summary = "，".join(
        f"{REASONS.get(reason, reason)} {reason_counts[reason]} 只"
        for reason in sorted(reason_counts, key=lambda name: (name != "selected", name))
    )
    verified = report_data.get("selected_identity_verified")
    if not selected:
        identity = "无入选可比样本"
    elif verified is None:
        identity = "未核验逐笔成交与每日净值"
    elif verified:
        identity = f"{selected} 只入选股的逐笔成交与每日净值一致"
    else:
        identity = "逐笔成交与每日净值核验失败"

    year = str(report_data["backtest_start"])[:4]
    source = report_data.get("pool_source") or sel.get("pool_source")
    pool = {"hs300": "沪深 300", "issue8_351": "Issue #8 成功子池"}.get(source, source)
    heading = f"{year} 年{label} · {len(codes)} 只"
    if pool:
        heading += f" · {pool}"
    origin = report_data.get("pool_origin_note")
    if not origin and source == "issue8_351":
        origin = (
            "Issue #8 原始 1,000 只扫描汇总为 351 只成功、647 只跳过（625 只非主板、18 只 ST、4 只上市时间不符）、"
            "2 只因数据问题失败（000002.SZ 万科A、002955.SZ 鸿合科技）。本次复核使用其中 351 只成功股。"
            "本次输出未附原始扫描明细。"
        )
    tone, conclusion, comparison = _verdict(report_data, label)
    return {
        "report": report_data,
        "label": label,
        "heading": heading,
        "pool": pool,
        "prefix": prefix,
        "origin_note": origin,
        "tone": tone,
        "conclusion": conclusion,
        "comparison": comparison,
        "identity": identity,
        "groups": group_rows,
        "curves": curves,
        "charts": build_charts(curves, groups),
        "selections": selections,
        "selection_summary": summary,
        "stocks": _stock_rows(selections, base_items, low_items, unresolved),
        "paired": report_data.get("paired_return_diff_all_cash_minus_baseline"),
        "success": states["success"],
        "skipped": states["skipped"],
        "failed": states["failed"],
        "pending": states["pending"],
        "running": states["running"],
        "selected": selected,
        "unselected": unselected,
        "unknown": len(unresolved),
    }


def _write_html(path: Path, title: str, periods: list[dict[str, Any]], warning: str) -> None:
    env = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters.update(
        pct=_fmt_pct,
        points=_points,
        sign=_sign,
        money=lambda value: _format_value(value, "money"),
        status=lambda value: STATUS_LABELS.get(value, value),
        format_value=_format_value,
    )
    html = env.from_string(REPORT_TEMPLATE).render(
        title=title,
        periods=periods,
        bias_warning=warning,
        stock_fields=STOCK_FIELDS,
        engine_version=ENGINE_VERSION,
        report_version=LOWVOL20_REPORT_VERSION,
    )
    tmp = path.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _write_csv(path: Path, headers: Sequence[str], rows: list[dict[str, Any]]) -> None:
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(headers)
        for row in rows:
            values = [row.get(header) for header in headers]
            writer.writerow([_safe_csv_text(v) if isinstance(v, str) else v for v in values])
    tmp.replace(path)


def _write_period(out_dir: Path, ctx: dict[str, Any], title: str, warning: str) -> dict[str, str]:
    prefix = ctx["prefix"]
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / f"{prefix}comparison_report.html"
    groups_path = out_dir / f"{prefix}group_summary.csv"
    selection_path = out_dir / f"{prefix}selection_list.csv"
    stocks_path = out_dir / f"{prefix}per_stock_comparison.csv"
    _write_csv(groups_path, GROUP_FIELDS, ctx["groups"])
    _write_csv(selection_path, SELECTION_FIELDS, ctx["selections"])
    _write_csv(stocks_path, COMPARISON_FIELDS, ctx["stocks"])
    _write_html(html_path, title, [ctx], warning)
    paths = {
        "comparison_html": str(html_path),
        "group_summary_csv": str(groups_path),
        "selection_list_csv": str(selection_path),
        "per_stock_comparison_csv": str(stocks_path),
    }
    if ctx.get("scan"):
        scan_path = out_dir / "2025_original_scan.csv"
        fields = (*SCAN_FIELDS, "rerun_rank", "rerun_reason_detail",
                  *(field for field in COMPARISON_FIELDS if field not in SCAN_FIELDS))
        _write_csv(scan_path, fields, ctx["scan"])
        paths["original_scan_csv"] = str(scan_path)
    if ctx["charts"]:
        for key, filename, fields in (
            ("nav", "portfolio_nav", NAV_FIELDS),
            ("distribution", "return_distribution", DISTRIBUTION_FIELDS),
        ):
            path = out_dir / f"{prefix}{filename}.csv"
            _write_csv(path, fields, ctx["curves"][key])
            paths[f"{filename}_csv"] = str(path)
    return paths


def write_lowvol20_period_reports(
    *,
    output_dir: str | Path,
    report_data: dict[str, Any],
    sel: dict[str, Any],
    base_items: dict[str, dict[str, Any]],
    low_items: dict[str, dict[str, Any]],
    title: Optional[str] = None,
    bias_warning: Optional[str] = None,
    verdict_text: Optional[str] = None,
    verdict_is_fail: Optional[bool] = None,
    pool_origin_note: str = "",
    file_prefix: str = "",
    curves: dict[str, list[dict]] | None = None,
) -> dict[str, str]:
    """为单次对比输出离线 HTML、逐股和分组 CSV 及曲线数据。"""
    ctx = _build_period_context(
        report_data=report_data,
        sel=sel,
        base_items=base_items,
        low_items=low_items,
        label="本期",
        curves=curves,
        prefix=f"{file_prefix}_" if file_prefix else "",
    )
    if pool_origin_note:
        ctx["origin_note"] = pool_origin_note
    if verdict_text:
        ctx["conclusion"] = verdict_text
    if verdict_is_fail is not None:
        ctx["tone"] = "fail" if verdict_is_fail else "pass"
    return _write_period(
        Path(output_dir).resolve(), ctx, title or "低波动选股回测对照", bias_warning or BIAS_NOTE
    )


def write_combined_lowvol20_deliverable(
    *,
    output_dir: str | Path,
    in_sample_2025: dict[str, Any],
    out_sample_2026: dict[str, Any],
    original_scan_2025: str | Path | None = None,
) -> dict[str, Any]:
    """复用单期报告的上下文，使样本内、样本外的表格、名单和结论与总览一致。"""
    out_dir = Path(output_dir).resolve()
    sample = _build_period_context(**in_sample_2025, label="样本内", prefix="2025_")
    validation = _build_period_context(**out_sample_2026, label="样本外", prefix="2026_hs300_")
    if original_scan_2025 is not None:
        if (sample["report"].get("pool_source") != "issue8_351"
                or str(sample["report"]["backtest_start"]) != "2025-01-01"
                or str(sample["report"]["backtest_end"]) != "2025-12-31"):
            raise ValueError("原始扫描明细仅适用于 Issue #8 的 2025 全年成功子池。")
        sample["scan"] = merge_original_scan(original_scan_2025, sample["stocks"])
        sample["origin_note"] = (
            "原始扫描 1,000 只 = 351 成功 + 647 跳过 + 2 失败。下方绩效仅统计成功复跑的 351 只。"
            "原始扫描全表可按代码、名称、状态或原因检索。"
        )
    warning = BIAS_NOTE
    if sample["report"].get("pool_source") == "issue8_351":
        warning += " 样本内仅复核 Issue #8 原始 1,000 只股票中成功的 351 只。样本外按独立冻结的股票池统计。"
    results = {
        "2025": _write_period(out_dir, sample, "低波动选股 · 样本内复现", BIAS_NOTE),
        "2026_hs300": _write_period(out_dir, validation, "低波动选股 · 样本外验证", warning),
    }
    index_path = out_dir / "index.html"
    _write_html(index_path, "低波动选股 · 回测对照与样本外验证", [sample, validation], BIAS_NOTE)
    return {"index_html": str(index_path), **results}
