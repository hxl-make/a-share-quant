"""情绪实验离线图表。静态 SVG 与交互读数共用同一组未舍入的真实样本。"""

from collections import Counter
from datetime import date
import math
from statistics import mean, median

from jinja2 import Environment


_SERIES = {
    "ma_cross": ("均线基线", "#2359ae", ""),
    "ma_loss_spread": ("亏损扩散停做", "#b75312", ""),
    "ma_phase_size": ("情绪调仓", "#008071", "8 3"),
    "ma_hidden_loss": ("普涨中避分歧", "#8044a7", "2 4"),
}

PHASE_COLORS = {
    "冰点": "#386ebb", "修复": "#15988b", "发酵": "#829725", "高潮": "#eb9324",
    "退潮": "#d75558", "分歧": "#9464ac", "无观测": "#91a1b1",
}
_MARKET_FIELDS = ("trade_date phase breadth premium loss_ratio up down flat limit_up limit_down "
                  "max_streak repeaters prior_count observed losers").split()


def _phase_layer(market, dates):
    """与净值共用交易日坐标，首尾各半格。所有提示按真实交易日读取，不按日历插值。"""
    if [r["trade_date"] for r in market] != dates:
        raise ValueError("情绪观测和组合净值的交易日不一致。")
    bands, values = [], []
    counts = Counter()
    width = 540 / max(1, len(dates) - 1)
    left = 76
    for i, r in enumerate(market):
        phase = r["phase"]
        if phase not in PHASE_COLORS:
            raise ValueError(f"未知情绪阶段 {phase}。")
        if any(v is not None and not math.isfinite(float(v))
               for v in (r["breadth"], r["premium"], r["loss_ratio"])):
            raise ValueError("情绪观测含无效值。")
        counts[phase] += 1
        right = round(76 + (i + .5) * width, 3) if i < len(dates) - 1 else 616
        bands.append((phase, left, round(right - left, 3), PHASE_COLORS[phase]))
        left = right
        values.append(["" if r[k] is None else str(r[k]) for k in _MARKET_FIELDS])
    return bands, values, counts


def _ticks(values, nav):
    """线性坐标保留零收益参考线与全部极值，局部放大时同步增加小数位。"""
    ref = 1 if nav else 0
    low, high = min(min(values), ref), max(max(values), ref)
    target = max((high - low) / 6, 0.000001) if high > low else 0.001
    unit = 10 ** math.floor(math.log10(target))
    step = next(n * unit for n in (1, 2, 2.5, 4, 5, 10) if n * unit >= target)
    start = min(-1, math.floor((low - ref) / step))
    end = max(1, math.ceil((high - ref) / step))
    shown = step if nav else 100 * step
    digits = max(2 if nav else 0, -math.floor(math.log10(shown)))
    if not math.isclose(round(shown, digits), shown):
        digits += 1
    ticks = []
    for i in range(start, end + 1):
        value = ref + i * step
        label = f"{value:.{digits}f}" if nav else f"{value:.{digits}%}"
        ticks.append((value, label))
    return ticks


def _format_value(v, nav=False):
    # 避免非零结果显示为 ±0.00%。
    fine = 0 < abs(v - int(nav)) < 0.001
    if nav:
        return f"{v:.6f}" if fine else f"{v:.4f}"
    return f"{v:+.4%}" if fine else f"{v:+.2%}"


def _chart(data, dates):
    nav = bool(dates)
    count = len(data[0])
    # 预先为图例的非空组合计算刻度。JS 仅按可见组合取相应刻度，不改变原始数据。
    scales = {
        mask: _ticks([value for i, seq in enumerate(data) if mask & (1 << i)
                       for value in (min(seq), max(seq))], nav)
        for mask in range(1, 1 << len(data))
    }
    ticks = scales[max(scales)]
    low, high = ticks[0][0], ticks[-1][0]

    def x(i):
        return round(76 + 540 * i / (count - 1), 3) if count > 1 else 346

    def y(v):
        return round(16 + 246 * (high - v) / (high - low), 3)

    if nav:
        indices = sorted({round(i * (count - 1) / 5) for i in range(6)})
        x_ticks = [(x(i), dates[i][5:]) for i in indices]
    else:
        x_ticks = [(76 + 135 * i, f"{25*i}%") for i in range(5)]
    lines = []
    for (key, (label, color, dash)), seq in zip(_SERIES.items(), data, strict=True):
        current = seq[-1] if nav else median(seq)
        result = current - 1 if nav else mean(seq)
        lines.append(dict(
            key=key, label=label, color=color, dash=dash, data=seq, marker_y=y(current),
            points=" ".join(f"{x(i)},{y(value)}" for i, value in enumerate(seq)),
            current=_format_value(current, nav), result=_format_value(result),
        ))
    return dict(kind="nav" if nav else "distribution", dates=dates, lines=lines,
                scales=scales, x_ticks=x_ticks, marker_x=x(count - 1) if nav else 346,
                grid=[(y(v), label, v == (1 if nav else 0)) for v, label in ticks])


def render_charts(nav: list[dict], distribution: list[dict], market: list[dict]) -> str:
    """传入逐日等权净值、四组排序后的逐股收益和当日市场观测，返回可多次内嵌的独立 HTML 片段。"""
    if not nav and not distribution and not market:
        return '<p class="ma-empty">没有可比账户，无法绘制收益曲线。</p>'
    dates = [date.fromisoformat(r["trade_date"]).isoformat() for r in nav]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("交易日必须完整且严格递增。")
    bands, observations, counts = _phase_layer(market, dates)
    if {r["strategy"] for r in distribution} != set(_SERIES):
        raise ValueError("收益分布须包含基线及三个候选策略。")
    daily, ranked = [], []
    pool = {r["code"] for r in distribution}
    for key in _SERIES:
        values = [float(r[key]) for r in nav]
        rows = [r for r in distribution if r["strategy"] == key]
        returns = [float(r["net_return"]) for r in rows]
        if (len(rows) != len(pool) or {r["code"] for r in rows} != pool
                or not all(math.isfinite(v) for v in values + returns)):
            raise ValueError(f"{key} 含无效值、重复或缺失账户。")
        if returns != sorted(returns) or (len(rows) > 1 and any(
            not math.isclose(float(row["percentile"]), i / (len(rows) - 1), abs_tol=1e-12)
            for i, row in enumerate(rows)
        )):
            raise ValueError(f"{key} 逐股收益排序或百分位错误。")
        if abs(values[-1] - 1 - mean(returns)) > 1e-10:
            raise ValueError(f"{key} 的期末组合收益与逐股均值不一致。")
        daily.append(values)
        ranked.append(returns)
    return _TEMPLATE.render(charts=[_chart(daily, dates), _chart(ranked, [])],
                            year=dates[0][:4], size=len(pool), end=dates[-1],
                            colors=PHASE_COLORS, counts=counts, bands=bands, market=observations, last=market[-1])


_TEMPLATE = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True).from_string(r"""
<div class="ma-charts">
<style>
.ma-charts {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:16px 0;
  color:#132f46;font:14px/1.55 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
.ma-charts .ma-chart {min-width:0;margin:0;padding:16px 18px;background:#fff;
  border:1px solid #d6e2e8;border-radius:12px;break-inside:avoid}
.ma-chart figcaption,.ma-chart .pc-key,.ma-chart .pc-row {display:flex;
  align-items:center;justify-content:space-between;gap:6px;text-align:left}
.ma-chart figcaption strong {font-size:17px;color:#102e46}
.ma-chart small {display:block;font-size:12px;line-height:1.6;color:#50687b}
.ma-chart button {margin:0;font:inherit;color:inherit;background:white;cursor:pointer;border:0;box-shadow:none}
.ma-chart .pc-switch {color:#224f73;border:1px solid #c8d9e6;background:#f2f7fb;
  border-radius:6px;font-size:12px;padding:4px 9px;white-space:nowrap}
.ma-chart svg {width:100%;height:auto;display:block;overflow:visible;touch-action:pan-y;cursor:crosshair;margin:10px 0 6px}
.ma-chart svg text {fill:#52677a;font-size:14px}
.ma-chart svg :is(polyline,circle) {vector-effect:non-scaling-stroke}
.ma-chart :focus-visible {outline:2px solid #245aa4;outline-offset:2px}
.ma-chart .pc-key,.ma-chart .pc-row {width:100%;box-sizing:border-box;
  padding:6px 9px;line-height:1.5;font-size:13px;border-radius:0}
.ma-chart .pc-key {background:#eff5f8;color:#516476;font-size:12px}
.ma-chart .pc-key b {color:#1a405b;font-size:13px}
.ma-chart .pc-row {border-bottom:1px solid #e5eef3}
.ma-chart .pc-row:hover,.ma-chart .pc-switch:hover {background:#eef6fb}
.ma-chart .pc-row[aria-pressed=false] {opacity:.52;text-decoration:line-through}
.ma-chart .pc-row i {display:inline-block;vertical-align:middle;width:20px;margin-right:8px;border-top:3px solid}
.ma-chart .pc-row b {font-weight:600;white-space:nowrap}
.ma-chart .pc-row em {display:inline-block;min-width:78px;text-align:right;font-style:normal}
.ma-chart .pc-note {margin-top:10px}
.pc-inspector {grid-column:1/-1;min-width:0;border:1px solid #d6e2e8;border-radius:12px;overflow:hidden;
  background:#f6fafc;break-inside:avoid}
.pc-phases,.pc-snapshot,.pc-actions {display:flex;align-items:center;flex-wrap:wrap;gap:10px 20px;padding:11px 18px}
.pc-phases {border-bottom:1px solid #d6e2e8;background:white;font-size:13px}
.pc-phases strong {color:#315570;font-size:13px}
.pc-phases [data-name],.pc-snapshot strong {display:inline-flex;align-items:center;gap:6px}
.pc-phases i,.pc-snapshot i {display:inline-block;width:10px;height:10px;border-radius:2px}
.pc-snapshot {justify-content:space-between;gap:12px 24px}
.pc-snapshot small,.pc-snapshot b {display:block}
.pc-snapshot small {font-size:12px;color:#50687b}
.pc-snapshot strong,.pc-snapshot b {font-size:16px;font-weight:600;line-height:1.65}
.pc-snapshot time {font-weight:600}
.pc-actions {padding-top:0;gap:8px 14px;font-size:13px;color:#50687b}
.pc-actions button,.pc-phases button {cursor:pointer;color:#16496a;background:#fff;font:inherit;
  border:1px solid #bdcfdb;border-radius:6px;padding:4px 10px}
.pc-phases .pc-toggle-bg {margin-left:auto;font-size:12px}
.pc-phases [data-name] {border-color:transparent;padding:3px 5px;color:#132f46}
.pc-phases [data-name][aria-pressed=true] {background:#e9f2f7;border-color:#43607a}
.pc-phases [data-name]:disabled {cursor:default}
.pc-actions button:hover,.pc-phases button:hover {background:#e9f2f7}
.ma-charts .pc-day {color:white;background:#16496a;border-color:#16496a}
.ma-charts .pc-day:hover {background:#236082}
.ma-charts .pc-bg rect {shape-rendering:crispEdges}
.ma-charts .pc-bg[aria-hidden=true],.ma-charts .pc-bg .muted {display:none}
.ma-charts .pc-bg .emphasis rect:first-child {fill-opacity:.25}
@media(max-width:780px) {.pc-snapshot {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
 .pc-snapshot div:first-child {grid-column:1/-1;display:flex;align-items:center;gap:10px}
 .pc-snapshot div:first-child small {font-size:14px}
 .pc-snapshot div:first-child small:last-child {display:none}
 .pc-snapshot b,.pc-snapshot strong {font-size:14px}
 .pc-phases,.pc-actions {gap:8px 14px}
 .pc-phases .pc-toggle-bg {margin-left:0}}
@media(max-width:560px) {.pc-snapshot,.pc-actions,.pc-phases {padding:10px}
 .pc-actions {padding-top:0}.pc-phases {font-size:12px}.pc-phases strong {width:100%}}
@media(max-width:1080px) {.ma-charts {grid-template-columns:1fr}.pc-inspector {grid-row:2}}
@media(max-width:560px) {
  .ma-charts .ma-chart {padding:10px}
  .ma-chart figcaption strong {font-size:15px}
  .ma-chart svg text {font-size:18px}
  .ma-chart .pc-row,.ma-chart .pc-key {padding:6px 3px;font-size:12px}
  .ma-chart .pc-row em {min-width:60px}
  .ma-chart .pc-row i {width:14px;margin-right:5px}
}
@media print {.ma-charts {grid-template-columns:repeat(2,minmax(0,1fr))} .ma-chart .pc-switch,.pc-toggle-bg,.pc-actions {display:none}}
</style>
{% for chart in charts %}
{% set nav = chart.kind == 'nav' %}
{% set title = '等权组合净值' if nav else '逐股净收益分布' %}
<figure class="ma-chart">
  <figcaption>
    <div><strong>{{ year }} · {{ title }}</strong>
      <small>{% if nav %}{{ chart.dates|length }} 个交易日 · 期初净值 1.00{% else %}每组 {{ size }} 只 · 横轴为组内百分位{% endif %}</small>
    </div>
    <button type="button" class="pc-switch" hidden>只看候选</button>
  </figcaption>
  <svg data-chart="{{ chart.kind }}" viewBox="0 0 640 304" role="slider" tabindex="0"
       aria-label="{{ year }} 年{{ title }}，左右方向键查值" data-dates='{{ chart.dates|tojson }}'
       {% if nav %}data-market='{{ market|tojson }}'{% endif %}
       data-scales='{{ chart.scales|tojson }}' aria-valuemin="0" aria-valuemax="{{ chart.dates|length - 1 if nav else 100 }}"
       aria-valuenow="{{ chart.dates|length - 1 if nav else 50 }}">
    <title>{{ title }} · 截至 {{ end }}</title>
    {% if nav %}
    <g class="pc-bg">
    {% for phase, left, width, color in bands %}
      <g data-phase="{{ phase }}" fill="{{ color }}">
        <rect x="{{ left }}" y="16" width="{{ width }}" height="246" fill-opacity=".12"/>
        <rect x="{{ left }}" y="263" width="{{ width }}" height="5"/>
      </g>
    {% endfor %}
    </g>
    {% endif %}
    <g class="pc-grid">
    {% for y, label, ref in chart.grid %}
      <line x1="76" x2="616" y1="{{ y }}" y2="{{ y }}" stroke="{{ '#8aa0ad' if ref else '#e3ecf1' }}"/>
      <text x="65" y="{{ y }}" dy=".33em" text-anchor="end">{{ label }}</text>
    {% endfor %}
    </g>
    {% for x, label in chart.x_ticks %}
    <text x="{{ x }}" y="288" text-anchor="middle">{{ label }}</text>
    {% endfor %}
    <line class="pc-guide" x1="{{ chart.marker_x }}" x2="{{ chart.marker_x }}" y1="16" y2="262" stroke="#90a7b7" stroke-dasharray="4 4"/>
    {% for line in chart.lines %}
    <g data-key="{{ line.key }}" data-values='{{ line.data|tojson }}' stroke="{{ line.color }}">
      <polyline points="{{ line.points }}" fill="none" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"{% if line.dash %} stroke-dasharray="{{ line.dash }}"{% endif %}/>
      <circle cx="{{ chart.marker_x }}" cy="{{ line.marker_y }}" r="4" stroke-width="2" fill="white"/>
    </g>
    {% endfor %}
  </svg>
  <div class="pc-key"><b>{{ end if nav else '第 50 百分位' }}</b>
    <span>{{ '单位净值　 /　 累计收益' if nav else '分位收益　 /　 组均值' }}</span>
  </div>
  {% for line in chart.lines %}
  <button class="pc-row" type="button" data-key="{{ line.key }}" aria-pressed="true">
    <span><i style="border-color:{{ line.color }};border-top-style:{{ 'dashed' if line.dash == '8 3' else 'dotted' if line.dash else 'solid' }}"></i>{{ line.label }}</span>
    <b><span>{{ line.current }}</span><em>{{ line.result }}</em></b>
  </button>
  {% endfor %}
  <small class="pc-note">{% if nav %}期初每个账户本金相同，期间不再平衡。未成交账户保留现金。{% else %}各组独立排序，同一百分位可能对应不同股票。相邻样本间线性插值。{% endif %}</small>
</figure>
{% endfor %}
{% macro pct(v, sign=false) -%}
{{ '—' if v is none else ('{:+.2%}' if sign else '{:.2%}').format(v) }}
{%- endmacro %}
<div class="pc-inspector">
  <div class="pc-phases">
    <strong>净值图底色 · 各阶段交易日数</strong>
    {% for phase, color in colors.items() %}
    <button type="button" data-name="{{ phase }}" title="突出显示{{ phase }}，再次点击恢复全部"
            aria-pressed="false" disabled><i style="background:{{ color }}"></i>{{ phase }} {{ counts[phase] }}</button>
    {% endfor %}
    <button type="button" class="pc-toggle-bg" aria-pressed="true" hidden>隐藏底色</button>
  </div>
  <div class="pc-snapshot">
    <div>
      <small><time>{{ end }}</time></small>
      <strong><i style="background:{{ colors[last.phase] }}"></i><span>{{ last.phase }}</span></strong>
      <small>沪深可比日线</small>
    </div>
    <div><small>上涨占比 B</small><b>{{ pct(last.breadth) }}</b><small>涨 {{ last.up }} · 跌 {{ last.down }} · 平 {{ last.flat }}</small></div>
    <div><small>昨板平均溢价 P</small><b>{{ pct(last.premium,true) }}</b><small>可比 {{ last.observed }} / 昨板 {{ last.prior_count }} 只</small></div>
    <div><small>昨板下跌占比 L</small><b>{{ pct(last.loss_ratio) }}</b><small>昨板中 {{ last.losers }} 只下跌</small></div>
    <div><small>收盘涨停 / 跌停</small><b>{{ last.limit_up }} / {{ last.limit_down }} 家</b><small>连板 {{ last.repeaters }} 家 · 最高 {{ last.max_streak }} 板</small></div>
  </div>
  <div class="pc-actions" hidden>
    <button type="button" class="pc-day">查当日信号</button>
    <button type="button" class="pc-phase">查本阶段信号</button>
    <span>点击阶段可突出显示对应日期。净值图支持方向键查值，按回车可看信号。</span>
  </div>
</div>
<script>
(() => {
const container = document.currentScript.parentElement, snapshot = container.querySelector('.pc-snapshot');
const snapshotFields = snapshot.children;
const phaseLink = container.querySelector('.pc-phase');
let focusPhase = '';
const pctMarket = (value, sign=false) => {
  if (value === '') return '—';
  const v = Number(value);
  return (v > 0 && sign ? '+' : '') + (v*100).toFixed(v && Math.abs(v)<.001 ? 4 : 2) + '%';
};
function showMarket(values) {
  const [day, phase, breadth, premium, lost, up, down, flat, zt, dt, high, chain, prior, seen, losers] = values;
  snapshot.querySelector('time').textContent = day;
  snapshot.querySelector('strong span').textContent = phase;
  phaseLink.textContent = '查当年“'+(focusPhase || phase)+'”信号';
  const color = container.querySelector('.pc-phases [data-name="'+phase+'"] i').style.background;
  snapshot.querySelector('i').style.background = color;
  const pairs = [
    [pctMarket(breadth), '涨 '+up+' · 跌 '+down+' · 平 '+flat],
    [pctMarket(premium,true), '可比 '+seen+' / 昨板 '+prior+' 只'],
    [pctMarket(lost), '昨板中 '+losers+' 只下跌'],
    [zt+' / '+dt+' 家', '连板 '+chain+' 家 · 最高 '+high+' 板']
  ];
  pairs.forEach(([value, detail], i) => {
    const col = snapshotFields[i+1];
    col.querySelector('b').textContent = value;
    col.lastElementChild.textContent = detail;
  });
  return [phase, ...pairs.map((pair,i) => snapshotFields[i+1].firstChild.textContent+' '+pair[0])].join('，');
}
for (const card of container.querySelectorAll('.ma-chart')) {
  const svg = card.querySelector('svg'), nav = svg.dataset.chart === 'nav';
  const dates = JSON.parse(svg.dataset.dates), scales = JSON.parse(svg.dataset.scales);
  const last = Number(svg.getAttribute('aria-valuemax'));
  const market = nav ? JSON.parse(svg.dataset.market) : [];
  const guide = svg.querySelector('.pc-guide'), label = card.querySelector('.pc-key b');
  const toggle = card.querySelector('.pc-switch'), buttons = card.querySelectorAll('.pc-row');
  const lines = Array.from(svg.querySelectorAll('g[data-key]'), (g, i) => ({
    g, button:buttons[i], mark:g.querySelector('circle'), curve:g.querySelector('polyline'),
    values:JSON.parse(g.dataset.values)
  }));
  const fine = v => v !== 0 && Math.abs(v) < 0.001;
  const pct = v => (v >= 0 ? '+' : '') + (v*100).toFixed(fine(v) ? 4 : 2) + '%';
  const x = ratio => 76 + ratio*540;
  let visible = 15;
  function show(index) {
    const ratio = last ? index/last : .5;
    label.textContent = nav ? dates[index] : '第 ' + index + ' 百分位';
    guide.setAttribute('x1', x(ratio));
    guide.setAttribute('x2', x(ratio));
    const readout = [label.textContent];
    if (nav) readout.push(showMarket(market[index]));
    for (const {values, mark, curve, button} of lines) {
      const pos = nav ? index : ratio*(values.length - 1);
      const a = Math.floor(pos), b = Math.ceil(pos);
      const mix = (u,v) => u + (v-u)*(pos-a);
      const value = mix(values[a], values[b]);
      mark.setAttribute('cx', values.length === 1 ? 346 : x(ratio));
      mark.setAttribute('cy', mix(curve.points.getItem(a).y, curve.points.getItem(b).y));
      button.querySelector('b span').textContent = nav ? value.toFixed(fine(value-1) ? 6 : 4) : pct(value);
      if (nav) button.querySelector('em').textContent = pct(value - 1);
      if (button.getAttribute('aria-pressed') === 'true') readout.push(button.textContent.trim());
    }
    svg.setAttribute('aria-valuenow', index);
    svg.setAttribute('aria-valuetext', readout.join('，'));
  }
  function setVisible(mask) {
    visible = mask || 15;
    const ticks = scales[visible], top = ticks.at(-1)[0], bottom = ticks[0][0];
    const y = v => 16 + 246 * (top-v)/(top-bottom);
    const grid = svg.querySelector('.pc-grid');
    const [rule, tick] = grid.children;
    grid.replaceChildren();
    for (const [v, text] of ticks) {
      const r = rule.cloneNode(), t = tick.cloneNode();
      r.setAttribute('y1', y(v));
      r.setAttribute('y2', y(v));
      r.setAttribute('stroke', v === (nav ? 1 : 0) ? '#8aa0ad' : '#e3ecf1');
      t.setAttribute('y', y(v));
      t.textContent = text;
      grid.append(r,t);
    }
    lines.forEach(({g, curve, values, button}, i) => {
      const active = Boolean(visible & (1 << i));
      button.setAttribute('aria-pressed', active);
      g.style.display = active ? '' : 'none';
      if (active) values.forEach((v, j) => {curve.points.getItem(j).y = y(v)});
    });
    toggle.textContent = visible === 15 ? '只看候选' : '显示全部';
    show(Number(svg.getAttribute('aria-valuenow')));
  }
  toggle.hidden = false;
  toggle.onclick = () => setVisible(visible === 15 ? 14 : 15);
  buttons.forEach((button, i) => {button.onclick = () => setVisible(visible ^ (1 << i))});
  const reset = () => show(nav ? last : 50);
  svg.onpointermove = svg.onpointerdown = event => {
    const box = svg.getBoundingClientRect();
    const px = (event.clientX-box.left) * 640 / box.width;
    show(Math.min(last, Math.max(0, Math.round((px-76)/540 * last))));
  };
  svg.onpointerleave = event => { if (!nav && event.pointerType === 'mouse') reset(); };
  if (nav) {
    const bg = svg.querySelector('.pc-bg'), shade = container.querySelector('.pc-toggle-bg');
    shade.hidden = false;
    function hideBands(hidden) {
      bg.setAttribute('aria-hidden', hidden);
      shade.setAttribute('aria-pressed', !hidden);
      shade.textContent = hidden ? '显示底色' : '隐藏底色';
    }
    const chips = container.querySelectorAll('.pc-phases [data-name]');
    const bands = bg.querySelectorAll('g[data-phase]');
    function highlight(phase) {
      focusPhase = phase;
      for (const chip of chips) chip.setAttribute('aria-pressed', chip.dataset.name === phase);
      for (const band of bands) {
        band.classList.toggle('muted', !!phase && band.dataset.phase !== phase);
        band.classList.toggle('emphasis', band.dataset.phase === phase);
      }
      const idx = Number(svg.getAttribute('aria-valuenow'));
      if (phase && market[idx][1] !== phase) {
        // 切换到该阶段最近的历史日期。后续仍可逐日浏览完整曲线。
        show(market.findLastIndex(row => row[1] === phase));
      } else show(idx);
    }
    shade.onclick = () => {
      highlight('');
      hideBands(shade.getAttribute('aria-pressed') === 'true');
    };
    for (const chip of chips) {
      chip.disabled = !market.some(row => row[1] === chip.dataset.name);
      chip.onclick = () => {
        hideBands(false);
        highlight(chip.getAttribute('aria-pressed') === 'true' ? '' : chip.dataset.name);
      };
    }
    container.querySelector('.pc-actions').hidden = false;
    function drillDown(byDay) {
      const [day, phase] = market[Number(svg.getAttribute('aria-valuenow'))];
      container.dispatchEvent(new CustomEvent('select-signals', {
        bubbles: true, detail:{year:day.slice(0,4), day:byDay ? day : '', phase:byDay ? '' : focusPhase || phase}
      }));
    }
    container.querySelector('.pc-day').onclick = () => drillDown(true);
    phaseLink.onclick = () => drillDown(false);
  }
  svg.onkeydown = event => {
    const i = Number(svg.getAttribute('aria-valuenow'));
    if (nav && event.key === 'Enter') {
      event.preventDefault();
      container.querySelector('.pc-day').click();
      return;
    }
    const next = {ArrowLeft:i-1, ArrowRight:i+1, Home:0, End:last}[event.key];
    if (next !== undefined) {
      event.preventDefault();
      show(Math.max(0, Math.min(last, next)));
    }
  };
  reset();
}
})();
</script>
</div>
""")
