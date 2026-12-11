"""单文件离线 HTML 报告与 CSV 明细导出（零外链依赖，断网可直接用浏览器打开）。"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Optional

from jinja2 import Environment, select_autoescape

from aquant.models import BacktestResult, Side

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>aquant 回测报告 - {{ result.config.symbol }} ({{ result.strategy_name }})</title>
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
  .container { max-width: 1180px; margin: 0 auto; }
  h1 { margin: 0 0 6px; font-size: 24px; }
  h2 { margin: 28px 0 12px; font-size: 18px; border-left: 4px solid var(--primary); padding-left: 10px; }
  .subtitle { color: var(--muted); font-size: 13px; margin-bottom: 18px; }
  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 18px 20px; margin-bottom: 16px; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  }
  .warn-box {
    background: var(--warn-bg); border: 1px solid var(--warn-border); color: var(--warn-text);
    border-radius: 10px; padding: 14px 18px; margin-bottom: 16px; font-size: 14px;
  }
  .meta-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
    gap: 10px 18px; font-size: 13px;
  }
  .meta-item .k { color: var(--muted); display: block; font-size: 12px; }
  .meta-item .v { font-weight: 600; word-break: break-all; }
  .kpi-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr));
    gap: 12px;
  }
  .kpi {
    background: var(--card); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px 16px;
  }
  .kpi .label { color: var(--muted); font-size: 12px; }
  .kpi .val { font-size: 22px; font-weight: 700; margin: 4px 0; }
  .kpi .sub { color: var(--muted); font-size: 11px; }
  .pos { color: var(--pos); }
  .neg { color: var(--neg); }
  .chart-wrap { width: 100%; overflow-x: auto; }
  table {
    width: 100%; border-collapse: collapse; font-size: 13px;
  }
  th, td {
    text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }
  th { background: #f8fafc; color: #334155; font-weight: 600; position: sticky; top: 0; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  td.wrap { white-space: normal; min-width: 180px; }
  .badge {
    display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
  }
  .badge-buy { background: #dcfce7; color: #166534; }
  .badge-sell { background: #fee2e2; color: #991b1b; }
  .badge-rej { background: #fef3c7; color: #92400e; }
  .table-scroll { overflow-x: auto; }
  .empty { color: var(--muted); font-size: 13px; padding: 10px 0; }
  .footer {
    color: var(--muted); font-size: 12px; margin-top: 26px; padding-top: 14px;
    border-top: 1px solid var(--border);
  }
</style>
</head>
<body>
<div class="container">
  <h1>aquant 本地回测报告 · {{ result.config.symbol }}{% if security_name %}（{{ security_name }}）{% endif %}</h1>
  <div class="subtitle">
    策略：<strong>{{ result.strategy_name }}</strong> | 引擎：{{ result.engine_version }} | 仅限本地免费研究回测，不构成投资建议
  </div>

  {% if result.config.degraded_warnings %}
  <div class="warn-box">
    <strong>数据源降级 / 缺口提示：</strong>
    <ul style="margin:6px 0 0; padding-left: 20px;">
      {% for w in result.config.degraded_warnings %}
      <li>{{ w }}</li>
      {% endfor %}
    </ul>
  </div>
  {% endif %}

  <div class="card">
    <div class="meta-grid">
      <div class="meta-item"><span class="k">回测标的 / 区间</span><span class="v">{{ result.config.symbol }} · {{ result.config.start_date }} ~ {{ result.config.end_date }}</span></div>
      <div class="meta-item"><span class="k">数据来源</span><span class="v">{{ result.config.data_source or "本地合成 / 未标注" }}</span></div>
      <div class="meta-item"><span class="k">快照 ID（离线复现凭证）</span><span class="v">{{ result.config.snapshot_id or "内存直跑" }}</span></div>
      <div class="meta-item"><span class="k">数据更新时间 / 截止日</span><span class="v">{{ result.config.data_updated_at or "-" }} / {{ result.config.data_cutoff_date or "-" }}</span></div>
      <div class="meta-item"><span class="k">策略参数</span><span class="v">{{ strategy_params_text }}</span></div>
      <div class="meta-item"><span class="k">费用与滑点口径</span><span class="v">佣金 {{ commission_bps }}（最低 {{ result.config.min_commission }} 元，{% if result.config.regulatory_fees_included %}含规费{% else %}不含规费{% endif %}）；过户费按日查表（2015-08-01 起核实，2022-04-29 起 0.001%）；印花税卖方 2023-08-28 起 0.05%；滑点 {{ result.config.slippage_ticks }} 档（法定区间内截断）</span></div>
    </div>
  </div>

  <h2>一、核心绩效指标</h2>
  <div class="kpi-grid">
    <div class="kpi">
      <div class="label">净收益率（扣交易费、股息税前）</div>
      <div class="val {{ net_return_class }}">{{ net_return_str }}</div>
      <div class="sub">初始 {{ result.config.initial_cash }} → 期末 {{ result.final_equity }} 元</div>
    </div>
    <div class="kpi">
      <div class="label">最大回撤</div>
      <div class="val neg">{{ max_drawdown_str }}</div>
      <div class="sub">基于每日收盘原始价估值净值</div>
    </div>
    <div class="kpi">
      <div class="label">夏普比率</div>
      <div class="val">{{ sharpe_str }}</div>
      <div class="sub">日净值收益；年化系数 {{ metrics.sharpe_annualization_days }}，无风险利率 {{ rf_str }}</div>
    </div>
    <div class="kpi">
      <div class="label">已平仓交易扣费后胜率</div>
      <div class="val">{{ win_rate_str }}</div>
      <div class="sub">已平仓 {{ metrics.closed_trade_count }} 笔（盈利 {{ metrics.closed_trade_wins }} 笔）</div>
    </div>
    <div class="kpi">
      <div class="label">期末账户构成</div>
      <div class="val" style="font-size:17px;">现金 {{ result.final_cash }} 元</div>
      <div class="sub">持仓 {{ result.final_shares }} 股 | 应收股利 {{ result.final_receivable_dividend }} 元</div>
    </div>
    <div class="kpi">
      <div class="label">交易与成本统计</div>
      <div class="val" style="font-size:17px;">总费 {{ metrics.total_fees }} 元</div>
      <div class="sub">成交 {{ metrics.trade_count }} 笔（买 {{ metrics.buy_count }} / 卖 {{ metrics.sell_count }}）· 拒单 {{ metrics.rejection_count }} 笔<br/>佣金 {{ metrics.total_commission }} / 过户 {{ metrics.total_transfer_fee }} / 印花税 {{ metrics.total_stamp_tax }}</div>
    </div>
  </div>

  <h2>二、每日净值曲线（离线矢量图）</h2>
  <div class="card chart-wrap">
    {{ equity_svg | safe }}
  </div>

  <h2>三、成交明细（共 {{ result.trades | length }} 笔）</h2>
  <div class="card table-scroll">
    {% if result.trades %}
    <table>
      <thead>
        <tr>
          <th>#</th>
          <th>信号日</th>
          <th>成交日</th>
          <th>方向</th>
          <th class="num">股数</th>
          <th class="num">原始开盘</th>
          <th class="num">成交价(含滑点)</th>
          <th class="num">成交额</th>
          <th class="num">佣金</th>
          <th class="num">过户费</th>
          <th class="num">印花税</th>
          <th class="num">总费用</th>
          <th class="num">成交后现金</th>
          <th class="num">成交后持仓</th>
          <th>触发原因</th>
        </tr>
      </thead>
      <tbody>
        {% for t in result.trades %}
        <tr>
          <td>{{ t.trade_id }}</td>
          <td>{{ t.signal_date }}</td>
          <td>{{ t.trade_date }}</td>
          <td>
            {% if t.side.value == "BUY" %}
            <span class="badge badge-buy">买入</span>
            {% else %}
            <span class="badge badge-sell">卖出</span>
            {% endif %}
          </td>
          <td class="num">{{ t.quantity }}</td>
          <td class="num">{{ "%.2f"|format(t.raw_open_price|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.fill_price|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.amount|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.commission|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.transfer_fee|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.stamp_tax|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.total_fee|float) }}</td>
          <td class="num">{{ "%.2f"|format(t.cash_after|float) }}</td>
          <td class="num">{{ t.position_after }}</td>
          <td class="wrap">{{ t.reason }}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
    {% else %}
    <div class="empty">本次回测区间内无成交记录。</div>
    {% endif %}
  </div>

  <h2>四、拒单与未成交明细（共 {{ result.rejections | length }} 笔）</h2>
  <div class="card table-scroll">
    {% if result.rejections %}
    <table>
      <thead>
        <tr>
          <th>信号日</th>
          <th>尝试成交日</th>
          <th>方向</th>
          <th class="num">委托股数</th>
          <th>拒单代码</th>
          <th>详细原因</th>
        </tr>
      </thead>
      <tbody>
        {% for r in result.rejections %}
        <tr>
          <td>{{ r.signal_date }}</td>
          <td>{{ r.trade_date }}</td>
          <td>{{ "买入" if r.side.value == "BUY" else "卖出" }}</td>
          <td class="num">{{ r.requested_qty if r.requested_qty is not none else "-" }}</td>
          <td><span class="badge badge-rej">{{ r.reason_code }}</span></td>
          <td class="wrap">{{ r.reason_detail }}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
    {% else %}
    <div class="empty">本次回测区间内无拒单记录。</div>
    {% endif %}
  </div>

  <h2>五、分红与公司行为入账明细（共 {{ result.dividends | length }} 笔）</h2>
  <div class="card table-scroll">
    {% if result.dividends %}
    <table>
      <thead>
        <tr>
          <th>股权登记日</th>
          <th>除权除息日</th>
          <th>派息到账日</th>
          <th class="num">确权股数</th>
          <th class="num">每股税前分红</th>
          <th class="num">税前现金总额</th>
          <th class="num">送转股数</th>
          <th>现金到账状态</th>
        </tr>
      </thead>
      <tbody>
        {% for d in result.dividends %}
        <tr>
          <td>{{ d.record_date }}</td>
          <td>{{ d.ex_date }}</td>
          <td>{{ d.pay_date if d.pay_date else "-" }}</td>
          <td class="num">{{ d.shares_entitled }}</td>
          <td class="num">{{ d.cash_div_per_share }}</td>
          <td class="num">{{ "%.2f"|format(d.gross_cash_amount|float) }}</td>
          <td class="num">{{ d.bonus_shares }}</td>
          <td>{% if d.gross_cash_amount == 0 %}仅送转股{% elif d.settled %}已入现金 ({{ d.settled_date }}){% else %}应收未到账{% endif %}</td>
        </tr>
        {% endfor %}
      </tbody>
    </table>
    {% else %}
    <div class="empty">本次回测持仓区间内未触发分红或送转股入账。</div>
    {% endif %}
  </div>

  <div class="footer">
    <strong>剩余风险与免责声明：</strong>
    1）基于日线数据无法还原涨跌停封板排队及盘中微观冲击成本，开盘涨停买入/跌停卖出均按保守模型拒单；
    2）免费历史数据首次回填可能无法完整还原当年的盘后修订轨迹，请结合快照截止日与源声明审慎解读；
    3）现金分红按税前口径入账（实际持有期限对应差异化红利税未扣除）；
    4）本项目仅为本地量化研究与学习工具，不构成任何投资建议，历史回测表现不代表未来收益。
  </div>
</div>
</body>
</html>
"""


def _fmt_pct(val: Optional[float]) -> str:
    if val is None:
        return "无可用值"
    return f"{val * 100:.2f}%"


def _fmt_float(val: Optional[float]) -> str:
    if val is None:
        return "无可用值"
    return f"{val:.3f}"


def _build_equity_svg(result: BacktestResult) -> str:
    """生成零外部依赖的响应式离线 SVG 净值曲线（含初始资金基线与买卖标记）。"""
    rows = result.daily_equity
    if not rows:
        return '<div class="empty">暂无净值数据。</div>'

    width, height = 1040, 290
    pad_l, pad_r, pad_t, pad_b = 76, 28, 22, 38
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    equities = [float(r.equity) for r in rows]
    init_cash = float(result.config.initial_cash)
    min_val = min(min(equities), init_cash)
    max_val = max(max(equities), init_cash)
    span = max_val - min_val
    if span < 1e-6:
        min_val -= max(100.0, init_cash * 0.01)
        max_val += max(100.0, init_cash * 0.01)
        span = max_val - min_val
    else:
        min_val -= span * 0.08
        max_val += span * 0.08
        span = max_val - min_val

    n = len(rows)

    def x_pos(idx: int) -> float:
        if n <= 1:
            return pad_l + plot_w / 2.0
        return pad_l + (idx / (n - 1)) * plot_w

    def y_pos(v: float) -> float:
        return pad_t + (1.0 - (v - min_val) / span) * plot_h

    pts = [f"{x_pos(i):.1f},{y_pos(eq):.1f}" for i, eq in enumerate(equities)]
    polyline_pts = " ".join(pts)
    area_pts = f"{x_pos(0):.1f},{pad_t + plot_h:.1f} {polyline_pts} {x_pos(n - 1):.1f},{pad_t + plot_h:.1f}"

    # Y 轴 5 条网格线
    grid_lines: list[str] = []
    for k in range(5):
        v = min_val + span * (k / 4.0)
        y = y_pos(v)
        grid_lines.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
            f'stroke="#e2e8f0" stroke-width="1" />'
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#64748b">'
            f"{v:,.0f}</text>"
        )

    # 初始资金参考虚线
    base_y = y_pos(init_cash)
    baseline_svg = (
        f'<line x1="{pad_l}" y1="{base_y:.1f}" x2="{width - pad_r}" y2="{base_y:.1f}" '
        f'stroke="#94a3b8" stroke-width="1" stroke-dasharray="4,4" />'
    )

    # X 轴抽样日期刻度
    x_labels: list[str] = []
    tick_indices = sorted(set([0, n // 4, n // 2, (3 * n) // 4, n - 1]))
    for idx in tick_indices:
        x = x_pos(idx)
        d_str = rows[idx].trade_date.isoformat()
        x_labels.append(
            f'<text x="{x:.1f}" y="{height - 12}" text-anchor="middle" font-size="11" fill="#64748b">'
            f"{d_str}</text>"
        )

    # 买卖成交点标记
    date_to_idx = {r.trade_date: i for i, r in enumerate(rows)}
    markers: list[str] = []
    for t in result.trades:
        idx = date_to_idx.get(t.trade_date)
        if idx is None:
            continue
        cx = x_pos(idx)
        cy = y_pos(equities[idx])
        if t.side == Side.BUY:
            markers.append(
                f'<polygon points="{cx:.1f},{cy - 7:.1f} {cx - 5:.1f},{cy + 3:.1f} {cx + 5:.1f},{cy + 3:.1f}" '
                f'fill="#16a34a" stroke="#ffffff" stroke-width="1">'
                f"<title>买入 {t.trade_date} {t.quantity}股 @ {t.fill_price}</title></polygon>"
            )
        else:
            markers.append(
                f'<polygon points="{cx:.1f},{cy + 7:.1f} {cx - 5:.1f},{cy - 3:.1f} {cx + 5:.1f},{cy - 3:.1f}" '
                f'fill="#dc2626" stroke="#ffffff" stroke-width="1">'
                f"<title>卖出 {t.trade_date} {t.quantity}股 @ {t.fill_price}</title></polygon>"
            )

    legend = (
        f'<g transform="translate({pad_l + 8}, {pad_t + 10})">'
        '<rect x="0" y="-10" width="230" height="22" rx="4" fill="#ffffff" fill-opacity="0.85" stroke="#e2e8f0" />'
        '<line x1="8" y1="1" x2="26" y2="1" stroke="#1d4ed8" stroke-width="2.2" />'
        '<text x="32" y="5" font-size="11" fill="#334155">总净值</text>'
        '<polygon points="90,-4 85,5 95,5" fill="#16a34a" />'
        '<text x="100" y="5" font-size="11" fill="#334155">买入</text>'
        '<polygon points="150,5 145,-4 155,-4" fill="#dc2626" />'
        '<text x="160" y="5" font-size="11" fill="#334155">卖出</text>'
        "</g>"
    )

    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="auto" role="img" aria-label="净值曲线">'
        + "".join(grid_lines)
        + baseline_svg
        + f'<polygon points="{area_pts}" fill="#dbeafe" fill-opacity="0.45" />'
        + f'<polyline points="{polyline_pts}" fill="none" stroke="#1d4ed8" stroke-width="2.2" />'
        + "".join(markers)
        + "".join(x_labels)
        + legend
        + "</svg>"
    )


def generate_html_report(
    result: BacktestResult,
    output_path: str | Path,
    security_name: str = "",
) -> Path:
    """渲染并写入单文件离线 HTML 回测报告。"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    env = Environment(autoescape=select_autoescape(["html", "xml"]))
    tpl = env.from_string(HTML_TEMPLATE)

    metrics = result.metrics
    net_ret = metrics.get("net_return")
    net_return_class = ""
    if isinstance(net_ret, (int, float)):
        net_return_class = "pos" if net_ret > 0 else ("neg" if net_ret < 0 else "")

    params_items = [f"{k}={v}" for k, v in result.strategy_params.items()]
    params_text = ", ".join(params_items) if params_items else "默认参数"

    html = tpl.render(
        result=result,
        metrics=metrics,
        security_name=security_name,
        strategy_params_text=params_text,
        commission_bps=f"{float(result.config.commission_rate) * 10000:.1f}‱",
        net_return_str=_fmt_pct(net_ret),
        net_return_class=net_return_class,
        max_drawdown_str=_fmt_pct(metrics.get("max_drawdown")),
        sharpe_str=_fmt_float(metrics.get("sharpe_ratio")),
        rf_str=f"{float(metrics.get('sharpe_risk_free_rate', 0.0)) * 100:.2f}%",
        win_rate_str=_fmt_pct(metrics.get("win_rate")),
        equity_svg=_build_equity_svg(result),
    )

    out.write_text(html, encoding="utf-8")
    return out


def export_csvs(result: BacktestResult, output_dir: str | Path, prefix: str = "") -> dict[str, Path]:
    """导出每日净值、成交明细与拒单明细为 UTF-8 CSV（便于 Excel 直接打开核对）。"""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{prefix}_" if prefix else ""

    equity_path = out_dir / f"{stem}daily_equity.csv"
    with equity_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "trade_date",
                "cash",
                "receivable_dividend",
                "market_value",
                "equity",
                "shares_total",
                "shares_sellable",
                "close_price",
                "is_suspended",
            ]
        )
        for r in result.daily_equity:
            w.writerow(
                [
                    r.trade_date.isoformat(),
                    str(r.cash),
                    str(r.receivable_dividend),
                    str(r.market_value),
                    str(r.equity),
                    r.shares_total,
                    r.shares_sellable,
                    str(r.close_price),
                    r.is_suspended,
                ]
            )

    trades_path = out_dir / f"{stem}trades.csv"
    with trades_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "trade_id",
                "symbol",
                "signal_date",
                "trade_date",
                "side",
                "quantity",
                "raw_open_price",
                "fill_price",
                "amount",
                "commission",
                "transfer_fee",
                "stamp_tax",
                "total_fee",
                "cash_after",
                "position_after",
                "reason",
            ]
        )
        for t in result.trades:
            w.writerow(
                [
                    t.trade_id,
                    t.symbol,
                    t.signal_date.isoformat(),
                    t.trade_date.isoformat(),
                    t.side.value,
                    t.quantity,
                    str(t.raw_open_price),
                    str(t.fill_price),
                    str(t.amount),
                    str(t.commission),
                    str(t.transfer_fee),
                    str(t.stamp_tax),
                    str(t.total_fee),
                    str(t.cash_after),
                    t.position_after,
                    t.reason,
                ]
            )

    rejects_path = out_dir / f"{stem}rejections.csv"
    with rejects_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["symbol", "signal_date", "trade_date", "side", "requested_qty", "reason_code", "reason_detail"])
        for r in result.rejections:
            w.writerow(
                [
                    r.symbol,
                    r.signal_date.isoformat(),
                    r.trade_date.isoformat(),
                    r.side.value,
                    "" if r.requested_qty is None else r.requested_qty,
                    r.reason_code,
                    r.reason_detail,
                ]
            )

    return {
        "daily_equity": equity_path,
        "trades": trades_path,
        "rejections": rejects_path,
    }
