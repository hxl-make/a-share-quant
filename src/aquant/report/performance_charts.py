"""低波动回测的内嵌 SVG。折线与下载表共用逐日净值及原始逐股净收益。"""

import math
from statistics import mean, median


# 前三组用于组合净值，逐股分布另外展示纯入选组和超阈值子组。
SERIES = {
    "baseline_all_comparable": ("基线全部", "#2554aa", ""),
    "lowvol_all_comparable_with_cash": ("低波动（含现金）", "#00816d", ""),
    "unselected_tradable_baseline": ("未入选可交易", "#bc5513", ""),
    "lowvol_selected": ("仅入选股", "#8050ad", "7 4"),
    "high_vol_excluded_baseline": ("波动率超阈值", "#52647b", "2 4"),
}
NAV_FIELDS = ("trade_date", *list(SERIES)[:3])
DISTRIBUTION_FIELDS = ("group_key", "percentile", "code", "net_return")


def distribution_rows(accounts):
    """按实际账户排序，保存全部样本点和代码。唯一账户位于第 50 百分位。"""
    rows = []
    for key, group in accounts.items():
        ranked = sorted(group, key=lambda r: (r["net_return"], r["code"]))
        for i, account in enumerate(ranked):
            rows.append({
                "group_key": key,
                "percentile": i / (len(ranked) - 1) if len(ranked) > 1 else 0.5,
                "code": account["code"],
                "net_return": account["net_return"],
            })
    return rows


def _chart(kind, data, groups):
    nav = kind == "nav"
    ref = 1 if nav else 0
    dates = [r["trade_date"] for r in data] if nav else []
    if dates != sorted(set(dates)):
        raise ValueError("组合净值日期重复或顺序错误。")
    series = []
    for key in (NAV_FIELDS[1:] if nav else SERIES):
        group = groups[key]
        if not group["count"]:
            continue
        values = ([r[key] for r in data] if nav else
                  [r["net_return"] for r in data if r["group_key"] == key])
        if not values or any(v is None or not math.isfinite(v) for v in values):
            raise ValueError(f"{key} 的曲线数据缺失或无效。")
        if not nav and (len(values) != group["count"] or values != sorted(values)
                        or not math.isclose(median(values), group["median_net_return"], abs_tol=1e-12)):
            raise ValueError(f"{key} 的收益排序、样本量或中位数与汇总不一致。")
        actual = values[-1] - 1 if nav else mean(values)
        if abs(actual - group["mean_net_return"]) > 1e-12:
            raise ValueError(f"{key} 的曲线收益与组均值不一致。")
        label, color, dash = SERIES[key]
        series.append(dict(key=key, label=label, color=color, dash=dash, data=values,
                           size=group["count"], average=group["mean_net_return"],
                           default=values[-1] if nav else median(values)))

    # 以单位净值 1 或零收益为参考，使用线性坐标并完整容纳极值。
    values = [ref] + [v for line in series for v in line["data"]]
    span = max(values) - min(values)
    target = (span or 0.04) / 6
    unit = 10 ** math.floor(math.log10(target))
    step = next(n * unit for n in (1, 2, 2.5, 4, 5, 10) if n * unit >= target)
    lo = min(-1, math.floor((min(values) - ref) / step))
    hi = max(1, math.ceil((max(values) - ref) / step))
    # SVG 视口 640 × 304，绘图区左上 (64, 16)，右下 (616, 262)。
    def x(ratio):
        return round(64 + 552 * ratio, 3)

    def y(value):
        return round(16 + 246 * (hi - (value - ref) / step) / (hi - lo), 3)

    y_ticks = []
    display_step = step if nav else step * 100
    precision = max(2 if nav else 0, -math.floor(math.log10(display_step)))
    if not math.isclose(round(display_step, precision), display_step):
        precision += 1
    for i in range(lo, hi + 1):
        value = ref + i * step
        label = f"{value:.{precision}f}" if nav else f"{value:.{precision}%}"
        y_ticks.append((y(value), label, i == 0))
    if nav:
        last = len(dates) - 1
        ticks = sorted({round(i * last / 5) for i in range(6)})
        x_ticks = [(x(i / last if last else 0.5), dates[i][5:]) for i in ticks]
    else:
        x_ticks = [(x(i / 100), f"{i}%") for i in (0, 25, 50, 75, 100)]
    for line in series:
        last = len(line["data"]) - 1
        line["points"] = " ".join(
            f"{x(i / last if last else 0.5)},{y(v)}" for i, v in enumerate(line["data"])
        )
        line["marker_y"] = y(line["default"])
    return dict(kind=kind, series=series, dates=dates, x_ticks=x_ticks, y_ticks=y_ticks,
                marker_x=x(1 if nav and len(dates) > 1 else 0.5))


def build_charts(curves, groups):
    if not curves or not groups["baseline_all_comparable"]["count"]:
        return []
    return [_chart(kind, curves[kind], groups) for kind in ("nav", "distribution")]


CHART_STYLE = """
  .curves {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin:18px 0 12px}
  .curve {margin:0;padding:16px;border:1px solid var(--line);border-radius:9px;break-inside:avoid}
  .curve h3 {font-size:17px;margin:0}
  .curve-top,.curve-key,.curve-values {display:flex;align-items:center;justify-content:space-between;gap:6px}
  .curve-top a {font-size:12px}
  .curve svg {display:block;width:100%;overflow:visible;touch-action:pan-y;cursor:crosshair;margin:12px 0 4px}
  .curve svg:focus-visible {outline:2px solid #1674b1}
  .curve svg text {fill:var(--muted);font-family:inherit;font-size:14px}
  .curve-key {font-size:12px;background:#f1f6f9;color:var(--muted);padding:5px 8px}
  .curve-key b {color:var(--ink);font-size:13px}
  .curve-values {width:100%;border:0;border-bottom:1px solid #ebf0f3;padding:5px 8px;
    font:inherit;font-size:13px;color:var(--ink);background:white;cursor:pointer;text-align:left}
  .curve-values:hover {background:#f6fafc}
  .curve-values[aria-pressed="false"] {opacity:.53;text-decoration:line-through}
  .curve-values i {display:inline-block;width:18px;border-top:3px solid var(--series);margin-right:7px;vertical-align:middle}
  .curve-values small {font-size:12px;margin-left:6px}
  .curve-values b {font-weight:600;white-space:nowrap}
  .curve-values em {display:inline-block;font-style:normal;text-align:right;min-width:72px}
  .curve .aside {margin-top:10px;font-size:12px;color:var(--muted)}
  .curve :is(polyline,circle) {vector-effect:non-scaling-stroke}
  @media (max-width:1110px) {.curves {grid-template-columns:1fr}}
  @media (max-width:600px) {
    .curve {padding:10px}
    .curves {margin:14px -6px}
    .curve-values,.curve-key {font-size:12px;padding:4px 2px}
    .curve-values i {width:11px;margin-right:4px}
    .curve-values small {margin-left:3px;font-size:11px}
    .curve-values em {min-width:57px}
    .curve svg text {font-size:19px}
  }
  @media print {.curves {grid-template-columns:repeat(2,minmax(0,1fr))} .curve a,.curve-help {display:none}}
"""

CHART_TEMPLATE = """
{% if p.charts %}
  <div class="curves" id="curves-{{ loop.index }}">
  {% for chart in p.charts %}
    {% set nav = chart.kind == "nav" %}
    {% set name = "等权组合净值" if nav else "逐股净收益分布" %}
    <figure class="curve">
      <figcaption>
        <div class="curve-top">
          <h3>{{ p.report.backtest_start[:4] }} · {{ name }}</h3>
          <a href="{{ p.prefix }}{{ 'portfolio_nav' if nav else 'return_distribution' }}.csv">下载数据 CSV</a>
        </div>
        <p class="note">{% if nav %}{{ p.pool or p.label }} · {{ chart.dates|length }} 个交易日 · 期初净值 1.00{% else %}横轴为组内百分位，纵轴为净收益率{% endif %}</p>
      </figcaption>
      <svg data-chart="{{ chart.kind }}" viewBox="0 0 640 304" role="slider" tabindex="0"
           aria-label="{{ p.heading }}，{{ name }}。左右方向键查看数值"
           aria-valuemin="0" aria-valuemax="{{ (chart.dates|length - 1) if nav else 100 }}"
           aria-valuenow="{{ (chart.dates|length - 1) if nav else 50 }}" data-dates='{{ chart.dates|tojson }}'>
        <title>{{ name }} · {{ p.heading }}</title>
        {% for y, label, reference in chart.y_ticks %}
        <line x1="64" x2="616" y1="{{ y }}" y2="{{ y }}" stroke="{{ '#839eac' if reference else '#e1ebef' }}" stroke-width="{{ 1.5 if reference else 1 }}"/>
        <text x="53" y="{{ y }}" dy=".34em" text-anchor="end">{{ label }}</text>
        {% endfor %}
        {% for x, label in chart.x_ticks %}
        <text x="{{ x }}" y="289" text-anchor="middle">{{ label }}</text>
        {% endfor %}
        <line class="guide" x1="{{ chart.marker_x }}" x2="{{ chart.marker_x }}" y1="16" y2="262" stroke="#7f93a3" stroke-dasharray="4 4"/>
        {% for line in chart.series %}
        <g data-key="{{ line.key }}" data-values='{{ line.data|tojson }}' stroke="{{ line.color }}">
          <polyline points="{{ line.points }}" fill="none" stroke-width="{{ 1.7 if line.dash else 2.2 }}"
                    stroke-linejoin="round" stroke-linecap="round"{% if line.dash %} stroke-dasharray="{{ line.dash }}"{% endif %}/>
          <circle cx="{{ chart.marker_x }}" cy="{{ line.marker_y }}" r="4" fill="white" stroke-width="2"/>
        </g>
        {% endfor %}
      </svg>
      <div class="curve-key">
        <b>{{ chart.dates[-1] if nav else "第 50 百分位" }}</b>
        <span>{{ "单位净值　 /　 累计收益" if nav else "分位收益　 /　 组均值" }}</span>
      </div>
      {% for line in chart.series %}
      <button type="button" class="curve-values" aria-pressed="true" style="--series:{{ line.color }}">
        <span><i{% if line.dash %} style="border-top-style:{{ 'dotted' if line.dash == '2 4' else 'dashed' }}"{% endif %}></i>{{ line.label }}<small>{{ line.size }} 只</small></span>
        <b><span>{{ "%.4f"|format(line.default) if nav else "%+.2f%%"|format(line.default * 100) }}</span>
          <em>{{ "%+.2f%%"|format(line.average * 100) }}</em></b>
      </button>
      {% endfor %}
      <p class="aside">{% if nav %}期初各股投入相同金额，持有期间不再平衡。低波动组合保留未入选账户的现金，未入选组单独按基线交易。{% else %}按组内净收益从低到高排列。第 50 百分位为中位数，相邻样本间线性插值。超阈值组是未入选可交易组的子集。{% endif %}</p>
    </figure>
  {% endfor %}
  </div>
  <p class="note curve-help">移动指针、轻触曲线或用左右方向键查值。点击图例可隐藏或恢复一条曲线。</p>
{% endif %}
"""

CHART_SCRIPT = r"""
<script>
for (const figure of document.querySelectorAll('.curve')) {
  const svg = figure.querySelector('svg');
  const dates = JSON.parse(svg.dataset.dates);
  const nav = svg.dataset.chart === 'nav';
  const last = Number(svg.getAttribute('aria-valuemax'));
  const guide = svg.querySelector('.guide');
  const label = figure.querySelector('.curve-key b');
  const buttons = figure.querySelectorAll('button');
  const lines = Array.from(svg.querySelectorAll('g[data-key]'), (g, i) => {
    const button = buttons[i];
    button.onclick = () => {
      const hide = button.getAttribute('aria-pressed') === 'true';
      g.style.display = hide ? 'none' : '';
      button.setAttribute('aria-pressed', String(!hide));
      show(Number(svg.getAttribute('aria-valuenow')));
    };
    return {button, points:g.querySelector('polyline').points, marker:g.querySelector('circle'),
            values:JSON.parse(g.dataset.values)};
  });
  const pct = v => (v >= 0 ? '+' : '') + (100*v).toFixed(2) + '%';
  function show(index) {
    const ratio = last ? index/last : .5;
    const x = 64 + ratio*552;
    label.textContent = nav ? dates[index] : '第 ' + index + ' 百分位';
    guide.setAttribute('x1', x);
    guide.setAttribute('x2', x);
    const readout = [label.textContent];
    for (const {button, points, marker, values} of lines) {
      const position = nav ? index : ratio*(values.length-1);
      const a = Math.floor(position), b = Math.ceil(position);
      const mix = (lo, hi) => lo + (hi-lo)*(position-a);
      const value = mix(values[a], values[b]);
      marker.setAttribute('cx', values.length === 1 ? 340 : x);
      marker.setAttribute('cy', mix(points.getItem(a).y, points.getItem(b).y));
      const data = button.querySelector('b');
      data.querySelector('span').textContent = nav ? value.toFixed(4) : pct(value);
      if (nav) data.querySelector('em').textContent = pct(value - 1);
      if (button.getAttribute('aria-pressed') === 'true') readout.push(button.textContent.trim().replace(/\s+/g, ' '));
    }
    svg.setAttribute('aria-valuenow', index);
    svg.setAttribute('aria-valuetext', readout.join('，'));
  }
  const reset = () => show(nav ? last : 50);
  svg.onpointermove = svg.onpointerdown = event => {
    const box = svg.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width * 640;
    show(Math.max(0, Math.min(last, Math.round((x-64)/552 * last))));
  };
  svg.onpointerleave = event => { if (event.pointerType === 'mouse') reset(); };
  svg.onkeydown = event => {
    const i = Number(svg.getAttribute('aria-valuenow'));
    const next = {ArrowLeft:i-1, ArrowRight:i+1, Home:0, End:last}[event.key];
    if (next !== undefined) {
      event.preventDefault();
      show(Math.max(0, Math.min(last, next)));
    }
  };
  reset();
}
</script>
"""
