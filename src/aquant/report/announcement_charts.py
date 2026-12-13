"""公告实验离线图表。静态 SVG 与交互读数共用同一组未舍入的真实样本。"""

from datetime import date
import math
from statistics import mean, median

from jinja2 import Environment


_STYLES = (
    ("#537499", "2 4"),
    ("#ab5722", ""),
    ("#007e73", ""),
    ("#6b49b8", "8 3"),
    ("#c02d6b", "3 2"),
)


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


def _chart(data, dates, series):
    nav = bool(dates)
    count = len(data[0])
    # 预先为图例的非空组合计算刻度。JS 仅按可见组合取相应刻度，不改变原始数据。
    scales = {
        mask: _ticks([value for i, seq in enumerate(data) if mask & (1 << i)
                       for value in (min(seq), max(seq))], nav)
        for mask in range(1, 1 << len(data))
    }
    gap_scales = {}
    if nav:
        # 稀疏公告可能只改变几笔交易。差值以百分点表示，按相同日期对齐，不按相对涨幅计算。
        gaps = [[v - anchor for v, anchor in zip(seq, data[1], strict=True)] for seq in data]
        gap_scales = {
            mask: [(v, label.removesuffix("%")) for v, label in _ticks(
                [value for i, seq in enumerate(gaps) if mask & (1 << i)
                 for value in (min(seq), max(seq))], False)]
            for mask in scales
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
    for (key, (label, color, dash)), seq in zip(series.items(), data, strict=True):
        current = seq[-1] if nav else median(seq)
        result = current - 1 if nav else mean(seq)
        lines.append(dict(
            key=key, label=label, color=color, dash=dash, data=seq, marker_y=y(current),
            points=" ".join(f"{x(i)},{y(value)}" for i, value in enumerate(seq)),
            current=_format_value(current, nav), result=_format_value(result),
        ))
    return dict(kind="nav" if nav else "distribution", dates=dates, lines=lines,
                scales=scales, gap_scales=gap_scales, x_ticks=x_ticks, marker_x=x(count - 1) if nav else 346,
                grid=[(y(v), label, v == (1 if nav else 0)) for v, label in ticks])


def render_charts(nav: list[dict], distribution: list[dict], names: dict[str, str]) -> str:
    """传入逐日等权净值及各组排序后的逐股收益，返回可多次内嵌的独立 HTML 片段。"""
    if tuple(names)[:2] != ("ma_cross", "ma_anchor_break") or not 3 <= len(names) <= len(_STYLES):
        raise ValueError("图表需按均线、前高突破、候选的顺序传入。")
    series = {key: (label, *_STYLES[i]) for i, (key, label) in enumerate(names.items())}
    if not nav and not distribution:
        return '<p class="ma-empty">没有可比账户，无法绘制收益曲线。</p>'
    dates = [date.fromisoformat(r["trade_date"]).isoformat() for r in nav]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("交易日必须完整且严格递增。")
    if {r["strategy"] for r in distribution} != set(series):
        raise ValueError("收益分布须包含两项对照及全部候选策略。")
    daily, ranked = [], []
    pool = {r["code"] for r in distribution}
    for key in series:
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
    return _TEMPLATE.render(charts=[_chart(daily, dates, series), _chart(ranked, [], series)],
                            year=dates[0][:4], size=len(pool), end=dates[-1])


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
.ma-chart .pc-actions {display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:end}
.ma-chart .pc-switch,.ma-chart .pc-gap {color:#224f73;border:1px solid #c8d9e6;background:#f2f7fb;
  border-radius:6px;font-size:12px;padding:4px 9px;white-space:nowrap}
.ma-chart .pc-gap[aria-pressed=true]{background:#164866;color:white}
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
.ma-chart .pc-day {display:inline-block;font-size:13px;margin:8px 0 0;padding:4px 10px;
  border:1px solid #adc9d9;border-radius:5px;background:#f2f7fb;color:#114d6c}
.ma-chart .pc-day:hover {background:#deedf7}
.ma-chart .pc-day[hidden]{display:none}
@media(max-width:1080px) {.ma-charts {grid-template-columns:1fr}}
@media(max-width:560px) {
  .ma-charts .ma-chart {padding:10px}
  .ma-chart figcaption strong {font-size:15px}
  .ma-chart svg text {font-size:18px}
  .ma-chart .pc-row,.ma-chart .pc-key {padding:6px 3px;font-size:12px}
  .ma-chart .pc-row em {min-width:60px}
  .ma-chart .pc-row i {width:14px;margin-right:5px}
}
@media print {.ma-charts {grid-template-columns:repeat(2,minmax(0,1fr))} .ma-chart .pc-actions,.ma-chart .pc-day {display:none}}
</style>
{% for chart in charts %}
{% set nav = chart.kind == 'nav' %}
{% set title = '等权组合净值' if nav else '逐股净收益分布' %}
<figure class="ma-chart">
  <figcaption>
    <div><strong>{{ year }} · {{ title }}</strong>
      <small>{% if nav %}{{ chart.dates|length }} 个交易日 · 期初净值 1.00{% else %}每组 {{ size }} 只 · 横轴为组内百分位{% endif %}</small>
    </div>
    <div class="pc-actions">
    {% if nav %}<button type="button" class="pc-gap" hidden aria-pressed="false">与突破之差</button>{% endif %}
    <button type="button" class="pc-switch" hidden>隐藏均线</button>
    </div>
  </figcaption>
  <svg data-chart="{{ chart.kind }}" viewBox="0 0 640 304" role="slider" tabindex="0"
       aria-label="{{ year }} 年{{ title }}，左右方向键查值" data-dates='{{ chart.dates|tojson }}'
       data-scales='{{ chart.scales|tojson }}' data-gap='{{ chart.gap_scales|tojson }}' aria-valuemin="0" aria-valuemax="{{ chart.dates|length - 1 if nav else 100 }}"
       aria-valuenow="{{ chart.dates|length - 1 if nav else 50 }}">
    <title>{{ title }} · 截至 {{ end }}</title>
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
      <polyline points="{{ line.points }}" fill="none" stroke-width="{{ 2.4 if line.key == 'ma_anchor_break' else 2 }}" stroke-linejoin="round" stroke-linecap="round"{% if line.dash %} stroke-dasharray="{{ line.dash }}"{% endif %}/>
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
  {% if nav %}<button type="button" class="pc-day" hidden>查看这一天的信号 →</button>{% endif %}
  <small class="pc-note">{% if nav %}期初等额、不再平衡。点击图例可隐藏曲线。切换差值查看各组累计收益减去同期前高突破收益，单位为百分点。{% else %}各组独立排序，同一百分位可能对应不同股票。相邻样本间线性插值。{% endif %}</small>
</figure>
{% endfor %}
<script>
for (const card of document.currentScript.parentElement.querySelectorAll('.ma-chart')) {
  const svg = card.querySelector('svg'), nav = svg.dataset.chart === 'nav';
  const dates = JSON.parse(svg.dataset.dates), scales = JSON.parse(svg.dataset.scales);
  const day = card.querySelector('.pc-day'), gap = card.querySelector('.pc-gap');
  const gapScales = JSON.parse(svg.dataset.gap);
  const unit = card.querySelector('.pc-key span');
  const units = unit.textContent;
  let difference = false;
  const last = Number(svg.getAttribute('aria-valuemax'));
  const guide = svg.querySelector('.pc-guide'), label = card.querySelector('.pc-key b');
  const toggle = card.querySelector('.pc-switch'), buttons = card.querySelectorAll('.pc-row');
  const lines = Array.from(svg.querySelectorAll('g[data-key]'), (g, i) => ({
    g, button:buttons[i], mark:g.querySelector('circle'), curve:g.querySelector('polyline'),
    values:JSON.parse(g.dataset.values)
  }));
  const series = lines.map(l=>l.values);
  const gaps = nav ? series.map(row=>row.map((v,j)=>v-series[1][j])) : [];
  const fine = v => v !== 0 && Math.abs(v) < 0.001;
  const pct = v => (v >= 0 ? '+' : '') + (v*100).toFixed(fine(v) ? 4 : 2) + '%';
  const x = ratio => 76 + ratio*540;
  const all = (1 << lines.length) - 1;
  let visible = all;
  function show(index) {
    const ratio = last ? index/last : .5;
    label.textContent = nav ? dates[index] : '第 ' + index + ' 百分位';
    if (day) day.textContent = '查看 ' + dates[index] + ' 的信号 →';
    guide.setAttribute('x1', x(ratio));
    guide.setAttribute('x2', x(ratio));
    const readout = [label.textContent];
    for (const {values, mark, curve, button} of lines) {
      const pos = nav ? index : ratio*(values.length - 1);
      const a = Math.floor(pos), b = Math.ceil(pos);
      const mix = (u,v) => u + (v-u)*(pos-a);
      const value = mix(values[a], values[b]);
      mark.setAttribute('cx', values.length === 1 ? 346 : x(ratio));
      mark.setAttribute('cy', mix(curve.points.getItem(a).y, curve.points.getItem(b).y));
      button.querySelector('b span').textContent = difference ? '' :
        nav ? value.toFixed(fine(value-1) ? 6 : 4) : pct(value);
      if (nav) button.querySelector('em').textContent = difference ?
        (value>0?'+':'')+(value*100).toFixed(4) : pct(value - 1);
      if (button.getAttribute('aria-pressed') === 'true') readout.push(button.textContent.trim());
    }
    svg.setAttribute('aria-valuenow', index);
    svg.setAttribute('aria-valuetext', readout.join('，'));
  }
  function setVisible(mask) {
    visible = mask || all;
    const ticks = (difference ? gapScales : scales)[visible], top = ticks.at(-1)[0], bottom = ticks[0][0];
    const y = v => 16 + 246 * (top-v)/(top-bottom);
    const grid = svg.querySelector('.pc-grid');
    const [rule, tick] = grid.children;
    grid.replaceChildren();
    for (const [v, text] of ticks) {
      const r = rule.cloneNode(), t = tick.cloneNode();
      r.setAttribute('y1', y(v));
      r.setAttribute('y2', y(v));
      r.setAttribute('stroke', v === (nav && !difference ? 1 : 0) ? '#8aa0ad' : '#e3ecf1');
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
    toggle.textContent = visible === all ? '隐藏均线' : '显示全部';
    show(Number(svg.getAttribute('aria-valuenow')));
  }
  toggle.hidden = false;
  toggle.onclick = () => setVisible(visible === all ? all - 1 : all);
  buttons.forEach((button, i) => {button.onclick = () => setVisible(visible ^ (1 << i))});
  const reset = () => show(nav ? last : 50);
  svg.onpointermove = svg.onpointerdown = event => {
    const box = svg.getBoundingClientRect();
    const px = (event.clientX-box.left) * 640 / box.width;
    show(Math.min(last, Math.max(0, Math.round((px-76)/540 * last))));
  };
  if (!nav) svg.onpointerleave = event => { if (event.pointerType === 'mouse') reset(); };
  if (nav) {
    gap.hidden = false;
    gap.onclick = () => {
      difference = !difference;
      gap.setAttribute('aria-pressed', difference);
      gap.textContent = difference ? '回到净值' : '与突破之差';
      unit.textContent = difference ? '累计收益差（百分点）' : units;
      lines.forEach((line,i)=>{line.values = difference ? gaps[i] : series[i]});
      setVisible(visible);
    };
    day.hidden = false;
    day.onclick = () => {
      const stamp = dates[Number(svg.getAttribute('aria-valuenow'))];
      card.dispatchEvent(new CustomEvent('select-signals', {
        bubbles:true, detail:{day:stamp, year:stamp.slice(0,4)}
      }));
    };
  }
  svg.onkeydown = event => {
    const i = Number(svg.getAttribute('aria-valuenow'));
    if (nav && event.key==='Enter') {
      event.preventDefault();
      day.click();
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
</script>
</div>
""")
