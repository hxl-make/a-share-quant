"""均线开仓限制的两期验证。曲线、差值和可检索明细全部内嵌。"""

from jinja2 import Environment

from aquant.report.ma_charts import render_charts


def _pct(x, signed=False):
    if x is None:
        return "—"
    if signed and x:
        return f"{x:+.4%}" if abs(x) < .001 else f"{x:+.2%}"
    return f"{x:.2%}"


def _points(x):
    """差值按百分点显示，极小非零变化保留符号。"""
    if x is None:
        return "无平仓"
    if x == 0:
        return "持平"
    return f"{100*x:+.3g}" if abs(x) < .0001 else f"{100*x:+.2f}"


def _comparisons(periods):
    for p in periods:
        base = next(r for r in p.summary if r["strategy"] == "ma_cross")
        for row in p.summary:
            if row is base:
                continue
            differences = [
                None if row[k] is None or base[k] is None else row[k] - base[k]
                for k in ("profitable_ratio", "win_rate", "mean_net_return")
            ]
            yield dict(year=p.year, row=row, differences=differences,
                       wins=sum(d is not None and d > 0 for d in differences))


def _records(periods, key, fields):
    columns = fields.split()
    return [[str(r[k]) if r.get(k) is not None else "" for k in columns]
            for period in periods for r in getattr(period, key)]


def render_study(periods, names, passed) -> str:
    env = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "separators": (",", ":")}
    env.filters["pct"] = _pct
    env.filters["points"] = _points
    tables = {
        "accounts": _records(periods, "accounts",
            "year strategy code name status net_return max_drawdown win_rate trade_count total_fees "
            "final_equity buy_signals first_signal first_reason reason_detail blocked_count first_block"),
        "signals": _records(periods, "signals",
            "year strategy code name status signal_date side trade_date attempt quantity raw_open price fee "
            "reason reject_code reject_detail"),
        "closed": _records(periods, "closed",
            "year strategy code name entry_date exit_date quantity entry_cost_total exit_proceeds_net "
            "dividend_income net_pnl net_return"),
    }
    return env.from_string(_PAGE).render(
        periods=periods, names=names, passed=passed, tables=tables,
        comparisons=list(_comparisons(periods)),
        charts=[render_charts(p.nav, p.distribution) for p in periods],
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>均线金叉与三项开仓限制 · 两期回测</title>
<style>
:root{--ink:#122f47;--sub:#50677b;--rule:#d6e3ea;--green:#006d5a;--rust:#a23d1b}
*{box-sizing:border-box}
body{margin:0;background:#f2f6f8;color:var(--ink);font:14px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1520px;margin:auto;padding:24px clamp(12px,3vw,48px)}
header,section{margin:0 0 20px;border:1px solid var(--rule);border-radius:14px;padding:clamp(15px,2vw,28px);background:#fff}
header{background:#112f49;color:white;border:0}
header p{max-width:92ch;color:#dae9f2;font-size:15px}
header a{color:#a9ebdb}a{color:#115d80;text-underline-offset:3px}
header small{letter-spacing:.1em;color:#adcfdf}
h1,h2,h3,p{margin:0 0 8px}h1{font-size:clamp(23px,2.3vw,34px);margin-top:6px}h2{font-size:22px}h3{font-size:16px}
nav,.filters{display:flex;flex-wrap:wrap;align-items:center;gap:9px 20px;margin:14px 0 4px}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(225px,100%),1fr));gap:16px;margin:18px 0}
.kpi article{border-top:1px solid #42617b;padding:10px 0 0}
.kpi b{display:block;color:#b0f0d9;font-size:22px}
.kpi span{font-size:13px;color:#cbdce6}
.note,details,footer{font-size:13px;color:var(--sub)}
.warn{padding:10px 14px;background:#fff6e2;color:#674514;border-left:3px solid #c38126;margin-top:12px}
.good{color:var(--green)}.bad{color:var(--rust)}
summary{cursor:pointer;color:#174c6b;font-weight:600}
.scroll{overflow:auto;border:1px solid var(--rule);border-radius:8px;margin:12px 0}
table{width:100%;border-spacing:0;font-size:13px;white-space:nowrap;text-align:right}
td,th{padding:9px 11px;border-bottom:1px solid #e5edf2}
th{background:#eaf1f6;color:#304e66;font-weight:600}
td{background:white}
td:first-child,th:first-child{position:sticky;left:0;text-align:left}
td:first-child{font-weight:600}
tr:last-child td{border-bottom:0}
tr:hover td{background:#f0f7fa}
td small{display:block;color:var(--sub)}
td.wrap{white-space:normal;text-align:left;min-width:300px;width:380px;max-width:420px;overflow-wrap:anywhere}
.controls button,.controls input,.controls select{font:inherit;border:1px solid #afc4d0;color:var(--ink);border-radius:6px;padding:5px 9px;background:white;max-width:100%}
.controls button{cursor:pointer}.controls button:disabled{opacity:.48}
.controls button[aria-pressed=true]{background:#123c5d;color:white;border-color:#123c5d}
.controls button:hover{border-color:#155b87}
#rows{max-height:75vh}#rows th{position:sticky;top:0;z-index:1}#rows th:first-child{z-index:2}
.pager{display:flex;flex-wrap:wrap;gap:10px;align-items:center}output{margin-right:auto}
[hidden]{display:none!important}
@media(max-width:600px){main{padding:8px}header,section{padding:12px}.filters{gap:7px}.kpi{gap:7px}.kpi b{font-size:18px}}
@media print{body{background:white}main,header,section{padding:0}header{background:white}header *,header .kpi *{color:#132f47}
nav,.controls{display:none}.scroll{overflow:visible}table{font-size:10px}td,th{padding:4px}tr{break-inside:avoid}@page{size:A3 landscape}}
</style></head>
<body><main>
<header>
 <small>本地回测　 /　 ISSUE 15　 /　 事前登记 v1</small>
 <h1>限制金叉买入，能否改善均线策略？</h1>
 {% if passed %}
 <p><strong>通过两期全部门槛的候选为 {{ passed|join("、") }}。</strong>各组只改变一条买入规则，未叠加其他条件。</p>
 {% else %}
 <p><strong>三种候选均未通过两期验证，保留均线基线。</strong>每次只修改一条买入规则，卖出规则、资金和费用保持一致。</p>
 {% endif %}
 <div class="kpi">
 {% for key,name in names.items() if key != 'ma_cross' %}
 {% set pair = comparisons|selectattr("row.strategy", "equalto", key)|list %}
 <article><span>{{ name }}</span>
  <b>{{ pair|sum(attribute='wins') }} / 6 项改善</b>
  <span>{% for c in pair %}{{ c.year }} 年 {{ c.wins }}/3{% if not loop.last %}　·　{% endif %}{% endfor %}</span>
 </article>
 {% endfor %}
 </div>
 <nav><a href="#decision">两期裁决</a><a href="#y2025">2025 年成功子池</a><a href="#y2026">2026 年沪深 300</a><a href="#detail">逐股与拦截检索</a><a href="#rules">规则与来源</a><a href="summary.csv">下载汇总 CSV</a></nav>
</header>
<section id="decision">
 <h2>两期裁决 · 相对均线基线的变化</h2>
 <p>下表前三项差值均为候选减基线，单位为<strong>百分点</strong>。每期三项都须严格大于零，两期共六项。按未舍入值判定，持平或没有平仓均不通过。</p>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>候选</th><th>年份</th><th>盈利账户比例差</th><th>平仓胜率差</th><th>平均净收益差</th><th>当期达标</th><th>逐股改善 / 变差 / 不变</th><th>拦截金叉</th></tr></thead>
 <tbody>{% for c in comparisons %}
 <tr><td>{{ names[c.row.strategy] }}</td><td>{{ c.year }}</td>
 {% for d in c.differences %}
 <td class="{{ 'good' if d is not none and d > 0 else 'bad' }}">{{ d|points }}</td>
 {% endfor %}
 <td class="{{ 'good' if c.wins == 3 else 'bad' }}"><b>{{ c.wins }} / 3</b></td>
 <td title="逐股收益差的均值为 {{ c.row.delta_mean|points }} 个百分点">{{ c.row.improved }} / {{ c.row.worsened }} / {{ c.row.unchanged }}</td><td>{{ c.row.blocked_count }}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">逐股按同一年、同一代码的净收益配对。改善、变差、不变之和等于可比账户数。改善可以是亏损缩小。拦截按空仓时被挡下的金叉次数统计，一只股票可能多次被拦。</p>
</section>
{% for p in periods %}
<section id="y{{ p.year }}">
 {% set s=p.summary[0] %}
 <h2>{{ p.year }} 年 · {{ '成功子池复现' if p.year == 2025 else '沪深 300 时间外验证' }}</h2>
 <p class="note">{{ p.nav[0].trade_date }} 至 {{ p.nav[-1].trade_date }}　·　{{ p.nav|length }} 个交易日　·　每组 {{ s.pool_total }} 只 = {{ s.success }} 成功 + {{ s.skipped }} 跳过 + {{ s.failed }} 失败　·　待处理 {{ s.pending }}　运行中 {{ s.running }}</p>
 {% if p.year == 2025 %}
 <p class="warn">原始 1,000 只中成功 351 只，跳过 647 只，失败 2 只。本期按预登记只复跑这 351 只。榜单与抽样来自 2026-12-11，回看 2025 年存在前视和幸存者偏差。</p>
 {% else %}
 <p class="warn">沿用 2025-12-31 沪深 300 成分。54 只超出主板范围，1 只区间退市，3 只缺分红送转明细。此前已见这段行情的基线及其他策略结果。这里按时间分段检验，不能视为盲测。</p>
 {% endif %}
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>策略</th><th>盈利账户</th><th>平仓胜率</th><th>平均净收益</th><th>净收益中位数</th><th>回撤中位数</th><th>回撤 P90</th><th>成交笔数</th><th>总费用（元）</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr><td>{{ names[r.strategy] }}</td><td>{{ r.profitable_ratio|pct }}<small>{{ r.profitable_count }} / {{ r.success }}</small></td>
 <td>{{ r.win_rate|pct }}<small>{% if r.closed_trade_count %}{{ r.closed_trade_wins }} / {{ r.closed_trade_count }}{% else %}无平仓{% endif %}</small></td>
 <td class="{{ 'good' if r.mean_net_return>0 else 'bad' if r.mean_net_return<0 else '' }}"><b>{{ r.mean_net_return|pct(true) }}</b></td>
 <td>{{ r.median_net_return|pct(true) }}</td><td>{{ r.median_max_drawdown|pct }}</td><td>{{ r.p90_max_drawdown|pct }}</td>
 <td>{{ r.trade_count }}</td><td>{{ '{:,.2f}'.format(r.total_fees) }}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">盈利账户比例为期末净收益大于零的账户数除以全部可比账户数。平仓胜率为扣费后盈利的平仓笔数除以全部平仓笔数。平均净收益对全部可比账户取算术平均。成交笔数含买和卖。回撤为逐股最大回撤的分布。零交易账户计入收益和回撤，跳过及失败不计入。</p>
{{ charts[loop.index0]|safe }}
 <p class="note">期初等额分配，期间不再平衡。逐日总权益除以组内期初总本金即为组合净值。曲线可能重合。点击图例可逐条隐藏或恢复，移动指针或聚焦图表后按左右方向键可查值。</p>
 <nav><a href="{{ p.year }}_nav.csv">下载每日净值</a><a href="{{ p.year }}_distribution.csv">下载逐股排序</a><a href="#detail">查找触发与拦截原因</a></nav>
 <h3>买卖信号与执行</h3>
 <div class="scroll" tabindex="0"><table><thead><tr><th>策略</th><th>拦截次数</th><th>发买单股数</th><th>买入信号</th><th>卖出信号</th><th>买入成交</th><th>卖出成交</th><th>拒单次数</th><th>涨停拒买</th><th>跌停拒卖</th><th>零成交账户</th><th>期末持仓账户</th></tr></thead>
 <tbody>{% for r in p.summary %}<tr><td>{{ names[r.strategy] }}</td>
 {% for k in ['blocked_count','triggered_accounts','buy_signals','sell_signals','buy_count','sell_count','rejection_count','limit_up_rejects','limit_down_rejects','zero_trades','final_positions'] %}<td>{{ r[k] }}</td>{% endfor %}</tr>{% endfor %}
 </tbody></table></div>
 <p class="note">拦截发生在发单前，不计入买入信号或拒单。拒单含停牌、开盘封板、资金不足等。卖单可能重试多次。期末尚无下一交易日的信号单列为“期末未执行”，不计拒单。持仓按期末账本估值，不强平。</p>
</section>
{% endfor %}
<section id="detail">
 <h2>逐股结果与交易记录</h2>
 <nav><a href="accounts.csv">逐股账户 CSV</a><a href="signals.csv">信号、拦截与执行 CSV</a><a href="closed_trades.csv">平仓明细 CSV</a></nav>
 <p class="note">按年份、策略和代码关联各表。在“信号与执行”中选择“拦截”，可核对每次金叉被拦下的日期和原因。这些记录没有开盘尝试或成交。CSV 的收益、回撤、胜率和百分位为小数，金额单位为元。</p>
 <noscript>逐股检索需要浏览器启用 JavaScript。也可直接打开上方 CSV。</noscript>
 <div id="lookup" class="controls" hidden>
  <div class="filters" id="tabs"><button data-tab="accounts">逐股账户</button><button data-tab="signals">信号与执行</button><button data-tab="closed">平仓明细</button></div>
  <div class="filters">
   <select id="year" aria-label="年份"><option value="">两期</option><option>2025</option><option>2026</option></select>
   <select id="strategy" aria-label="策略"><option value="">全部策略</option>{% for k,v in names.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
   <select id="state" aria-label="状态"></select>
   <input id="query" aria-label="查找记录" type="search" placeholder="代码、名称、日期或原因">
   <button id="reset">清除筛选</button>
  </div>
  <div class="scroll" id="rows" tabindex="0"><table><thead></thead><tbody></tbody></table></div>
  <div class="pager"><output aria-live="polite"></output><button id="prev">上一页</button><button id="next">下一页</button></div>
 </div>
</section>
<section id="rules">
 <h2>规则、来源与验证边界</h2>
 <p><a href="https://github.com/hxl-make/a-share-quant/issues/15#issuecomment-7655627641">优化方向分析</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/15#issuecomment-7655636441">回测前登记的规则与判据</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/11">两期样本与基线</a></p>
 <p>两期各自从年初空仓开始，不跨年预热。使用截至信号日的可比收盘价计算简单均线。空仓时，前一日 MA5 ≤ MA20 且当日 MA5 &gt; MA20 即出现金叉。基线在金叉收盘时发出买单，预算为当日权益的 50%，不加仓。</p>
 <p>三个候选各自只增加下列一条限制。被拦截的金叉当日失效，后续恢复条件也不补单，需等下一次金叉。</p>
 <ol>
  <li><b>清仓后冷却</b>　以实际全部卖完的交易日 D 起算，D 至 D+4 收盘禁止发新买单，D+5 收盘起恢复判断。交易所开市但个股停牌也计入天数。首次入场不受限，卖出信号、拒卖、部分卖出均不启动冷却。</li>
  <li><b>MA20 向上</b>　金叉日 MA20 必须严格大于前一日 MA20。两项使用信号日可见的同一价格尺度，相等也拦截。</li>
  <li><b>指数趋势开关</b>　沪深 300 价格指数（000300.SH）当日收盘须严格高于包含当日的最近 20 个交易日收盘均值。交易日逐日对齐，缺日或价格无效即中止核验，不前填，不使用次日数据。</li>
 </ol>
 <p>各组持仓时，出现死叉或收盘价 ≤ 可比入场价的 92% 即发出清仓指令。下一交易日开盘尝试，买入只试一次，卖出失败跨日重试。期末按账本估值，不强制平仓。</p>
 <p>统一使用 T+1、100 股一手、成交日费率和双向 1 tick 不利滑点。停牌拒单，涨停开盘拒买，跌停开盘拒卖。日线无法验证开盘排队和实际冲击成本。每只股票独立记账，组合曲线没有共享现金、持仓上限或信号优先级。</p>
 <p>2025 年股票池存在前视与幸存者偏差。2026 年时间外验证沿用了已经观察过的市场区间，两期样本构成也不同。结果仅适用于本次预登记设定，不能推断下一期表现。</p>
</section>
<footer>日线研究 · 每股独立 100,000 元 · 不涉及实盘。查看图表与检索无需联网，来源链接需要网络。</footer>
</main>
<script>
(() => {
const tables={{ tables|tojson }}, names={{ names|tojson }};
const headers={
 accounts:['代码与名称','年份','策略','状态','净收益','拦截次数','首次拦截原因','最大回撤','平仓胜率','成交笔数','费用','期末权益','买入信号','首次买入信号日','首次触发或排除原因'],
 signals:['代码与名称','年份','策略','状态','信号日','方向','触发、拦截或拒单原因','执行日','尝试序号','成交股数','原始开盘','成交价','费用'],
 closed:['代码与名称','年份','策略','买入日','卖出日','股数','买入成本','卖出净额','计入分红','净损益','净收益']
};
const labels={success:'成功',skipped:'跳过',failed:'失败',blocked:'拦截',filled:'成交',rejected:'拒单',end:'期末未执行'};
const el=id=>document.getElementById(id);
const year=el('year'), strategy=el('strategy'), state=el('state'), query=el('query');
const list=el('rows'), tabs=el('tabs').querySelectorAll('button');
const money=x=>x===''?'—':Number(x).toFixed(2);
const pct=x=>x===''?'—':(Number(x)*100).toFixed(2)+'%';
let mode='accounts', page=0, matches=[], size=25;
function cells(r) {
 const common=[r[2]+' '+r[3],r[0],names[r[1]]];
 if(mode==='accounts')return [...common,labels[r[4]],pct(r[5]),r[15],r[16],pct(r[6]),pct(r[7]),r[8],money(r[9]),money(r[10]),r[11],r[12],r[13]||r[14]];
 if(mode==='signals')return [...common,labels[r[4]],r[5],r[6]==='BUY'?'买':'卖',r.slice(13).filter(Boolean).join(' · '),r[7],r[8],r[9],money(r[10]),money(r[11]),money(r[12])];
 return [...common,...r.slice(4,7),...r.slice(7,11).map(money),pct(r[11])];
}
function render(){
 const start=page*size;
 list.querySelector('tbody').replaceChildren();
 for(const r of matches.slice(start,start+size)){
   const tr=list.querySelector('tbody').insertRow();
   for(const v of cells(r))tr.insertCell().textContent=v||'—';
   if(mode!=='closed')tr.cells[6].className='wrap';
   if(mode==='accounts')tr.lastChild.className='wrap';
 }
 list.scrollTop=0;
 el('prev').disabled=!page;
 el('next').disabled=start+size>=matches.length;
 document.querySelector('#lookup output').textContent=matches.length?
   '显示 '+(start+1)+'–'+Math.min(start+size,matches.length)+' 条，共 '+matches.length+' 条':'没有匹配的记录';
}
function filter(){
 page=0;
 const q=query.value.trim().toLowerCase();
 matches=tables[mode].filter(r=>(!year.value||r[0]===year.value)&&(!strategy.value||r[1]===strategy.value)
   &&(!state.value||r[4]===state.value)&&(!q||r.join(' ').toLowerCase().includes(q)));
 render();
}
function switchMode(tab){
 mode=tab;
 list.scrollLeft=0;
 tabs.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tab===mode)));
 const head=list.querySelector('thead');head.replaceChildren();
 const tr=head.insertRow();
 for(const title of headers[mode]){const th=document.createElement('th');th.textContent=title;tr.append(th)}
 state.replaceChildren(new Option('全部状态',''));
 state.hidden=mode==='closed';
 for(const k of (mode==='accounts'?['success','skipped','failed']:['blocked','filled','rejected','end']))state.add(new Option(labels[k],k));
 filter();
}
for(const tab of tabs)tab.onclick=()=>switchMode(tab.dataset.tab);
for(const field of [year,strategy,state,query])field.oninput=filter;
el('prev').onclick=()=>{page--;render()};
el('next').onclick=()=>{page++;render()};
el('reset').onclick=()=>{year.value=strategy.value=query.value=state.value='';filter()};
switchMode(mode);
el('lookup').hidden=false;
})();
</script></body></html>
"""
