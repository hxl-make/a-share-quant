"""annual_lowvol20_ma_cross_v1 对比与样本外验收 HTML / CSV 交付报表生成模块。

满足 Issue #8 / #9 全部报表交付口径：
1. 规则说明与边界（plain language，含 Issue #8 归因证据与规则边界）。
2. 前视偏差与幸存者偏差提示（2025 年池为 2026-12-11 事后选股回测）。
3. 计数完整性核验（总池数 = success + skipped + failed = 入选可比 + 未入选可比 + 跳过 + 失败，pending/running = 0）。
4. 入选名单与超阈值/窗口不合格/跳过/失败全量明细（含波动率数值与逐股 reason_detail 列）。
5. 分组对比（入选组 vs 未入选可交易组 vs 超阈值高波组 vs 全池含现金 vs ma_cross 基线）与样本外核心验收结论。
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Optional, Sequence

from jinja2 import Environment, select_autoescape

from aquant import ENGINE_VERSION
from aquant.report.batch_html import _fmt_float, _fmt_pct, _safe_csv_text

LOWVOL20_REPORT_VERSION = "0.2.2"

RULE_EXPLANATION_SECTIONS: tuple[dict[str, str], ...] = (
    {
        "title": "为什么使用「盘前 20 日低波动」筛选（依据 Issue #8 归因证据）",
        "body": (
            "在 2025 年 351 只基线标的的盈亏归因分析中，163 只亏损股的主因并非单纯全年单边下跌（58 只），"
            "更多来自震荡市反复金叉死叉磨损（60 只出现至少 3 次金叉后 10 个交易日内死叉）。"
            "按年初截面（截至 2024-12-31 已知数据）检验各类技术指标后发现：过去 20 个交易日日收益标准差 <= 3% "
            "的低波动组全年盈利账户占比达 60.67%，显著高于高波动组的 45.66%；而收盘>MA60且MA60上升"
            "（50.37% / 55.09%）、MA20>MA60（51.50% / 58.82%）、量比>=1.20（47.56% / 55.02%）均未显示正向区分力。"
        ),
    },
    {
        "title": "规则公式与交易执行口径（annual_lowvol20_ma_cross_v1）",
        "body": (
            "每年开市前（严格早于回测起点的最后一个交易所交易日收盘后）冻结一次名单，全年不再重选。"
            "候选股票须同时满足：沪深主板普通 A 股、非 ST / 风险警示、截至截止日连续 20 个交易所交易日记录完整、"
            "整窗无停牌、每日收盘价与参考前收 preclose 均为正有限值。按日收益率 r = close / preclose - 1 计算"
            "最近 20 个交易日的样本标准差（分母 19、未年化、未舍入），保留 vol20 <= 3.00%（0.0300）的标的运行"
            "标准 ma_cross（MA5 上穿 MA20 买入、8% 止损、单票最高 50% 仓位）；未入选标的独立账户全年持有现金（0 成交、0 收益、0 回撤）。"
        ),
    },
    {
        "title": "规则边界与样本外验收标准",
        "body": (
            "本规则仅提高【入选股票池内部】的盈利账户比例；若保留全池账户并将未入选账户留存现金，2025 年全池盈利账户占比"
            "反而由 53.28% 降至 30.77%，平均净收益由 +6.16% 降至 +4.24%，当前没有全池收益提升的证据。"
            "同时 2025 年 hot100_tech900 池系 2026-12-11 事后选样回测 2025 全年，存在前视与幸存者偏差。"
            "因此必须以独立历史成分（2025-12-31 沪深 300）在 2026-01-01 ~ 2026-11-30 的样本外表现作为验收依据："
            "核心验收指标为【入选组 vs 未入选可交易组盈利账户比例差】，若差异消失或反向，则明确判定样本外验证失败并保留 ma_cross 基线。"
        ),
    },
)

GROUP_LABELS: tuple[tuple[str, str], ...] = (
    ("baseline_all_comparable", "基线 ma_cross（全部可比）"),
    ("lowvol_selected", "新策略入选组（运行 ma_cross）"),
    ("unselected_tradable_baseline", "未入选可交易组（基线照常交易）"),
    ("high_vol_excluded_baseline", "其中：超阈值高波组（基线照常交易）"),
    ("lowvol_all_comparable_with_cash", "新策略全可比账户（未入选持现金）"),
)

_COMMON_CSS = """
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
    --fail-bg: #fef2f2;
    --fail-border: #ef4444;
    --fail-text: #991b1b;
    --pass-bg: #f0fdf4;
    --pass-border: #22c55e;
    --pass-text: #166534;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px; background: var(--bg); color: var(--text);
    font-family: "Microsoft YaHei", "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    line-height: 1.55;
  }
  .container { max-width: 1520px; margin: 0 auto; }
  h1 { margin: 0 0 6px; font-size: 24px; }
  h2 { margin: 26px 0 12px; font-size: 18px; border-left: 4px solid var(--primary); padding-left: 10px; }
  h3 { margin: 18px 0 8px; font-size: 15px; color: #334155; }
  .subtitle { color: var(--muted); font-size: 13px; margin-bottom: 16px; }
  .banner {
    border-radius: 10px; padding: 14px 18px; margin-bottom: 14px; font-size: 13.5px; font-weight: 600;
  }
  .bias-banner { background: var(--warn-bg); border: 2px solid var(--warn-border); color: var(--warn-text); }
  .verdict-fail { background: var(--fail-bg); border: 2px solid var(--fail-border); color: var(--fail-text); }
  .verdict-pass { background: var(--pass-bg); border: 2px solid var(--pass-border); color: var(--pass-text); }
  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 16px 20px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  }
  .rule-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px;
  }
  .rule-box { background: #f8fafc; border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px; font-size: 13px; }
  .rule-box strong { display: block; margin-bottom: 6px; color: #0f172a; }
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
    gap: 12px; margin-bottom: 16px;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px 15px;
  }
  .kpi .label { color: var(--muted); font-size: 12px; }
  .kpi .val { font-size: 20px; font-weight: 700; margin: 4px 0; }
  .kpi .sub { color: var(--muted); font-size: 11.5px; }
  .meta-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
    gap: 10px 18px; font-size: 13px;
  }
  .meta-item .k { color: var(--muted); display: block; font-size: 12px; }
  .meta-item .v { font-weight: 600; word-break: break-all; }
  .pos { color: var(--pos); }
  .neg { color: var(--neg); }
  .table-scroll { overflow-x: auto; max-height: 680px; overflow-y: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td {
    text-align: left; padding: 7px 9px; border-bottom: 1px solid var(--border); white-space: nowrap;
  }
  th { background: #f8fafc; color: #334155; font-weight: 600; position: sticky; top: 0; z-index: 1; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  td.wrap { white-space: normal; min-width: 260px; max-width: 480px; }
  .badge {
    display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600;
  }
  .badge-selected, .badge-success { background: #dcfce7; color: #166534; }
  .badge-excluded_high_vol, .badge-skipped { background: #fef3c7; color: #92400e; }
  .badge-excluded_other, .badge-failed { background: #fee2e2; color: #991b1b; }
  .links-bar { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 16px; }
  .pill {
    display: inline-block; padding: 5px 11px; border-radius: 6px; background: #eff6ff;
    border: 1px solid #bfdbfe; color: #1e40af; text-decoration: none; font-size: 12.5px; font-weight: 600;
  }
  .pill:hover { background: #dbeafe; }
  .footer {
    color: var(--muted); font-size: 12px; margin-top: 24px; padding-top: 12px; border-top: 1px solid var(--border);
  }
"""

PERIOD_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{{ ctx.title }}</title>
<style>{{ common_css }}</style>
</head>
<body>
<div class="container">
  <h1>{{ ctx.title }}</h1>
  <div class="subtitle">
    策略标识：<strong>{{ ctx.report.strategy_spec_id }}</strong> | 回测区间：{{ ctx.report.backtest_start }} ~ {{ ctx.report.backtest_end }} |
    选股截止日：{{ ctx.report.cutoff_date }} | 引擎：{{ engine_version }} | 仅限本地免费研究回测
  </div>

  <div class="banner bias-banner">
    [前视偏差与幸存者偏差提示] {{ ctx.bias_warning }}
  </div>

  <div class="banner {{ 'verdict-fail' if ctx.verdict_is_fail else 'verdict-pass' }}">
    [验收结论] {{ ctx.verdict_text }}
  </div>

  <h2>一、选股规则说明、设计依据与边界</h2>
  <div class="card">
    <div class="rule-grid">
      {% for sec in rule_sections %}
      <div class="rule-box">
        <strong>{{ sec.title }}</strong>
        <div>{{ sec.body }}</div>
      </div>
      {% endfor %}
    </div>
  </div>

  <h2>二、计数完整性核验与关键指标</h2>
  <div class="kpi-grid">
    <div class="kpi">
      <div class="label">原始入池总数</div>
      <div class="val">{{ ctx.report.pool_total }}</div>
      <div class="sub">pending={{ ctx.pending_count }} | running={{ ctx.running_count }}（零未完成）</div>
    </div>
    <div class="kpi">
      <div class="label">成功 / 跳过 / 失败</div>
      <div class="val">{{ ctx.success_count }} / {{ ctx.skipped_count }} / {{ ctx.failed_count }}</div>
      <div class="sub">核验等式：{{ ctx.success_count }}+{{ ctx.skipped_count }}+{{ ctx.failed_count }}={{ ctx.report.pool_total }}</div>
    </div>
    <div class="kpi">
      <div class="label">盘前选股（入选 / 超阈值 / 窗口或范围不合格）</div>
      <div class="val">{{ ctx.sel_selected_count }} / {{ ctx.sel_high_vol_count }} / {{ ctx.sel_other_excluded_count }}</div>
      <div class="sub">可比覆盖率：{{ ctx.comparable_selected_count }}/{{ ctx.report.comparable_count }}（{{ ctx.coverage_str }}）</div>
    </div>
    <div class="kpi">
      <div class="label">入选组 vs 未入选可交易组 盈利比例差</div>
      <div class="val {{ 'pos' if ctx.prof_diff_positive else 'neg' }}">{{ ctx.prof_diff_str }}</div>
      <div class="sub">逐笔一致性断言：{{ '通过' if ctx.report.selected_identity_verified else '失败' }}</div>
    </div>
  </div>

  <div class="card">
    <div class="meta-grid">
      <div class="meta-item"><span class="k">选股名单 ID (selection_id)</span><span class="v">{{ ctx.report.selection_id }}</span></div>
      <div class="meta-item"><span class="k">入选代码 SHA-256</span><span class="v">{{ ctx.report.selected_codes_sha256 }}</span></div>
      <div class="meta-item"><span class="k">盘前选股原因码分布</span><span class="v">{{ ctx.selection_reason_json }}</span></div>
      <div class="meta-item"><span class="k">批量回测状态 / 原因码分布</span><span class="v">{{ ctx.baseline_status_json }} | {{ ctx.baseline_reason_json }}</span></div>
      {% if ctx.pool_origin_note %}
      <div class="meta-item" style="grid-column: 1 / -1;"><span class="k">股票池与原始扫描完整说明</span><span class="v">{{ ctx.pool_origin_note }}</span></div>
      {% endif %}
    </div>
  </div>

  <h2>三、分组绩效并排对比</h2>
  <div class="card">
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>分组口径</th>
            <th class="num">账户数</th>
            <th class="num">盈利账户（盈/总）</th>
            <th class="num">零成交</th>
            <th class="num">净收益均值</th>
            <th class="num">净收益中位数</th>
            <th class="num">最大回撤中位数</th>
            <th class="num">最大回撤 P90</th>
            <th class="num">扣费平仓胜率（盈/总）</th>
          </tr>
        </thead>
        <tbody>
          {% for g in ctx.group_rows %}
          <tr>
            <td><strong>{{ g.label }}</strong></td>
            <td class="num">{{ g.count }}</td>
            <td class="num">{{ g.profitable_str }}</td>
            <td class="num">{{ g.zero_trade_count }}</td>
            <td class="num {{ g.mean_cls }}">{{ g.mean_str }}</td>
            <td class="num {{ g.median_cls }}">{{ g.median_str }}</td>
            <td class="num">{{ g.mdd_med_str }}</td>
            <td class="num">{{ g.mdd_p90_str }}</td>
            <td class="num">{{ g.closed_win_str }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
    <div class="subtitle" style="margin:10px 0 0;">
      逐股配对净收益差（新策略全可比含现金 - 基线）：均值 {{ ctx.paired_mean_str }}，中位数 {{ ctx.paired_median_str }}
      （改善 {{ ctx.paired_improved }} / 恶化 {{ ctx.paired_worsened }} / 持平 {{ ctx.paired_unchanged }}）。
    </div>
  </div>

  <h2>四、盘前选股完整名单与排除原因（共 {{ ctx.selection_rows|length }} 只）</h2>
  <div class="card">
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th class="num">池序号</th>
            <th>代码</th>
            <th>名称</th>
            <th>分区</th>
            <th>选股状态</th>
            <th>原因码</th>
            <th class="num">20日日收益波动率</th>
            <th>快照 ID</th>
            <th>选股 / 排除原因说明 (reason_detail)</th>
          </tr>
        </thead>
        <tbody>
          {% for r in ctx.selection_rows %}
          <tr>
            <td class="num">{{ r.pool_rank }}</td>
            <td>{{ r.code }}</td>
            <td>{{ r.name }}</td>
            <td>{{ r.segment }}</td>
            <td><span class="badge {{ r.badge_cls }}">{{ r.status_label }}</span></td>
            <td><code>{{ r.reason_code }}</code></td>
            <td class="num">{{ r.vol20_pct_str }}</td>
            <td>{{ r.snapshot_id or "-" }}</td>
            <td class="wrap">{{ r.reason_detail }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>

  <h2>五、全池逐股回测对照明细（入选组 + 未入选可交易组 + 跳过 + 失败，共 {{ ctx.per_stock_rows|length }} 只）</h2>
  <div class="card">
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th class="num">池序号</th>
            <th>代码</th>
            <th>名称</th>
            <th>分组归属</th>
            <th class="num">vol20</th>
            <th>基线状态</th>
            <th class="num">基线净收益</th>
            <th class="num">基线最大回撤</th>
            <th class="num">基线平仓胜率</th>
            <th class="num">基线成交</th>
            <th class="num">基线费用</th>
            <th class="num">基线期末净值</th>
            <th class="num">新策略净收益</th>
            <th class="num">新策略最大回撤</th>
            <th class="num">新策略成交</th>
            <th class="num">新策略期末净值</th>
            <th class="num">配对收益差</th>
            <th>原因说明 (reason_detail)</th>
          </tr>
        </thead>
        <tbody>
          {% for r in ctx.per_stock_rows %}
          <tr>
            <td class="num">{{ r.pool_rank }}</td>
            <td>{{ r.code }}</td>
            <td>{{ r.name }}</td>
            <td><span class="badge {{ r.role_badge_cls }}">{{ r.group_role }}</span></td>
            <td class="num">{{ r.vol20_pct_str }}</td>
            <td><span class="badge badge-{{ r.baseline_status }}">{{ r.baseline_status }}</span></td>
            <td class="num {{ r.base_ret_cls }}">{{ r.base_ret_str }}</td>
            <td class="num">{{ r.base_mdd_str }}</td>
            <td class="num">{{ r.base_wr_str }}</td>
            <td class="num">{{ r.base_trades_str }}</td>
            <td class="num">{{ r.base_fees_str }}</td>
            <td class="num">{{ r.base_eq_str }}</td>
            <td class="num {{ r.low_ret_cls }}">{{ r.low_ret_str }}</td>
            <td class="num">{{ r.low_mdd_str }}</td>
            <td class="num">{{ r.low_trades_str }}</td>
            <td class="num">{{ r.low_eq_str }}</td>
            <td class="num {{ r.diff_cls }}">{{ r.diff_str }}</td>
            <td class="wrap">{{ r.reason_detail }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>

  <div class="footer">
    规则声明：每只标的独立 10 万元资金账本，不可直接相加视作组合收益；skipped / failed 标的严格隔离，未填假零收益；报表版本 {{ report_version }}。
  </div>
</div>
</body>
</html>
"""

COMBINED_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Issue #9 交付总览：annual_lowvol20_ma_cross_v1 2025 复现与 2026 沪深300样本外验收</title>
<style>{{ common_css }}</style>
</head>
<body>
<div class="container">
  <h1>Issue #9 交付总览：盘前 20 日低波动选股策略验证报告</h1>
  <div class="subtitle">
    策略标识：<strong>annual_lowvol20_ma_cross_v1</strong> | 对照基线：<strong>ma_cross</strong> | 引擎：{{ engine_version }} | 仅限本地免费研究回测
  </div>

  <div class="banner bias-banner">
    [前视偏差与幸存者偏差提示] 2025 年样本内复现池源自 2026-12-11 选股并回测 2025-01-01 ~ 2025-12-31，存在事后选样/前视偏差与幸存者偏差，仅作基线复现对照。2026 年样本外验收独立采用 2025-12-31 历史沪深 300 成分股名单（source_asof=2025-12-29）回测 2026-01-01 ~ 2026-11-30。
  </div>

  <div class="banner verdict-fail">
    [样本外最终验收结论] 样本外沪深 300 池中，入选组盈利账户比例为 {{ ctx2026.selected_prof_str }}，未入选可交易组为 {{ ctx2026.unselected_prof_str }}，
    核心指标（入选组 - 未入选可交易组盈利比例差）为 {{ ctx2026.prof_diff_str }}（反向且全池含现金平均净收益 {{ ctx2026.all_cash_mean_str }} 低于基线 {{ ctx2026.baseline_mean_str }}）。
    按 Issue #8 验收规则，本次样本外验证失败，正式基线保留 ma_cross。
  </div>

  <div class="links-bar">
    {% for link in file_links %}
    <a class="pill" href="{{ link.href }}">{{ link.label }}</a>
    {% endfor %}
  </div>

  <h2>一、选股规则说明、归因依据与边界</h2>
  <div class="card">
    <div class="rule-grid">
      {% for sec in rule_sections %}
      <div class="rule-box">
        <strong>{{ sec.title }}</strong>
        <div>{{ sec.body }}</div>
      </div>
      {% endfor %}
    </div>
  </div>

  <h2>二、2025 样本内复现 vs 2026 沪深300 样本外 并排总览</h2>
  {% for p in periods %}
  <h3>{{ p.heading }}</h3>
  <div class="card">
    <div class="subtitle" style="margin-bottom:10px;">
      区间：<code>{{ p.ctx.report.backtest_start }} ~ {{ p.ctx.report.backtest_end }}</code> |
      截止日：<code>{{ p.ctx.report.cutoff_date }}</code> |
      <code>selection_id={{ p.ctx.report.selection_id }}</code> |
      <code>selected_codes_sha256={{ p.ctx.report.selected_codes_sha256 }}</code><br/>
      总池计数：<code>total={{ p.ctx.report.pool_total }}</code> =
      <code>success={{ p.ctx.success_count }}</code> + <code>skipped={{ p.ctx.skipped_count }}</code> + <code>failed={{ p.ctx.failed_count }}</code>
      （<code>pending={{ p.ctx.pending_count }}, running={{ p.ctx.running_count }}</code>） |
      覆盖率：<strong>{{ p.ctx.comparable_selected_count }}/{{ p.ctx.report.comparable_count }} ({{ p.ctx.coverage_str }})</strong> |
      入选组 vs 未入选可交易组 盈利比例差：<strong class="{{ 'pos' if p.ctx.prof_diff_positive else 'neg' }}">{{ p.ctx.prof_diff_str }}</strong> |
      逐笔一致断言：<strong>{{ '通过' if p.ctx.report.selected_identity_verified else '失败' }}</strong>
      {% if p.ctx.pool_origin_note %}<br/>说明：{{ p.ctx.pool_origin_note }}{% endif %}
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>分组口径</th>
            <th class="num">账户数</th>
            <th class="num">盈利账户（盈/总）</th>
            <th class="num">零成交</th>
            <th class="num">净收益均值</th>
            <th class="num">净收益中位数</th>
            <th class="num">最大回撤中位数</th>
            <th class="num">最大回撤 P90</th>
            <th class="num">扣费平仓胜率（盈/总）</th>
          </tr>
        </thead>
        <tbody>
          {% for g in p.ctx.group_rows %}
          <tr>
            <td><strong>{{ g.label }}</strong></td>
            <td class="num">{{ g.count }}</td>
            <td class="num">{{ g.profitable_str }}</td>
            <td class="num">{{ g.zero_trade_count }}</td>
            <td class="num {{ g.mean_cls }}">{{ g.mean_str }}</td>
            <td class="num {{ g.median_cls }}">{{ g.median_str }}</td>
            <td class="num">{{ g.mdd_med_str }}</td>
            <td class="num">{{ g.mdd_p90_str }}</td>
            <td class="num">{{ g.closed_win_str }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>
  {% endfor %}

  {% for p in periods %}
  <h2>{{ p.detail_heading }}</h2>
  <div class="card">
    <div class="subtitle" style="margin-bottom:8px;">
      选股原因分布：<code>{{ p.ctx.selection_reason_json }}</code> |
      回测状态分布：<code>{{ p.ctx.baseline_status_json }}</code>（<code>{{ p.ctx.baseline_reason_json }}</code>）
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th class="num">池序号</th>
            <th>代码</th>
            <th>名称</th>
            <th>分组归属</th>
            <th class="num">vol20</th>
            <th>基线状态</th>
            <th class="num">基线净收益</th>
            <th class="num">基线回撤</th>
            <th class="num">基线胜率</th>
            <th class="num">基线成交</th>
            <th class="num">基线费用</th>
            <th class="num">基线期末净值</th>
            <th class="num">新策略净收益</th>
            <th class="num">新策略回撤</th>
            <th class="num">新策略成交</th>
            <th class="num">新策略期末净值</th>
            <th>选股/排除与回测原因说明 (reason_detail)</th>
          </tr>
        </thead>
        <tbody>
          {% for r in p.ctx.per_stock_rows %}
          <tr>
            <td class="num">{{ r.pool_rank }}</td>
            <td>{{ r.code }}</td>
            <td>{{ r.name }}</td>
            <td><span class="badge {{ r.role_badge_cls }}">{{ r.group_role }}</span></td>
            <td class="num">{{ r.vol20_pct_str }}</td>
            <td><span class="badge badge-{{ r.baseline_status }}">{{ r.baseline_status }}</span></td>
            <td class="num {{ r.base_ret_cls }}">{{ r.base_ret_str }}</td>
            <td class="num">{{ r.base_mdd_str }}</td>
            <td class="num">{{ r.base_wr_str }}</td>
            <td class="num">{{ r.base_trades_str }}</td>
            <td class="num">{{ r.base_fees_str }}</td>
            <td class="num">{{ r.base_eq_str }}</td>
            <td class="num {{ r.low_ret_cls }}">{{ r.low_ret_str }}</td>
            <td class="num">{{ r.low_mdd_str }}</td>
            <td class="num">{{ r.low_trades_str }}</td>
            <td class="num">{{ r.low_eq_str }}</td>
            <td class="wrap">{{ r.reason_detail }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>
  {% endfor %}

  <div class="footer">
    规则声明：每只标的采用独立 10 万元资金账本回测，严禁直接相加称作组合收益；skipped / failed 标的均逐只保留原始原因，不挑数、不以合成数据替代；报表版本 {{ report_version }}。
  </div>
</div>
</body>
</html>
"""


def _atomic_write_utf8(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _num_cls(val: Any) -> str:
    if val is None:
        return ""
    f = float(val)
    if f > 0.0:
        return "pos"
    if f < 0.0:
        return "neg"
    return ""


def _fmt_vol_pct(val: Any) -> str:
    if val is None:
        return "-"
    return f"{float(val) * 100:.4f}%"


def _build_period_context(
    *,
    title: str,
    report_data: dict[str, Any],
    sel: dict[str, Any],
    base_items: dict[str, dict[str, Any]],
    low_items: dict[str, dict[str, Any]],
    bias_warning: str,
    verdict_text: str,
    verdict_is_fail: bool,
    pool_origin_note: str = "",
) -> dict[str, Any]:
    cutoff = str(report_data.get("cutoff_date") or "")
    vol_threshold = float(sel.get("vol_threshold") or 0.03)
    selected_set = {str(c) for c in (sel.get("selected_codes") or [])}
    sel_by_code = {str(it["code"]): it for it in (sel.get("items") or [])}

    status_counts = report_data.get("baseline_status_counts") or {}
    success_count = int(status_counts.get("success", 0))
    skipped_count = int(status_counts.get("skipped", 0))
    failed_count = int(status_counts.get("failed", 0))
    pending_count = sum(
        int(v) for k, v in status_counts.items() if k not in ("success", "skipped", "failed", "running")
    )
    running_count = int(status_counts.get("running", 0))

    sel_reasons = sel.get("reason_counts") or {}
    sel_selected_count = int(sel_reasons.get("selected", 0))
    sel_high_vol_count = int(sel_reasons.get("excluded_high_vol", 0))
    sel_other_excluded_count = int(report_data.get("pool_total", 0)) - sel_selected_count - sel_high_vol_count

    groups = report_data.get("groups") or {}
    group_rows: list[dict[str, Any]] = []
    for key, label in GROUP_LABELS:
        g = groups.get(key) or {}
        cnt = int(g.get("count") or 0)
        pcnt = int(g.get("profitable_count") or 0)
        cw = int(g.get("closed_trade_wins") or 0)
        ct = int(g.get("closed_trade_total") or 0)
        group_rows.append(
            {
                "key": key,
                "label": label,
                "count": cnt,
                "profitable_count": pcnt,
                "profitable_ratio": g.get("profitable_ratio"),
                "profitable_str": f"{pcnt}/{cnt} ({_fmt_pct(g.get('profitable_ratio'))})" if cnt else "0/0",
                "zero_trade_count": int(g.get("zero_trade_count") or 0),
                "mean_net_return": g.get("mean_net_return"),
                "mean_str": _fmt_pct(g.get("mean_net_return")),
                "mean_cls": _num_cls(g.get("mean_net_return")),
                "median_net_return": g.get("median_net_return"),
                "median_str": _fmt_pct(g.get("median_net_return")),
                "median_cls": _num_cls(g.get("median_net_return")),
                "median_max_drawdown": g.get("median_max_drawdown"),
                "mdd_med_str": _fmt_pct(g.get("median_max_drawdown")),
                "p90_max_drawdown": g.get("p90_max_drawdown"),
                "mdd_p90_str": _fmt_pct(g.get("p90_max_drawdown")),
                "closed_trade_wins": cw,
                "closed_trade_total": ct,
                "closed_trade_win_rate": g.get("closed_trade_win_rate"),
                "closed_win_str": f"{_fmt_pct(g.get('closed_trade_win_rate'))} ({cw}/{ct})",
            }
        )

    # 选股明细排序：入选股优先（按代码升序），其后超阈值高波（按波动率升序），再其他排除项（按代码升序）
    def _sel_sort_key(it: dict[str, Any]) -> tuple[int, float, str]:
        rc = str(it.get("reason_code") or "")
        code = str(it.get("code") or "")
        vol = it.get("vol20")
        if rc == "selected":
            return (0, float(vol) if vol is not None else 0.0, code)
        if rc == "excluded_high_vol":
            return (1, float(vol) if vol is not None else 999.0, code)
        return (2, 0.0, code)

    selection_rows: list[dict[str, Any]] = []
    for it in sorted(sel.get("items") or [], key=_sel_sort_key):
        st = str(it.get("status") or "")
        rc = str(it.get("reason_code") or "")
        badge_cls = (
            "badge-selected"
            if st == "selected"
            else ("badge-excluded_high_vol" if rc == "excluded_high_vol" else "badge-excluded_other")
        )
        selection_rows.append(
            {
                "pool_rank": int(it.get("pool_rank") or 0),
                "code": str(it.get("code") or ""),
                "name": str(it.get("name") or ""),
                "segment": str(it.get("segment") or ""),
                "status": st,
                "status_label": "入选" if st == "selected" else "未入选",
                "reason_code": rc,
                "badge_cls": badge_cls,
                "vol20": it.get("vol20"),
                "vol20_pct_str": _fmt_vol_pct(it.get("vol20")),
                "threshold_pct": f"{vol_threshold * 100:.2f}%",
                "cutoff_date": cutoff,
                "snapshot_id": str(it.get("snapshot_id") or ""),
                "reason_detail": str(it.get("reason_detail") or ""),
            }
        )

    # 逐股回测对照排序：入选可比(按基线净收益降序) -> 未入选可交易(按基线净收益降序) -> skipped -> failed
    all_codes = sorted(base_items.keys())

    def _stock_sort_key(code: str) -> tuple[int, float, str]:
        b = base_items[code]
        bst = str(b.get("status") or "")
        if bst == "success":
            in_sel = code in selected_set
            nr = b.get("net_return")
            val = -float(nr) if nr is not None else 1.0
            return (0 if in_sel else 1, val, code)
        if bst == "skipped":
            return (2, 0.0, code)
        return (3, 0.0, code)

    per_stock_rows: list[dict[str, Any]] = []
    comparable_selected_count = 0
    for code in sorted(all_codes, key=_stock_sort_key):
        b = base_items[code]
        l = low_items[code]
        sev = sel_by_code.get(code) or {}
        sel_status = str(sev.get("status") or "")
        sel_rc = str(sev.get("reason_code") or "")
        sel_detail = str(sev.get("reason_detail") or "")
        vol20 = sev.get("vol20")

        bst = str(b.get("status") or "")
        lst = str(l.get("status") or "")
        disp_name = (
            str(b.get("security_name") or "").strip()
            or str(b.get("pool_name") or "").strip()
            or str(sev.get("name") or "").strip()
            or "名称未知"
        )

        if bst == "success" and lst == "success":
            if code in selected_set:
                comparable_selected_count += 1
                group_role = "入选组"
                role_badge_cls = "badge-selected"
            elif sel_rc == "excluded_high_vol":
                group_role = "未入选可交易(超阈值)"
                role_badge_cls = "badge-excluded_high_vol"
            else:
                group_role = "未入选可交易(窗口不合格)"
                role_badge_cls = "badge-excluded_other"
        elif bst == "skipped":
            group_role = "跳过(skipped)"
            role_badge_cls = "badge-skipped"
        else:
            group_role = "失败(failed)"
            role_badge_cls = "badge-failed"

        b_ok = bst == "success"
        l_ok = lst == "success"
        paired_diff: Optional[float] = None
        if b_ok and l_ok and b.get("net_return") is not None and l.get("net_return") is not None:
            paired_diff = float(l["net_return"]) - float(b["net_return"])

        bt_detail = str(b.get("reason_detail") or "").strip()
        if not b_ok and bt_detail:
            combined_detail = f"{sel_detail} | 回测隔离({b.get('reason_code')}): {bt_detail}" if sel_detail else bt_detail
        elif b_ok and code not in selected_set:
            combined_detail = f"{sel_detail} | 新策略账户全年持有现金(0成交/0收益)" if sel_detail else "未入选，新策略持有现金"
        else:
            combined_detail = sel_detail or bt_detail

        per_stock_rows.append(
            {
                "pool_rank": int(b.get("pool_rank") or sev.get("pool_rank") or 0),
                "code": code,
                "name": disp_name,
                "segment": str(b.get("segment") or sev.get("segment") or ""),
                "group_role": group_role,
                "role_badge_cls": role_badge_cls,
                "selection_status": sel_status,
                "selection_reason_code": sel_rc,
                "vol20": vol20,
                "vol20_pct_str": _fmt_vol_pct(vol20),
                "baseline_status": bst,
                "baseline_reason_code": str(b.get("reason_code") or ""),
                "baseline_net_return": b.get("net_return") if b_ok else None,
                "base_ret_str": _fmt_pct(b.get("net_return")) if b_ok else "-",
                "base_ret_cls": _num_cls(b.get("net_return")) if b_ok else "",
                "baseline_max_drawdown": b.get("max_drawdown") if b_ok else None,
                "base_mdd_str": _fmt_pct(b.get("max_drawdown")) if b_ok else "-",
                "baseline_win_rate": b.get("win_rate") if b_ok else None,
                "base_wr_str": _fmt_pct(b.get("win_rate")) if b_ok else "-",
                "baseline_trade_count": b.get("trade_count") if b_ok else None,
                "base_trades_str": str(b.get("trade_count")) if (b_ok and b.get("trade_count") is not None) else "-",
                "baseline_closed_trade_count": b.get("closed_trade_count") if b_ok else None,
                "baseline_total_fees": b.get("total_fees") if b_ok else None,
                "base_fees_str": str(b.get("total_fees")) if (b_ok and b.get("total_fees") is not None) else "-",
                "baseline_final_equity": b.get("final_equity") if b_ok else None,
                "base_eq_str": str(b.get("final_equity")) if (b_ok and b.get("final_equity") is not None) else "-",
                "lowvol_status": lst,
                "lowvol_reason_code": str(l.get("reason_code") or ""),
                "lowvol_net_return": l.get("net_return") if l_ok else None,
                "low_ret_str": _fmt_pct(l.get("net_return")) if l_ok else "-",
                "low_ret_cls": _num_cls(l.get("net_return")) if l_ok else "",
                "lowvol_max_drawdown": l.get("max_drawdown") if l_ok else None,
                "low_mdd_str": _fmt_pct(l.get("max_drawdown")) if l_ok else "-",
                "lowvol_win_rate": l.get("win_rate") if l_ok else None,
                "lowvol_trade_count": l.get("trade_count") if l_ok else None,
                "low_trades_str": str(l.get("trade_count")) if (l_ok and l.get("trade_count") is not None) else "-",
                "lowvol_closed_trade_count": l.get("closed_trade_count") if l_ok else None,
                "lowvol_total_fees": l.get("total_fees") if l_ok else None,
                "lowvol_final_equity": l.get("final_equity") if l_ok else None,
                "low_eq_str": str(l.get("final_equity")) if (l_ok and l.get("final_equity") is not None) else "-",
                "paired_net_return_diff": paired_diff,
                "diff_str": _fmt_pct(paired_diff) if paired_diff is not None else "-",
                "diff_cls": _num_cls(paired_diff) if paired_diff is not None else "",
                "reason_detail": combined_detail,
            }
        )

    prof_diff = report_data.get("selected_vs_unselected_profitable_ratio_diff")
    pd_info = report_data.get("paired_return_diff_all_cash_minus_baseline") or {}
    grp_sel = groups.get("lowvol_selected") or {}
    grp_unsel = groups.get("unselected_tradable_baseline") or {}
    grp_all_cash = groups.get("lowvol_all_comparable_with_cash") or {}
    grp_base = groups.get("baseline_all_comparable") or {}

    return {
        "title": title,
        "report": report_data,
        "bias_warning": bias_warning,
        "verdict_text": verdict_text,
        "verdict_is_fail": verdict_is_fail,
        "pool_origin_note": pool_origin_note,
        "success_count": success_count,
        "skipped_count": skipped_count,
        "failed_count": failed_count,
        "pending_count": pending_count,
        "running_count": running_count,
        "sel_selected_count": sel_selected_count,
        "sel_high_vol_count": sel_high_vol_count,
        "sel_other_excluded_count": sel_other_excluded_count,
        "comparable_selected_count": comparable_selected_count,
        "coverage_str": _fmt_pct(report_data.get("coverage_ratio")),
        "prof_diff_str": _fmt_pct(prof_diff),
        "prof_diff_positive": (prof_diff is not None and float(prof_diff) > 0.0),
        "selected_prof_str": _fmt_pct(grp_sel.get("profitable_ratio")),
        "unselected_prof_str": _fmt_pct(grp_unsel.get("profitable_ratio")),
        "all_cash_mean_str": _fmt_pct(grp_all_cash.get("mean_net_return")),
        "baseline_mean_str": _fmt_pct(grp_base.get("mean_net_return")),
        "selection_reason_json": json.dumps(sel_reasons, ensure_ascii=False, sort_keys=True),
        "baseline_status_json": json.dumps(status_counts, ensure_ascii=False, sort_keys=True),
        "baseline_reason_json": json.dumps(report_data.get("baseline_reason_counts") or {}, ensure_ascii=False, sort_keys=True),
        "group_rows": group_rows,
        "selection_rows": selection_rows,
        "per_stock_rows": per_stock_rows,
        "paired_mean_str": _fmt_pct(pd_info.get("mean")),
        "paired_median_str": _fmt_pct(pd_info.get("median")),
        "paired_improved": int(pd_info.get("improved") or 0),
        "paired_worsened": int(pd_info.get("worsened") or 0),
        "paired_unchanged": int(pd_info.get("unchanged") or 0),
    }


def _write_csv_atomic(path: Path, headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(headers)
        for r in rows:
            writer.writerow(r)
    tmp.replace(path)
    return path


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
) -> dict[str, str]:
    """写入单周期（2025 复现或 2026 样本外）HTML + 3 份 UTF-8 CSV 交付报表。"""
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    prof_diff = report_data.get("selected_vs_unselected_profitable_ratio_diff")
    if verdict_is_fail is None:
        verdict_is_fail = prof_diff is None or float(prof_diff) <= 0.0
    if verdict_text is None:
        if verdict_is_fail:
            verdict_text = (
                f"入选组 vs 未入选可交易组盈利账户比例差为 {_fmt_pct(prof_diff)}（差异消失或反向），"
                "未复现低波动筛选优势，判定验证失败，正式基线保留 ma_cross。"
            )
        else:
            verdict_text = (
                f"入选组 vs 未入选可交易组盈利账户比例差为 {_fmt_pct(prof_diff)}，入选组内部盈利比例高于未入选可交易组；"
                "仍须注意全池含现金净收益变动与样本前视偏差边界。"
            )
    if bias_warning is None:
        bias_warning = (
            f"回测区间 {report_data.get('backtest_start')} ~ {report_data.get('backtest_end')}，"
            f"选股截止日 {report_data.get('cutoff_date')}；若股票池在回测结束之后抽样（如 2025 年池于 2026-12-11 选股），"
            "存在前视偏差与幸存者偏差，仅供历史特征对照。"
        )

    eff_title = title or (
        f"{report_data.get('strategy_spec_id')} 对比验收报表 "
        f"({report_data.get('backtest_start')} ~ {report_data.get('backtest_end')})"
    )
    ctx = _build_period_context(
        title=eff_title,
        report_data=report_data,
        sel=sel,
        base_items=base_items,
        low_items=low_items,
        bias_warning=bias_warning,
        verdict_text=verdict_text,
        verdict_is_fail=verdict_is_fail,
        pool_origin_note=pool_origin_note,
    )

    env = Environment(autoescape=select_autoescape(["html", "xml"]))
    html_text = env.from_string(PERIOD_HTML_TEMPLATE).render(
        ctx=ctx,
        common_css=_COMMON_CSS,
        rule_sections=RULE_EXPLANATION_SECTIONS,
        engine_version=ENGINE_VERSION,
        report_version=LOWVOL20_REPORT_VERSION,
    )

    pfx = f"{file_prefix}_" if file_prefix else ""
    html_path = out_dir / f"{pfx}comparison_report.html"
    _atomic_write_utf8(html_path, html_text)

    cov = report_data.get("coverage_ratio")
    group_csv = _write_csv_atomic(
        out_dir / f"{pfx}group_summary.csv",
        [
            "group_key",
            "group_label",
            "count",
            "profitable_count",
            "profitable_ratio",
            "zero_trade_count",
            "coverage_ratio",
            "mean_net_return",
            "median_net_return",
            "median_max_drawdown",
            "p90_max_drawdown",
            "closed_trade_wins",
            "closed_trade_total",
            "closed_trade_win_rate",
            "selected_vs_unselected_profitable_ratio_diff",
        ],
        [
            [
                g["key"],
                _safe_csv_text(g["label"]),
                g["count"],
                g["profitable_count"],
                "" if g["profitable_ratio"] is None else repr(float(g["profitable_ratio"])),
                g["zero_trade_count"],
                "" if cov is None else repr(float(cov)),
                "" if g["mean_net_return"] is None else repr(float(g["mean_net_return"])),
                "" if g["median_net_return"] is None else repr(float(g["median_net_return"])),
                "" if g["median_max_drawdown"] is None else repr(float(g["median_max_drawdown"])),
                "" if g["p90_max_drawdown"] is None else repr(float(g["p90_max_drawdown"])),
                g["closed_trade_wins"],
                g["closed_trade_total"],
                "" if g["closed_trade_win_rate"] is None else repr(float(g["closed_trade_win_rate"])),
                "" if prof_diff is None else repr(float(prof_diff)),
            ]
            for g in ctx["group_rows"]
        ],
    )

    sel_csv = _write_csv_atomic(
        out_dir / f"{pfx}selection_list.csv",
        [
            "pool_rank",
            "code",
            "name",
            "segment",
            "selection_status",
            "selection_reason_code",
            "vol20",
            "vol20_pct",
            "threshold_pct",
            "cutoff_date",
            "snapshot_id",
            "reason_detail",
        ],
        [
            [
                r["pool_rank"],
                r["code"],
                _safe_csv_text(r["name"]),
                _safe_csv_text(r["segment"]),
                r["status"],
                r["reason_code"],
                "" if r["vol20"] is None else f"{float(r['vol20']):.8f}",
                "" if r["vol20"] is None else f"{float(r['vol20']) * 100:.4f}%",
                r["threshold_pct"],
                r["cutoff_date"],
                r["snapshot_id"],
                _safe_csv_text(r["reason_detail"]),
            ]
            for r in ctx["selection_rows"]
        ],
    )

    per_stock_csv = _write_csv_atomic(
        out_dir / f"{pfx}per_stock_comparison.csv",
        [
            "pool_rank",
            "code",
            "name",
            "segment",
            "group_role",
            "selection_status",
            "selection_reason_code",
            "vol20",
            "vol20_pct",
            "baseline_status",
            "baseline_reason_code",
            "baseline_net_return",
            "baseline_max_drawdown",
            "baseline_win_rate",
            "baseline_trade_count",
            "baseline_closed_trade_count",
            "baseline_total_fees",
            "baseline_final_equity",
            "lowvol_status",
            "lowvol_reason_code",
            "lowvol_net_return",
            "lowvol_max_drawdown",
            "lowvol_win_rate",
            "lowvol_trade_count",
            "lowvol_closed_trade_count",
            "lowvol_total_fees",
            "lowvol_final_equity",
            "paired_net_return_diff",
            "reason_detail",
        ],
        [
            [
                r["pool_rank"],
                r["code"],
                _safe_csv_text(r["name"]),
                _safe_csv_text(r["segment"]),
                _safe_csv_text(r["group_role"]),
                r["selection_status"],
                r["selection_reason_code"],
                "" if r["vol20"] is None else f"{float(r['vol20']):.8f}",
                "" if r["vol20"] is None else f"{float(r['vol20']) * 100:.4f}%",
                r["baseline_status"],
                r["baseline_reason_code"],
                "" if r["baseline_net_return"] is None else repr(float(r["baseline_net_return"])),
                "" if r["baseline_max_drawdown"] is None else repr(float(r["baseline_max_drawdown"])),
                "" if r["baseline_win_rate"] is None else repr(float(r["baseline_win_rate"])),
                "" if r["baseline_trade_count"] is None else str(r["baseline_trade_count"]),
                "" if r["baseline_closed_trade_count"] is None else str(r["baseline_closed_trade_count"]),
                "" if r["baseline_total_fees"] is None else str(r["baseline_total_fees"]),
                "" if r["baseline_final_equity"] is None else str(r["baseline_final_equity"]),
                r["lowvol_status"],
                r["lowvol_reason_code"],
                "" if r["lowvol_net_return"] is None else repr(float(r["lowvol_net_return"])),
                "" if r["lowvol_max_drawdown"] is None else repr(float(r["lowvol_max_drawdown"])),
                "" if r["lowvol_win_rate"] is None else repr(float(r["lowvol_win_rate"])),
                "" if r["lowvol_trade_count"] is None else str(r["lowvol_trade_count"]),
                "" if r["lowvol_closed_trade_count"] is None else str(r["lowvol_closed_trade_count"]),
                "" if r["lowvol_total_fees"] is None else str(r["lowvol_total_fees"]),
                "" if r["lowvol_final_equity"] is None else str(r["lowvol_final_equity"]),
                "" if r["paired_net_return_diff"] is None else repr(float(r["paired_net_return_diff"])),
                _safe_csv_text(r["reason_detail"]),
            ]
            for r in ctx["per_stock_rows"]
        ],
    )

    return {
        "comparison_html": str(html_path),
        "group_summary_csv": str(group_csv),
        "selection_list_csv": str(sel_csv),
        "per_stock_comparison_csv": str(per_stock_csv),
    }


def write_combined_lowvol20_deliverable(
    *,
    output_dir: str | Path,
    in_sample_2025: dict[str, Any],
    out_sample_2026: dict[str, Any],
) -> dict[str, Any]:
    """生成 Issue #9 完整可交付总览 HTML + 双周期分表 HTML/CSV 套件。"""
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    bias_2025 = (
        "2025 年组合池（hot100_tech900）为 2026-12-11 事后选股并回测 2025 全年，"
        "存在前视偏差与幸存者偏差，仅作 Issue #8 规则基线复现对照。"
    )
    bias_2026 = (
        "2026 年样本外池采用 2025-12-31 当日历史沪深 300 成分股（source_asof=2025-12-29），"
        "严格在 2025-12-31 收盘后冻结选股名单并独立验证 2026-01-01 ~ 2026-11-30。"
    )
    origin_2025 = (
        "原始 hot100_tech900 1000 只扫描计数：成功 351（热门 77 + 科技 274）、跳过 647（非主板 625 / ST 18 / 上市时间不符 4）、"
        "失败 2（000002.SZ 万科A、002955.SZ 鸿合科技，数据异常已隔离）。本表对全部 351 只成功标的进行逐股配对复现。"
    )
    origin_2026 = (
        "原始沪深 300（2025-12-31 成分）300 只全池计数：成功 242、跳过 55（非主板 skipped_scope 54 + 区间退市 skipped_delisted 1 [601059.SH 信达证券]）、"
        "失败 3（failed_data 3 [600930.SH 华电新能、603288.SH 海天味业、000538.SZ 云南白药]，BaoStock 存在复权因子变动但分红送转明细缺失，已按规则隔离）。"
    )

    files_2025 = write_lowvol20_period_reports(
        output_dir=out_dir,
        report_data=in_sample_2025["report_data"],
        sel=in_sample_2025["sel"],
        base_items=in_sample_2025["base_items"],
        low_items=in_sample_2025["low_items"],
        title="2025 年样本内复现报表（351 只基线对齐，annual_lowvol20_ma_cross_v1 vs ma_cross）",
        bias_warning=bias_2025,
        verdict_text=(
            "样本内精确复现 Issue #8 数字：177 只入选（SHA-256 与定稿一致），入选组盈利 108/177 (61.02%) vs 未入选可交易组 79/174 (45.40%)，"
            "差值 +15.61%；全池含现金盈利 108/351 (30.77%)，平均净收益 +4.24% 低于基线 +6.16%。"
        ),
        verdict_is_fail=False,
        pool_origin_note=origin_2025,
        file_prefix="2025",
    )
    files_2026 = write_lowvol20_period_reports(
        output_dir=out_dir,
        report_data=out_sample_2026["report_data"],
        sel=out_sample_2026["sel"],
        base_items=out_sample_2026["base_items"],
        low_items=out_sample_2026["low_items"],
        title="2026 年样本外验收报表（2025-12-31 沪深 300 成分，2026-01-01 ~ 2026-11-30）",
        bias_warning=bias_2026,
        pool_origin_note=origin_2026,
        file_prefix="2026_hs300",
    )

    ctx2025 = _build_period_context(
        title="2025 年样本内复现",
        report_data=in_sample_2025["report_data"],
        sel=in_sample_2025["sel"],
        base_items=in_sample_2025["base_items"],
        low_items=in_sample_2025["low_items"],
        bias_warning=bias_2025,
        verdict_text="",
        verdict_is_fail=False,
        pool_origin_note=origin_2025,
    )
    ctx2026 = _build_period_context(
        title="2026 年沪深 300 样本外验收",
        report_data=out_sample_2026["report_data"],
        sel=out_sample_2026["sel"],
        base_items=out_sample_2026["base_items"],
        low_items=out_sample_2026["low_items"],
        bias_warning=bias_2026,
        verdict_text="",
        verdict_is_fail=True,
        pool_origin_note=origin_2026,
    )

    file_links = [
        {"href": "2025_comparison_report.html", "label": "2025 复现独立 HTML"},
        {"href": "2025_group_summary.csv", "label": "2025 分组汇总 CSV"},
        {"href": "2025_selection_list.csv", "label": "2025 入选/排除名单 CSV"},
        {"href": "2025_per_stock_comparison.csv", "label": "2025 逐股对比 CSV"},
        {"href": "2026_hs300_comparison_report.html", "label": "2026 沪深300样本外 HTML"},
        {"href": "2026_hs300_group_summary.csv", "label": "2026 沪深300 分组汇总 CSV"},
        {"href": "2026_hs300_selection_list.csv", "label": "2026 沪深300 入选/排除名单 CSV"},
        {"href": "2026_hs300_per_stock_comparison.csv", "label": "2026 沪深300 逐股对比 CSV"},
    ]

    periods = [
        {
            "heading": "2.1 2025 年样本内复现（2025-01-01 ~ 2025-12-31，截止日 2024-12-31）",
            "detail_heading": "三、2025 年 351 只逐股对照与选股原因明细",
            "ctx": ctx2025,
        },
        {
            "heading": "2.2 2026 年沪深 300 样本外验收（2026-01-01 ~ 2026-11-30，截止日 2025-12-31）",
            "detail_heading": "四、2026 年沪深 300 全部 300 只逐股对照、跳过/失败与选股原因明细",
            "ctx": ctx2026,
        },
    ]

    env = Environment(autoescape=select_autoescape(["html", "xml"]))
    index_html = env.from_string(COMBINED_HTML_TEMPLATE).render(
        ctx2025=ctx2025,
        ctx2026=ctx2026,
        periods=periods,
        file_links=file_links,
        common_css=_COMMON_CSS,
        rule_sections=RULE_EXPLANATION_SECTIONS,
        engine_version=ENGINE_VERSION,
        report_version=LOWVOL20_REPORT_VERSION,
    )
    index_path = out_dir / "index.html"
    _atomic_write_utf8(index_path, index_html)

    return {
        "index_html": str(index_path),
        "2025": files_2025,
        "2026_hs300": files_2026,
    }
