"""短线实验报告。所有曲线和逐股检索数据都随 HTML 提供。"""

from jinja2 import Environment

from aquant.report.pattern_charts import render_charts


def _pct(x, signed=False):
    if x is None:
        return "—"
    if signed and x:
        return f"{x:+.4%}" if abs(x) < .001 else f"{x:+.2%}"
    return f"{x:.2%}"


def _records(periods, key, fields):
    return [[str(r[k]) if r.get(k) is not None else "" for k in fields.split()]
            for period in periods for r in getattr(period, key)]


def render_study(periods, names, passed):
    env = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "separators": (",", ":")}
    env.filters["pct"] = _pct
    tables = {
        "accounts": _records(periods, "accounts",
            "year strategy code name status net_return max_drawdown win_rate trade_count total_fees "
            "final_equity buy_signals first_signal first_reason reason_detail"),
        "signals": _records(periods, "signals",
            "year strategy code name status signal_date side trade_date attempt quantity raw_open price fee "
            "reason reject_code reject_detail"),
        "closed": _records(periods, "closed",
            "year strategy code name entry_date exit_date quantity entry_cost_total exit_proceeds_net "
            "dividend_income net_pnl net_return"),
    }
    return env.from_string(_PAGE).render(
        periods=periods, names=names, passed=passed, tables=tables,
        charts=[render_charts(p.nav, p.distribution) for p in periods],
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>短线形态与均线基线 · 两期回测</title>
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
td.wrap{white-space:normal;text-align:left;min-width:300px;max-width:540px;overflow-wrap:anywhere}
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
 <small>本地回测　 /　 ISSUE 13　 /　 事前锁定 v1</small>
 <h1>三种短线形态能否改善均线策略？</h1>
 {% set b = periods[1].summary %}
 {% if not passed %}
 <p><strong>三种战法均未通过验证，保留 ma_cross。</strong>
 首板次日跟随在样本外有 {{ b[1].triggered_accounts }} 只股票触发，{{ b[1].success }} 只中有 {{ b[1].profitable_count }} 只盈利，{{ b[1].zero_trades }} 只没有成交。
 {% if not b[2].buy_signals and not b[3].buy_signals %}N 字再封板与断板反弹在这一期均无信号，无法估计平仓胜率。{% endif %}</p>
 {% else %}<p>满足两期全部指标的策略为 {{ passed|join("、") }}。</p>{% endif %}
 <div class="kpi">
  <article><span>2026 年首板跟随 · 扣费平仓胜率</span>
    <b>{{ b[1].win_rate|pct }}　/　{{ b[0].win_rate|pct }}</b><span>首板跟随 {{ b[1].closed_trade_wins }}/{{ b[1].closed_trade_count }}　·　基线 {{ b[0].closed_trade_wins }}/{{ b[0].closed_trade_count }}</span></article>
  <article><span>2026 年首板跟随 · 盈利账户比例</span>
    <b>{{ b[1].profitable_ratio|pct }}　/　{{ b[0].profitable_ratio|pct }}</b><span>首板跟随 {{ b[1].profitable_count }}/{{ b[1].success }}　·　基线 {{ b[0].profitable_count }}/{{ b[0].success }}</span></article>
  <article><span>2026 年首板跟随 · 全池平均净收益</span>
    <b>{{ b[1].mean_net_return|pct(true) }}　/　{{ b[0].mean_net_return|pct(true) }}</b><span>每股期初 10 万元，未交易账户保留现金</span></article>
 </div>
 <nav><a href="#y2025">2025 年组合池</a><a href="#y2026">2026 年沪深 300</a><a href="#detail">逐股与信号检索</a><a href="#rules">来源与锁定规则</a><a href="summary.csv">下载汇总 CSV</a></nav>
</header>
{% for p in periods %}
<section id="y{{ p.year }}">
 {% set s=p.summary[0] %}
 <h2>{{ p.year }} 年 · {{ '成功子池复现' if p.year == 2025 else '沪深 300 时间外验证' }}</h2>
 <p class="note">{{ p.nav[0].trade_date }} 至 {{ p.nav[-1].trade_date }}　·　{{ p.nav|length }} 个交易日　·　各策略 {{ s.pool_total }} 只 = {{ s.success }} 成功 + {{ s.skipped }} 跳过 + {{ s.failed }} 失败　·　pending=0　running=0</p>
 {% if p.year == 2025 %}
 <p class="warn">原始 1,000 只中成功 351 只，跳过 647 只，失败 2 只。本期按预登记只复跑这 351 只。榜单与抽样来自 2026-12-11，回看 2025 年存在前视和幸存者偏差。</p>
 {% else %}
 <p class="warn">沿用 2025-12-31 沪深 300 成分。54 只超出主板范围，1 只区间退市，3 只缺分红送转明细。此前已见这段行情的基线结果，且部分公开资料发布于期内，不能视为未知市场的盲测。</p>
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
 <p class="note">盈利账户按期末净收益大于零统计，平仓胜率按所有已平仓交易扣费后盈利的笔数统计。成交笔数含买和卖。回撤为逐股最大回撤的分布。零交易账户计入收益和回撤，跳过及失败不计入。</p>
{{ charts[loop.index0]|safe }}
 <p class="note">期初等额分配，期间不再平衡。逐日总权益除以组内期初总本金即为组合净值。逐股净收益按升序排列，百分位从 0 到 100%。{% if not p.summary[2].buy_signals and not p.summary[3].buy_signals %}两条无信号曲线重合在净值 1 和净收益 0 处。{% endif %}</p>
 <nav><a href="{{ p.year }}_nav.csv">下载每日净值</a><a href="{{ p.year }}_distribution.csv">下载逐股排序</a><a href="#detail">查看单笔触发原因</a></nav>
 <h3>买卖信号与执行</h3>
 <div class="scroll" tabindex="0"><table><thead><tr><th>策略</th><th>触发股数</th><th>买入信号</th><th>买入成交</th><th>卖出成交</th><th>拒单次数</th><th>涨停拒买</th><th>跌停拒卖</th><th>零成交账户</th><th>期末持仓账户</th></tr></thead>
 <tbody>{% for r in p.summary %}<tr><td>{{ names[r.strategy] }}</td>
 {% for k in ['triggered_accounts','buy_signals','buy_count','sell_count','rejection_count','limit_up_rejects','limit_down_rejects','zero_trades','final_positions'] %}<td>{{ r[k] }}</td>{% endfor %}</tr>{% endfor %}
 </tbody></table></div>
 <p class="note">拒单含停牌、开盘封板、资金不足等。卖单可能重试多次。期末尚无下一交易日的信号单列为“期末未执行”，不计拒单。持仓按期末账本估值，不强平。</p>
</section>
{% endfor %}
<section id="detail">
 <h2>逐股结果与交易记录</h2>
 <nav><a href="accounts.csv">逐股账户 CSV</a><a href="signals.csv">信号、拒单与成交 CSV</a><a href="closed_trades.csv">平仓明细 CSV</a></nav>
 <p class="note">按年份、策略和代码关联各表。信号表保留原始信号日及每次开盘尝试。CSV 的收益、回撤、胜率和百分位为小数，金额单位为元。</p>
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
 <h2>规则、来源和验证边界</h2>
 <p><a href="https://github.com/hxl-make/a-share-quant/issues/13#issuecomment-7653955224">回测前锁定的参数与判据</a>　·　
 <a href="https://github.com/LisonEvf/finance-skills/blob/main/skills/yanchixia-short-term/SKILL.md">燕赤霞体系公开整理</a>　·　
 <a href="https://www.tgb.cn/a/2wXqFEk67B0">安心猿原帖</a></p>
 <p>公开材料提供待验证的形态。原文依赖的盘口、分时、竞价、席位和主观龙头判断无法从日线恢复。延迟到次日可能错过行情，也可能避开失败的盘中突破。日线无法验证排队和冲击成本，成交仍可能偏乐观。</p>
 <p>只看年内截至信号日的连续交易日。形态窗口须非 ST、无停牌，价量与参考昨收为正且累计复权因子不变。以参考昨收按引擎计算主板 ±10% 边界。首板为前日收盘未涨停、当日收盘涨停且非一字。</p>
 <ol>
  <li><b>首板次日跟随</b>。首板收盘价不超过 20 元才触发。省略盘中强弱、半年涨停史与市值评分，无法确认次日接力质量。</li>
  <li><b>N 字再封板</b>。首板后 3 至 9 个交易日均未收盘涨停，最低价守住首板最高价，至少一天收跌，平均成交量低于首板。紧接一日收盘再涨停才触发。优先最近首板。</li>
  <li><b>断板反弹</b>。断板前连续 3 天涨停且不全是一字。断板日收盘未触及涨跌停，振幅至少 5%，成交量高于前日。次日收盘高于当日开盘、断板收盘及断板日高低价中点，才确认反弹。</li>
 </ol>
 <p>三套新策略只在空仓时发买单，下一交易日开盘尝试一次，按信号日净值的 40% 买入。收盘较可比入场价跌至少 5% 或持满 3 个交易日（买入日计入）即发清仓指令。基线为 MA5 上穿 MA20 买入 50%，下穿或收盘止损 8% 清仓。</p>
 <p>同一账本执行 T+1、100 股一手、成交日费用和 1 tick 不利滑点，价格限制在当日涨跌停范围。停牌拒单，涨停开盘拒买，跌停开盘拒卖。卖单延续到可卖开盘或区间结束，持有时间可能超过计划。</p>
 <p><b>预登记判据</b>。每种候选须在两期均同时严格超过均线基线的盈利账户比例、扣费平仓胜率和平均净收益。没有平仓时无法判断胜率。样本少或市场风格不同，均会限制结果的外推。</p>
</section>
<footer>日线研究 · 每股独立 100,000 元 · 不涉及实盘。查看图表与检索无需联网，来源链接需要网络。</footer>
</main>
<script>
(() => {
const tables={{ tables|tojson }}, names={{ names|tojson }};
const headers={
 accounts:['代码与名称','年份','策略','状态','净收益','最大回撤','平仓胜率','成交笔数','费用','期末净值','买入信号','首次触发','首次触发或排除原因'],
 signals:['代码与名称','年份','策略','执行结果','信号日','方向','执行日','尝试序号','成交股数','原始开盘','成交价','费用','触发条件和拒单明细'],
 closed:['代码与名称','年份','策略','买入日','卖出日','股数','买入成本','卖出净额','计入分红','净损益','净收益']
};
const labels={success:'成功',skipped:'跳过',failed:'失败',filled:'成交',rejected:'拒单',end:'期末未执行'};
const el=id=>document.getElementById(id);
const year=el('year'), strategy=el('strategy'), state=el('state'), query=el('query');
const list=el('rows'), tabs=el('tabs').querySelectorAll('button');
const money=x=>x===''?'—':Number(x).toFixed(2);
const pct=x=>x===''?'—':(Number(x)*100).toFixed(2)+'%';
let mode='accounts', page=0, matches=[], size=25;
function cells(r) {
 const common=[r[2]+' '+r[3],r[0],names[r[1]]];
 if(mode==='accounts')return [...common,labels[r[4]],pct(r[5]),pct(r[6]),pct(r[7]),r[8],money(r[9]),money(r[10]),r[11],r[12],r[13]||r[14]];
 if(mode==='signals')return [...common,labels[r[4]],r[5],r[6]==='BUY'?'买':'卖',r[7],r[8],r[9],money(r[10]),money(r[11]),money(r[12]),r.slice(13).filter(Boolean).join(' · ')];
 return [...common,...r.slice(4,7),...r.slice(7,11).map(money),pct(r[11])];
}
function render(){
 const start=page*size;
 list.querySelector('tbody').replaceChildren();
 for(const r of matches.slice(start,start+size)){
   const tr=list.querySelector('tbody').insertRow();
   for(const v of cells(r))tr.insertCell().textContent=v||'—';
   if(mode!=='closed')tr.lastChild.className='wrap';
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
 tabs.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tab===mode)));
 const head=list.querySelector('thead');head.replaceChildren();
 const tr=head.insertRow();
 for(const title of headers[mode]){const th=document.createElement('th');th.textContent=title;tr.append(th)}
 state.replaceChildren(new Option('全部状态',''));
 state.hidden=mode==='closed';
 for(const k of (mode==='accounts'?['success','skipped','failed']:['filled','rejected','end']))state.add(new Option(labels[k],k));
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
