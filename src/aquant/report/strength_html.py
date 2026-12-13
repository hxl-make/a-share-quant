"""#31 只取全池强度前五的短线轮动。将复核所需明细嵌入静态网页，双击即可离线浏览。"""

import csv
import json
from decimal import Decimal
from pathlib import Path
from statistics import mean, median


NAMES = {
    "ma_anchor_break": "前高突破",
    "rot_reclaim": "放量收复",
    "strong_break": "突破领先",
    "strong_trend": "多日领涨",
    "strong_reclaim": "反攻领先",
}
REFERENCE = "ma_anchor_break"
CANDIDATES = tuple(k for k in NAMES if k.startswith("strong_"))


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _comparison(base, candidate):
    """每期用实际分值和整数交叉乘积比较。无平仓时不能通过。"""
    if Decimal(base["initial_cash"]) != Decimal(candidate["initial_cash"]):
        raise ValueError("本金不同，不能按期末权益裁决。")
    n, m = int(base["closed"]), int(candidate["closed"])
    return [
        Decimal(candidate["end_equity"]) > Decimal(base["end_equity"]),
        min(n, m) > 0 and int(candidate["wins"]) * n > int(base["wins"]) * m,
    ]


def _prior_groups(records, yr):
    """按旧平仓的净利分组。这里的特征只用于说明选题，不进入新信号。"""
    groups = []
    for key, name in (("top", "最高 5%"), ("middle", "中间组"), ("bottom", "最低 5%")):
        rows = [r for r in records if r["year"] == yr and r["bucket"] == key]
        entry = {"name": name, "size": len(rows)}
        for field in ("ret", "r5", "above", "amount", "vs", "up5", "cost_rate"):
            calc = mean if field in ("up5", "cost_rate") else median
            entry[field] = str(calc(Decimal(r[field]) for r in rows))
        groups.append(entry)
    return groups


def write_html(folder: Path):
    folder = Path(folder)
    data = {}
    controls = {
        REFERENCE: _read(folder / "inputs" / "portfolio21.csv"),
        "rot_reclaim": _read(folder / "inputs" / "rotation29.csv"),
    }
    prior = _read(folder / "inputs" / "prior29.csv")
    totals = _read(folder / "summary.csv")
    for yr in ("2025", "2026"):
        inputs = _read(folder / "inputs" / f"{yr}.csv")
        summary = {r["strategy"]: r for r in totals if r["year"] == yr}
        if summary.keys() != NAMES.keys():
            raise ValueError(f"{yr} 年未取得五组结果。")
        for key, records in controls.items():
            old = next(r for r in records if r["year"] == yr and r["strategy"] == key)
            if any(Decimal(old[k]) != Decimal(summary[key][k])
                   for k in ("end_equity", "wins", "closed", "fees", "trades")):
                raise ValueError(f"{yr} 年 {key} 和登记对照不符。")
        data[yr] = dict(
            passed={k: _comparison(summary[REFERENCE], summary[k]) for k in CANDIDATES},
            summary=summary,
            prior=_prior_groups(prior, yr),
            inputs=[{k: r[k] for k in ("code", "name", "status", "reason_detail")} for r in inputs],
        )
    # 成交、挤出、拒单和末日信号均从订单筛选。金额及完整因子保留在原始 CSV。
    for kind in ("daily", "holdings", "orders", "dividends", "closed", "monthly", "leaders"):
        with (folder / f"{kind}.csv").open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            fields = next(reader)
            if fields[:2] != ["year", "strategy"]:
                raise ValueError(f"{kind} 表头不符合预期。")
            selected = list(range(1, len(fields)))
            if kind == "orders":
                selected = [i for i in selected if i <= fields.index("slippage")
                            or fields[i] in ("strength", "pool_rank", "pool_size", "up5")]
            for group in data.values():
                group[kind] = [[fields[i] for i in selected]]
            for row in reader:
                data[row[0]][kind].append([row[i] for i in selected])
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    names = json.dumps(NAMES, ensure_ascii=False)
    path = folder / "index.html"
    path.write_text(_HTML.replace("__NAMES__", names).replace("__DATA__", payload),
                    encoding="utf-8", newline="\n")
    return path


_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>只买最强档，能否覆盖交易成本？ · A 股短线轮动</title>
<style>
*{box-sizing:border-box}
:root{--ink:#152f45;--dim:#506879;--rule:#d9e3e8;--aqua:#006c65;--cloud:#eff5f7}
body{margin:0;background:#f1f5f7;color:var(--ink);font:14px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{width:min(1360px,94%);margin:24px auto 40px}
h1,h2,p,h3{margin:0}h1{font-size:clamp(23px,3.5vw,32px);letter-spacing:-.4px}h2{font-size:18px}h3{font-size:14px}
small,.note,footer{color:var(--dim);font-size:13px}
.flex,header,.tabs,nav{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header,.spread{justify-content:space-between}
.stamp{font-size:12px;color:var(--aqua);letter-spacing:1.7px;font-weight:700}
.stamp:before{content:"";display:inline-block;background:var(--aqua);height:9px;width:9px;margin-right:8px}
button,input,select{font:inherit;border:1px solid #c7d6df;padding:6px 12px;border-radius:7px;background:white;color:inherit;max-width:100%}
button,select{cursor:pointer}button:disabled{opacity:.45;cursor:default}
button:hover:not(:disabled){border-color:var(--aqua);color:var(--aqua)}
button[aria-pressed=true],button[aria-pressed=true]:hover{color:white;background:var(--ink);border-color:var(--ink)}
:focus-visible{outline:3px solid #258bd2;outline-offset:2px}
.banner{margin:16px 0 14px;background:#12364c;color:white;padding:16px 22px;border-radius:12px}
.banner strong{font-size:19px;color:#b8f3e2}.banner p{font-size:13px;color:#deedf3}
.banner b{font-size:14px;border-left:1px solid #53707f;padding:3px 17px}
.hero{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(405px,1fr);gap:14px}
article,section{background:#fff;border:1px solid var(--rule);padding:17px 20px;border-radius:12px;min-width:0}
section{margin-top:14px}
#chart{width:100%;height:248px;cursor:crosshair;display:block;touch-action:pan-y}
#chart text{font:12px "Segoe UI",sans-serif;fill:#50687a}
#chart polyline{stroke-linecap:round;stroke-linejoin:round;fill:none;stroke-width:2.2}
#legend{display:flex;justify-content:space-between;gap:4px;flex-wrap:wrap;margin:8px 0}
#legend button{font-size:12px;border:0;padding:2px 5px;background:#fff;text-align:left;font-weight:600}
#legend button span{display:block;font-size:15px;font-weight:650}
#legend button.off{text-decoration:line-through;opacity:.55}
.code:before{content:"";display:inline-block;vertical-align:middle;width:15px;border-top:3px solid;margin-right:6px}
#asof{padding:4px 7px;font-weight:600}
#inspect{background:#e4f5f2;border:none;color:#005d56}
#single{background:var(--cloud);border-radius:7px;padding:10px 12px;margin-top:14px}
.ok,.fail{font-size:12px;color:#00645d;background:#dcf3ec;border-radius:5px;padding:2px 6px;display:inline-block}
.fail{color:#91390f;background:#fcecdf}
.scroll{overflow:auto;margin:12px 0}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:13px}
th,td{padding:8px 9px;border-bottom:1px solid #e7edef;text-align:right}
th{font-weight:600;background:var(--cloud);color:#415971}
td:first-child,th:first-child{text-align:left}tbody tr:hover{background:#f4f9fb}tr:last-child td{border-bottom:0}
#checks th,#checks td{padding:9px 5px}
#checks td:nth-child(2),#metrics td:nth-child(2),#costs td:nth-child(4){font-weight:650}
#prior tr>*:first-child,#selection tr>*:first-child,#expectation tr>*:first-child,#idle tr>*:first-child{position:sticky;left:0;background:white}
#prior tr>th:first-child,#selection tr>th:first-child,#expectation tr>th:first-child,#idle tr>th:first-child{background:var(--cloud)}
#selection button{font-weight:600;padding:3px 8px;color:var(--aqua)}
#expectation td:nth-child(4),#expectation td:nth-child(5){font-weight:650}
.rules{display:flex;flex-wrap:wrap;gap:8px 18px;margin:12px 0}.rules span{font-weight:600}
#byExit button{padding:3px 7px}#byExit td{line-height:1.9}
#leadersOnDay{background:var(--cloud);border:none;color:var(--ink)}
nav{margin:14px 0 10px;gap:6px}nav button{padding:4px 9px}
#search{width:min(300px,100%)}#download{margin-left:auto}
#records .scroll{max-height:570px}#records th{position:sticky;top:0}
#records th,#records td{text-align:left}
#records td.long{white-space:normal;min-width:235px;max-width:440px}
#records td.n{text-align:right}
#pager{margin-top:12px}
footer{padding:15px 3px}a{color:#14618d;text-underline-offset:3px}
details{margin-top:10px}summary{cursor:pointer;font-weight:600}
#matrix button{padding:4px 6px;border:0;background:transparent;text-decoration:underline;text-underline-offset:3px}
#matrix td{padding:3px 4px}
#matrix tr>*:first-child,#metrics tr>*:first-child,#costs tr>*:first-child,#checks tr>*:first-child,#audit tr>*:first-child{position:sticky;left:0;background:white}
#matrix tr>th:first-child,#metrics tr>th:first-child,#costs tr>th:first-child,#checks tr>th:first-child,#audit tr>th:first-child{background:var(--cloud)}
@media(max-width:1080px){.hero{grid-template-columns:100%;gap:12px}}
@media(max-width:640px){main{margin-top:12px}article,section,.banner{padding:13px}#chart{height:205px}
.banner b{border:none;padding:0}.banner #totals{width:100%;justify-content:space-between;font-size:12px}
#totals b{font-size:12px}#legend button{font-size:11px}th,td{padding:6px 7px}.note{font-size:12px}}
</style>
</head>
<body>
<main>
<div id="overview">
<header>
 <div><div class="stamp">A 股策略研究　/　实验 31</div>
 <h1>只买最强档，能否覆盖交易成本？</h1>
 <p class="note">每组独立账户 100 万元　·　候选只看全池前 5 名　·　单只预算 20%　·　正常持有 1 至 3 个交易日</p></div>
 <div class="tabs"><button data-year="2025">2025 全年</button><button data-year="2026">2026 年 1–11 月</button></div>
</header>
<div class="banner flex spread"><div><strong id="verdict"></strong><p>两期净收益、平仓胜率均须严格超过 #21 前高突破，四项全过才成立。</p></div><div class="flex" id="totals"></div></div>
<div class="hero">
 <article>
  <div class="flex spread"><h2>组合净值</h2><small id="period"></small></div>
  <div id="legend"></div>
  <svg id="chart" role="slider" aria-label="按交易日查看组合净值" aria-valuemin="0" tabindex="0"></svg>
  <div class="flex spread"><select id="asof" aria-label="选择交易日"></select><small>图例切换曲线，点图锁定日期</small><button id="leadersOnDay">当日前五 →</button><button id="inspect">当日持仓 →</button></div>
 </article>
 <article>
  <div class="flex spread"><h2>本期比较</h2><small id="pool"></small></div>
  <div class="scroll"><table id="checks"></table></div>
  <p class="note">按未舍入值比较，持平或没有平仓均不通过。胜率只计扣费后净利为正的平仓，净收益含期末持仓及应收股息。</p>
  <div id="single" class="note">#21 前高突破和 #29 放量收复各限 10 只、单只预算 10%。放量收复只作对照。候选组最多持有 5 只，业绩差异同时受到选股和仓位的影响。</div>
 </article>
</div>
</div>
<section id="expect">
 <div class="flex spread"><h2>平均每笔赚了多少</h2><small>只计已平仓交易　·　按笔等权</small></div>
 <div class="scroll"><table id="expectation"></table></div>
 <p class="note">各笔毛收益率减去往返成本率得到净收益率，分母均为含买入费用的归属成本。往返成本包括买卖两侧的费用及实际滑点。每笔等权，不同仓位下平均净收益率与账户总收益可能异号。</p>
</section>
<section id="selection">
 <div class="flex spread"><h2>从全池前五到实际买入</h2><a href="ranks.csv" download>全池逐日排名 CSV</a></div>
 <div class="rules" id="rules"></div>
 <p class="note">先排全池，再判断形态和持仓。已持有、条件不符、拒单或满仓都不递补第六名。点击表内数字查看明细。</p>
 <div class="scroll"><table id="flow"></table></div>
 <p class="note">形态通过数包含已持有的股票。通过数减去其中已持有数即为排队数，含末日新单。全池强度相同时先取当日成交额大的股票，再按代码升序排列。<a href="leaders.csv" download>前五判定 CSV</a></p>
</section>
<section id="metrics">
 <div class="flex spread"><h2>持仓节奏与交易结果</h2><a href="summary.csv" download>汇总 CSV</a></div>
 <div class="scroll"><table id="pace"></table></div>
 <div class="scroll"><table id="risk"></table></div>
 <div class="scroll"><table id="idle"></table></div>
 <p class="note">空仓按当日收盘无持股统计。全期口径包含预热，另列至少一只股票满足 21 日有效窗口的交易日。两个对照也按同一组日期计算有效日空仓率。</p>
 <p class="note">持有日数按实际卖出与买入之间经过的交易日计算，隔日卖出计 1 日。停牌、跌停或股份尚未解锁都可能延长持有。三天期限仅适用于短线组。换手倍数按买卖成交总额的一半除以日均收盘权益，未年化。单笔极值按金额和收益率分别统计。</p>
</section>
<section id="costs">
 <div class="flex spread"><h2>组合毛收益与成本</h2><small>全期成交路径固定　·　单位为元</small></div>
 <div class="scroll"><table id="cost"></table></div>
 <div class="scroll"><table id="fee"></table></div>
 <p class="note">毛损益按实际净损益加回全部显性费用和成交滑点计算，包含未平仓买入已付成本。费用为佣金、过户费和印花税之和，总成本还含滑点。毛损益非正时占毛利的比例不适用，用横线表示。这里没有重跑免成本策略。</p>
</section>
<section id="exits">
 <div class="flex spread"><h2>发出卖单后，实际赚了多少</h2><a href="closed.csv" download>平仓 CSV</a></div>
 <p class="note">点击分类中的数字查看对应平仓。每格为盈利笔数 / 平仓笔数，下方是这类交易合计净损益（元）。止盈与止损只表示收盘时发单的原因，下一次开盘可能跳空，卖单也可能被拒。</p>
 <div class="scroll"><table id="byExit"></table></div>
 <p id="delays" class="note"></p>
</section>
<section id="months">
 <div class="flex spread"><h2>每月买入多少只不同股票</h2><a href="monthly.csv" download>月度 CSV</a></div>
 <div class="scroll"><table id="matrix"></table></div>
 <p class="note">颜色越深，月内实际买入的不同股票越多。点击数字查看当月买入成交。同股月内多次买入只计一只，现金空置时不补仓。</p>
</section>
<section id="audit">
 <div class="flex spread"><h2>全池扫描与排队核对</h2><small id="samples"></small></div>
 <div class="scroll"><table id="auditTable"></table></div>
 <p class="note">扫描量按全池股票数乘交易日计，含预热及已持仓股票。买入差额等于全部买入信号减成交、满仓挤出、拒单和末日新单，正常应为零。卖出拒单按尝试次数统计，待卖占用名额直到归零。已核对 <a href="inputs/portfolio21.csv">#21</a> 和 <a href="inputs/rotation29.csv">#29</a> 对照的期末权益、笔数、胜笔和显性费用。</p>
</section>
<section id="prior">
 <div class="flex spread"><h2>为什么检验强势股</h2><a href="inputs/prior29.csv" download>#29 旧平仓特征 CSV</a></div>
 <p class="note">旧试验中，亏损最大的交易也常发生在强势股上。按本期三种旧短线策略的单笔净利金额排序，首尾各取 5% 并向上取整。以下是买入信号日的特征，只用于提出假设。</p>
 <div class="scroll"><table id="history"></table></div>
 <p class="note">上涨天数和成本率取算术平均，其余特征取中位数。前高指此前 20 日最高可比收盘，额比为当日成交额除以此前 20 日均额。多策略可能重复买入同一只股票。</p>
</section>
<section id="records">
 <div class="flex spread"><h2>逐笔与逐日复核</h2><a href="orders.csv" download>全部订单及指标 CSV</a></div>
 <p id="hint" class="note"></p>
 <nav aria-label="数据表"></nav>
 <div class="flex" id="tools">
  <select id="strategy" aria-label="策略"><option value="all">全部策略</option></select>
  <select id="kind" aria-label="交易分类"></select>
  <input type="search" placeholder="搜索日期、代码、名称或原因" aria-label="搜索记录" id="search">
  <button id="specific" hidden></button><button id="reset">重置</button><a download id="download">原始 CSV</a>
 </div>
 <div class="scroll"><table><thead id="columns"></thead><tbody id="rows"></tbody></table></div>
 <div id="pager" class="flex spread"><span id="count" aria-live="polite"></span>
  <div class="flex"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div></div>
</section>
<footer>
 <b>解读限制</b>　2025 年股票池有事后选股和幸存者偏差。2026 年沪深 300 可比样本与前期流动性不同，且已多次观察。集中仓位会放大个股风险。缺少逐日历史行业成分，未以板块标签代替强度。免费日线无法验证开盘排队、盘中价格顺序及真实冲击成本。结果描述特定资金、名额和排队规则下的一条历史路径。
 <details><summary>买入、退出及执行规则</summary>
 <p>三个候选均要求含当日在内连续 21 日有效，无 ST 或停牌，可比收盘、成交量、成交额、累计因子均为正。可比收盘按当时已知因子对齐。突破领先要求今日收盘超过此前 20 日最高收盘，成交额不低于此前 20 日均额的 1.5 倍。多日领涨要求五日涨幅为正且至少三日收涨，今日收盘突破前高，成交额超过此前 20 日均额。反攻领先要求昨日跌至少 3%，今日收盘超过前日收盘且成交额高于昨日。</p>
 <p>短线组自买入当日收盘检查，依次按收盘较可比买价下跌至少 3%、上涨至少 5%、低于昨收且低于 5 日均线、第 3 个持仓交易日到期发出清仓单。前高突破组合继续按原死叉及 8% 止损规则退出。</p>
 <p>各策略每期独立空仓起算。收盘判断，候选按强度顺序排队，对照按当日成交额降序、同额代码升序。次日开盘先卖再买，100 股整手，T+1 可卖，双边各 1 tick 不利滑点并受价格边界约束。买单未成交不顺延，卖出受阻重试。期末按收盘估值不强平。</p>
 </details>
</footer>
<noscript>启用浏览器 JavaScript 后可查看交互图表，或查看同目录中的 CSV。</noscript>
</main>
<script>
'use strict';
const data=__DATA__,names=__NAMES__;
const $=id=>document.getElementById(id),keys=Object.keys(names),candidates=keys.slice(2);
const colors=['#55728f','#bc5708','#006d65','#7044b4','#c62e5b'];
const num=(v,n=2)=>Number(v).toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n});
const count=v=>num(v,0),pct=v=>num(v*100)+'%',signed=v=>(v>0?'+':'')+num(v);
const fmt=(f,v)=>(v===''||v===undefined)?'—':f(v);
const label=k=>'<b class="code" style="color:'+colors[keys.indexOf(k)]+'">'+names[k]+'</b>';
const measures={strong_break:'较前高涨幅',strong_trend:'近五日涨幅',strong_reclaim:'当日涨幅'};
$('rules').innerHTML=candidates.map(k=>'<span>'+label(k)+'　'+measures[k]+'</span>').join('');
const points=k=>Object.values(data).flatMap(g=>g.passed[k]).filter(Boolean).length;
const passed=candidates.filter(k=>points(k)===4);
$('verdict').textContent=passed.length?passed.map(k=>names[k]).join('、')+'通过两期检验':'三个强信号候选均未通过两期检验';
$('totals').innerHTML=candidates.map(k=>'<b>'+names[k]+'　'+points(k)+'/4</b>').join('');
for(const k of keys){
  $('strategy').add(new Option(names[k],k));
  const b=document.createElement('button');
  b.className='code';b.style.color=colors[keys.indexOf(k)];b.title='显示或隐藏曲线';
  b.innerHTML=names[k]+'<span id="nav_'+k+'"></span>';
  b.onclick=()=>{
    if(hidden.has(k))hidden.delete(k);
    else if(hidden.size<keys.length-1)hidden.add(k);
    b.classList.toggle('off',hidden.has(k));draw();
  };
  $('legend').append(b);
}
const hidden=new Set();
let year,group,series,lines,index,universe,pinned=false;
function drawTable(id,cols){
  const head=cols.map(([s])=>'<th>'+s+'</th>').join('');
  const rows=keys.map(k=>{
    const row=group.summary[k];
    const cells=cols.map(([,f,format=num])=>'<td>'+(typeof f==='function'?f(row):fmt(format,row[f]))+'</td>');
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'</tr>';
  });
  $(id).innerHTML='<thead><tr><th>策略</th>'+head+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
}
function drawMonths(){
  const months=[...new Set(group.monthly.map(r=>r.month))].sort();
  const peak=Math.max(1,...group.monthly.map(r=>+r.unique_buys));
  $('matrix').innerHTML='<thead><tr><th>策略</th>'+months.map(m=>'<th>'+Number(m.slice(-2))+' 月</th>').join('')+
    '</tr></thead><tbody>'+keys.map(k=>'<tr><td>'+label(k)+'</td>'+months.map(m=>{
      const r=group.monthly.find(row=>row.strategy===k&&row.month===m);
      const val=+r.unique_buys,bg=val?(.04+.30*val/peak):0;
      return '<td style="background:rgba(0,145,123,'+bg+')"><button data-month="'+m+'" data-key="'+k+
        '" title="'+names[k]+' '+m+' · 买入 '+r.buys+' 笔 · 净收益 '+pct(r.net_return)+'">'+count(val)+'</button></td>';
    }).join('')+'</tr>').join('')+'</tbody>';
  $('matrix').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    $('strategy').value=b.dataset.key;$('search').value='';
    openTab('trades');$('kind').value='BUY';specific={key:'trade_date',prefix:b.dataset.month};
    filter();$('records').scrollIntoView();
  });
}
function drawExits(){
  const reasons={stop:'止损',take:'止盈',weak:'走弱',timeout:'到期'};
  const last=group.daily.at(-1).date;
  const head='<thead><tr><th>短线组</th>'+Object.values(reasons).map(r=>'<th>'+r+'</th>').join('')+
    '<th>卖出延迟</th><th>超期平仓</th><th>期末超期在手</th></tr></thead>';
  const details=[];
  const rows=keys.slice(1).map(k=>{
    const closed=group.closed.filter(r=>r.strategy===k);
    const late=closed.filter(r=>+r.hold_days>3);
    const open=group.holdings.filter(r=>r.strategy===k&&r.date===last&&+r.hold_days>3);
    const cells=Object.keys(reasons).map(key=>{
      const matches=closed.filter(r=>r.exit_type===key);
      const wins=matches.filter(r=>+r.net_pnl>0).length;
      const cents=matches.reduce((s,r)=>s+Math.round(+r.net_pnl*100),0);
      return '<td><button data-key="'+k+'" data-reason="'+key+'">'+wins+' / '+matches.length+
         '</button><br>'+signed(cents/100)+'</td>';
    });
    for(const r of [...late,...open]){
      const state=r.exit_date?r.exit_date+' 卖出，持有 '+r.hold_days+' 日':'至期末仍持有，已收盘 '+r.hold_days+' 日';
      details.push(names[k]+' · '+universe.get(r.symbol)+' '+r.symbol+' 于 '+r.entry_date+' 买入，'+state+'。');
    }
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'<td>'+closed.filter(r=>+r.delay_days>0).length+
      '</td><td>'+late.length+'</td><td>'+open.length+'</td></tr>';
  });
  $('byExit').innerHTML=head+'<tbody>'+rows.join('')+'</tbody>';
  $('delays').textContent='卖出延迟按未能在发出卖单后的首个交易日完成的平仓笔数统计。'+
    (details.join(' ')||'本期没有超过三日的平仓或期末持仓。');
  $('byExit').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    $('strategy').value=b.dataset.key;$('search').value='';
    openTab('closed');$('kind').value=b.dataset.reason;filter();$('records').scrollIntoView();
  });
}
function drawSelection(){
  const filters={all:'前五记录',qualified:'形态通过',held:'通过且已持有',queued:'排队',filled:'买成',
    squeezed:'挤出',rejected:'拒单',end:'末日新单'};
  const header=Object.values(filters).map(t=>'<th>'+t+'</th>').join('');
  const rows=candidates.map(k=>{
    const leaders=group.leaders.filter(r=>r.strategy===k);
    const passed=leaders.filter(r=>r.qualified==='1');
    const summary=group.summary[k];
    const counts=[leaders.length,passed.length,passed.filter(r=>r.held==='1').length,
      leaders.filter(r=>r.queued==='1').length,summary.buys,summary.squeezed,summary.rejected_buys,summary.end_buys];
    const cells=Object.keys(filters).map((f,i)=>'<td><button data-select="'+f+'" data-key="'+k+
      '" aria-label="'+names[k]+' '+filters[f]+' '+counts[i]+'">'+count(counts[i])+'</button></td>');
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'</tr>';
  });
  $('flow').innerHTML='<thead><tr><th>候选</th>'+header+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
  $('flow').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    const choice=b.dataset.select;
    $('strategy').value=b.dataset.key;$('search').value='';
    const table=({filled:'trades',squeezed:'squeezed',rejected:'rejected',end:'end'})[choice];
    openTab(table||'leaders');
    $('kind').value=table?(table==='squeezed'?'':'BUY'):(choice==='all'?'':choice);
    filter();$('records').scrollIntoView();
  });
}
function drawPrior(){
  const head=['旧平仓净利','笔数','日涨幅','五日涨幅','较前高','成交额（亿）','额比','五日上涨天数','往返成本率'];
  const rows=group.prior.map(r=>{
    const values=[r.name,count(r.size),pct(r.ret),pct(r.r5),pct(r.above),num(r.amount/1e8),num(r.vs),num(r.up5),pct(r.cost_rate)];
    return '<tr>'+values.map(v=>'<td>'+v+'</td>').join('')+'</tr>';
  });
  $('history').innerHTML='<thead><tr>'+head.map(v=>'<th>'+v+'</th>').join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
}
function changeYear(yr){
  year=yr;group=data[yr];
  universe=new Map(group.inputs.map(r=>[r.code,r.name]));
  if(!group.ready){
    for(const k of ['daily','orders','holdings','dividends','closed','monthly','leaders']){
      const [fields,...rows]=group[k];
      group[k]=rows.map(r=>Object.fromEntries(fields.map((s,i)=>[s,r[i]])));
    }
    group.ready=true;
  }
  document.querySelectorAll('[data-year]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.year===yr));
  series=keys.map(k=>group.daily.filter(r=>r.strategy===k));
  drawExits();
  drawSelection();drawPrior();
  const days=series[0];
  $('period').textContent=days[0].date+' — '+days.at(-1).date+'　·　'+days.length+' 个交易日';
  $('pool').textContent=(yr==='2026'?'沪深 300 可比股':'冻结股票池')+'　'+group.summary.ma_anchor_break.symbols+' 只';
  $('asof').replaceChildren(...days.map(d=>new Option(d.date,d.date)));
  const badge=(r,i)=>{
    const val=fmt(pct,r[i?'win_rate':'net_return']),v=group.passed[r.strategy];
    return v?'<span class="'+(v[i]?'ok':'fail')+'">'+(v[i]?'✓ ':'× ')+val+'</span>':val;
  };
  drawTable('checks',[['净收益',r=>badge(r,0)],['每笔胜率',r=>badge(r,1)],['本期',r=>{
    const v=group.passed[r.strategy];
    return v?v.filter(Boolean).length+' / 2':r.strategy===keys[0]?'#21 参照':'#29 对照';
  }]]);
  const preciseRate=v=>num(v*100,3)+'%';
  drawTable('expectation',[['平均毛收益率','mean_gross_rate',preciseRate],['平均往返成本率','mean_cost_rate',preciseRate],
    ['平均净收益率','expect_return',preciseRate],['平均净利（元）','expect_pnl',signed],
    ['盈利 / 平仓',r=>count(r.wins)+' / '+count(r.closed)],['胜率','win_rate',pct]]);
  drawTable('idle',[['持仓上限','slots',count],['单只预算','weight',pct],['空仓 / 全期',r=>r.empty_days+' / '+r.days],
    ['全期空仓率','empty_ratio',pct],['空仓 / 有效日',r=>r.empty_valid_days+' / '+r.valid_days],
    ['有效日空仓率','empty_valid_ratio',pct]]);
  drawTable('pace',[['平均持有天数','avg_hold'],['中位数','median_hold'],['最长','max_hold',count],
    ['隔日卖','overnight',count],['超过 3 日','overdue',count],['成交笔数','trades',count],
    ['盈利 / 平仓',r=>count(r.wins)+' / '+count(r.closed)],['买过的股票','unique_buys',count],
    ['单边换手',r=>num(r.turnover)+' 倍'],['平均持仓数','avg_positions'],['资金使用率','avg_usage',pct]]);
  drawTable('risk',[['最大回撤','max_drawdown',pct],['期末权益','end_equity'],['期末持仓数','end_positions',count],
    ['单笔最高净利','best_pnl',signed],['单笔最低净利','worst_pnl',signed],
    ['单笔最高收益','best_return',pct],['单笔最低收益','worst_return',pct],['买入金额','buy_amount'],['卖出金额','sell_amount']]);
  drawTable('cost',[['毛收益','gross_return',pct],['毛损益','gross_pnl',signed],['净收益','net_return',pct],
    ['净损益','net_pnl',signed],['总成本','costs'],['占本金','cost_ratio',pct],['费用 / 毛利','fee_share',pct],['总成本 / 毛利','cost_share',pct]]);
  drawTable('fee',[['佣金','commission'],['过户费','transfer_fee'],['印花税','stamp_tax'],['显性费用合计','fees'],['实际滑点','slippage']]);
  drawMonths();
  const n=k=>group.inputs.filter(r=>r.status===k).length;
  $('samples').textContent='冻结清单 '+group.inputs.length+' 只　·　纳入 '+n('success')+'　·　跳过 '+n('skipped')+'　·　失败 '+n('failed');
  drawTable('auditTable',[['扫描天数','scan_days',count],['扫描量','scanned',count],['买入信号','buy_signals',count],
    ['买成','buys',count],['挤出','squeezed',count],['买拒单','rejected_buys',count],['末日买','end_buys',count],
    ['买入差额',r=>count(r.buy_signals-r.buys-r.squeezed-r.rejected_buys-r.end_buys)],['卖成','sells',count],
    ['卖拒单','rejected_sells',count],['末日卖','end_sells',count]]);
  index=days.length-1;pinned=false;
  draw();reset();
}
const svg=$('chart');
let left,x,y;
function draw(){
  const w=svg.clientWidth,h=svg.clientHeight,right=w-15,bottom=h-28;
  left=45;
  const values=series.filter((_,j)=>!hidden.has(keys[j])).flat().map(d=>Number(d.nav));
  const low=Math.min(1,...values),high=Math.max(1,...values);
  const target=Math.max((high-low)/5,.001),unit=10**Math.floor(Math.log10(target));
  const step=[1,1.5,2,2.5,5,10].find(v=>v*unit>=target)*unit;
  const min=Math.floor((low-1)/step),max=Math.max(min+1,Math.ceil((high-1)/step));
  const days=series[0];
  x=i=>left+(right-left)*i/Math.max(days.length-1,1);
  y=v=>12+(bottom-12)*(max-(v-1)/step)/(max-min);
  let body='';
  for(let i=min;i<=max;i++){
    const v=1+i*step,yy=y(v);
    body+=`<line x1="${left}" x2="${right}" y1="${yy}" y2="${yy}" stroke="${i?'#e3e9ee':'#9db1be'}"/>
      <text x="${left-8}" y="${yy+4}" text-anchor="end">${v.toFixed(step<.01||step===.025||step===.015?3:2)}</text>`;
  }
  let previous=-100;
  days.forEach((d,i)=>{
    if((!i||days[i-1].date.slice(5,7)!==d.date.slice(5,7))&&x(i)-previous>44){
      body+=`<text x="${x(i)}" y="${h-7}" text-anchor="middle">${Number(d.date.slice(5,7))}月</text>`;
      previous=x(i);
    }
  });
  body+='<line id="guide" y1="12" y2="'+bottom+'" stroke="#89a2b0" stroke-dasharray="4 3"/>';
  series.forEach((rows,j)=>{
    const points=rows.map((r,i)=>x(i)+','+y(r.nav)).join(' ');
    body+=`<polyline style="display:${hidden.has(keys[j])?'none':'inline'}" stroke-dasharray="${['4 3','','','7 3','2 3'][j]}" points="${points}" stroke="${colors[j]}"/>
    <circle r="4" stroke-width="2" stroke="${colors[j]}" fill="white"/>`;
  });
  svg.innerHTML=body;
  svg.setAttribute('aria-valuemax',days.length-1);
  lines=svg.querySelectorAll('circle');
  show(index);
}
function show(i){
  index=Math.min(series[0].length-1,Math.max(0,i));
  $('asof').selectedIndex=index;
  for(const attr of ['x1','x2']) $('guide').setAttribute(attr,x(index));
  lines.forEach((point,j)=>{
    const v=Number(series[j][index].nav);
    point.setAttribute('cx',x(index));
    point.setAttribute('cy',y(v));
    point.style.display=hidden.has(keys[j])?'none':'inline';
    $('nav_'+keys[j]).textContent=v.toFixed(4);
  });
  svg.setAttribute('aria-valuenow',index);
  svg.setAttribute('aria-valuetext',series[0][index].date+' '+keys.map(k=>names[k]+' '+$('nav_'+k).textContent).join(' '));
}
$('asof').onchange=e=>{pinned=true;show(e.target.selectedIndex)};
const follow=e=>show(Math.round((e.clientX-svg.getBoundingClientRect().left-left)*
    (series[0].length-1)/(svg.clientWidth-left-15)));
svg.onpointermove=e=>{if(!pinned)follow(e)};
svg.onpointerdown=e=>{follow(e);pinned=!pinned};
svg.onkeydown=e=>{
  if(e.key==='Escape'){pinned=false;return}
  if(e.key==='Enter') return $('inspect').click();
  const next={ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:series[0].length-1}[e.key];
  if(next!==undefined){e.preventDefault();pinned=true;show(next)}
};
window.addEventListener('resize',draw);
const labels={
  strength:'信号强度',pool_size:'有效池股数',pool_rank:'全池排名',up5:'五日上涨天数',cost_rate:'往返成本率',
  gross_rate:'毛收益率',qualified:'形态通过',held:'已持有',queued:'排队',close_t:'当日收盘',c1:'昨收',
  c2:'前日收盘',c5:'五日前收盘',high20:'此前 20 日前高',avg_amount:'此前 20 日均额',prev_amount:'昨日成交额',
  hold_days:'持有日数',entry_date:'买入日',exit_date:'卖出日',entry_price:'买入价',exit_price:'卖出价',
  entry_signal:'买入信号日',exit_signal:'卖出信号日',entry_rank:'排队顺序',entry_quantity:'买入股数',
  entry_reason:'入场理由',exit_type:'退出类型',exit_reason:'卖出理由',entry_cost_total:'归属成本',
  exit_proceeds_net:'卖出净款',dividend_income:'归属股息',delay_days:'延迟日数',raw_open:'开盘价',slippage:'滑点金额',
  month:'月份',unique_buys:'买入股票数',fees:'费用',turnover:'换手倍数',end_equity:'月末权益',
  strategy:'策略',date:'交易日',signal_date:'信号日',trade_date:'执行日',symbol:'股票',side:'方向',rank:'排队顺序',
  signal_amount:'信号日成交额（元）',trigger:'条件',reason:'信号原因',detail:'处理说明',quantity:'股数',
  fill_price:'成交价',amount:'成交额',total_fee:'费用',cash_after:'成交后现金',position_after:'成交后股数',
  net_pnl:'平仓净利',net_return:'净收益率',shares:'总股数',sellable:'可卖',close:'估值价',
  market_value:'市值',suspended:'停牌',cash:'现金',receivable:'应收',equity:'总权益',nav:'净值',
  drawdown:'回撤',positions:'持仓数',usage:'使用率',paid:'到账',entitled:'新增应收',buys:'买成',sells:'卖成',
  squeezed:'挤出',record_date:'登记日',ex_date:'除权日',pay_date:'派息日',settled_date:'到账日',
  shares_entitled:'登记股数',cash_div_per_share:'每股派息',gross_cash_amount:'现金分红',bonus_shares:'送转股',
  code:'代码',name:'名称',status:'样本状态',reason_detail:'原因',commission:'佣金',transfer_fee:'过户费',
  stamp_tax:'印花税',bonus_ratio:'送转比例',share_listing_date:'新增股份上市日'
};
const cols='strategy signal_date trade_date symbol side rank trigger strength pool_rank pool_size up5';
const tabs={
  closed:['平仓配对','strategy symbol entry_date exit_date hold_days net_pnl net_return strength pool_rank pool_size up5 gross_rate cost_rate fees slippage exit_reason entry_reason entry_price exit_price quantity entry_signal entry_rank exit_signal delay_days entry_quantity entry_cost_total exit_proceeds_net dividend_income'],
  leaders:['全池前五','date strategy symbol pool_rank pool_size strength qualified held queued up5 close_t c1 c2 c5 high20 signal_amount avg_amount prev_amount'],
  monthly:['月度轮动','strategy month unique_buys buys sells turnover fees slippage net_pnl net_return end_equity'],
  trades:['逐笔成交',cols+' quantity raw_open fill_price slippage total_fee net_pnl net_return reason amount cash_after position_after signal_amount commission transfer_fee stamp_tax','filled'],
  squeezed:['满仓挤出',cols+' signal_amount reason detail','squeezed'],
  rejected:['执行拒单',cols+' detail reason signal_amount','rejected'],
  end:['末日新信号','strategy signal_date symbol side rank trigger strength pool_rank pool_size up5 reason signal_amount','end'],
  holdings:['每日持仓','date strategy symbol entry_date hold_days shares sellable close market_value suspended'],
  daily:['每日账户','date strategy nav equity cash market_value receivable drawdown positions pool_size usage buys sells squeezed entitled paid'],
  dividends:['股息送转','strategy symbol record_date ex_date pay_date settled_date shares_entitled cash_div_per_share gross_cash_amount bonus_shares bonus_ratio share_listing_date'],
  inputs:['样本清单','code name status reason_detail']
};
const moneyFields='avg_amount prev_amount entry_price exit_price entry_cost_total exit_proceeds_net dividend_income raw_open slippage fees turnover end_equity signal_amount fill_price amount total_fee cash_after net_pnl market_value cash receivable equity paid entitled gross_cash_amount commission transfer_fee stamp_tax'.split(' ');
const rates=['net_return','drawdown','usage','gross_rate','cost_rate','strength'];
const flag={True:'是',False:'否',1:'是',0:'否'};
const dict={strategy:names,side:{BUY:'买',SELL:'卖'},trigger:{...names,break:'放量突破',dip:'缩量回踩',reclaim:'放量收复',golden:'金叉',extra:'突破',both:'重合',exit:'退出'},
 status:{success:'纳入',skipped:'跳过',failed:'失败'},suspended:flag,qualified:flag,held:flag,queued:flag};
function cell(k,v){
  if(v===''||v===undefined) return '—';
  if(k==='symbol') return v+' '+(universe.get(v)||'');
  if(dict[k]) return dict[k][v]??v;
  if(k==='strength') return num(v*100,4)+'%';
  if(['close_t','c1','c2','c5','high20'].includes(k)) return num(v,4);
  if(rates.includes(k)) return pct(v);
  if(moneyFields.includes(k)) return num(v);
  if(k==='nav') return num(v,4);
  return v;
}
let tab='closed',columns,visible,page,specific=null;
const pageSize=15;
function render(){
  const body=$('rows');
  body.replaceChildren();
  visible.slice(page*pageSize,(page+1)*pageSize).forEach(r=>{
    const row=body.insertRow();
    for(const k of columns){
      const td=row.insertCell();
      td.textContent=cell(k,r[k]);
      if(['reason','reason_detail','detail','entry_reason','exit_reason'].includes(k)) td.className='long';
      if(moneyFields.includes(k)||rates.includes(k)) td.className='n';
      if(k==='strategy') td.style.color=colors[keys.indexOf(r[k])];
    }
  });
  if(!visible.length){
    const td=body.insertRow().insertCell();
    td.colSpan=columns.length;
    td.textContent='没有符合条件的记录';
  }
  const pages=Math.ceil(visible.length/pageSize);
  $('count').textContent=year+' 年　·　共 '+count(visible.length)+' 条';
  $('page').textContent=(pages?page+1:0)+' / '+pages;
  $('prev').disabled=!page;
  $('next').disabled=page+1>=pages;
  body.closest('.scroll').scrollTop=0;
}
function filter(){
  $('specific').hidden=!specific;
  if(specific)$('specific').textContent=specific.prefix+' ×';
  const query=$('search').value.trim().toLowerCase(),key=$('strategy').value;
  const [,fields,status]=tabs[tab];
  columns=fields.split(' ');
  $('columns').innerHTML='<tr>'+columns.map(k=>'<th>'+(tab==='monthly'&&k==='net_pnl'?'月度净损益':labels[k])+'</th>').join('')+'</tr>';
  $('strategy').disabled=tab==='inputs';
  visible=group[status?'orders':tab].filter(r=>{
    if(status&&r.status!==status) return false;
    if(specific&&!r[specific.key].startsWith(specific.prefix))return false;
    const kind=$('kind').value;
    if(kind==='held'&&(r.held!=='1'||r.qualified!=='1'))return false;
    if(['qualified','queued'].includes(kind)&&r[kind]!=='1')return false;
    if(kind==='unqualified'&&r.qualified!=='0')return false;
    if(kind==='overnight'&&+r.hold_days!==1)return false;
    if(kind==='overdue'&&+r.hold_days<=3)return false;
    if(['BUY','SELL'].includes(kind)&&kind!==r.side)return false;
    if(['weak','stop','take','timeout'].includes(kind)&&kind!==r.exit_type)return false;
    if(r.strategy&&key!=='all'&&key!==r.strategy) return false;
    return !query||columns.some(k=>String(dict[k]?cell(k,r[k]):k==='symbol'?cell(k,r[k]):r[k]??'').toLowerCase().includes(query));
  });
  page=0;
  render();
}
function openTab(key){
  tab=key;specific=null;
  for(const option of $('strategy').options){
    option.disabled=tab==='leaders'&&option.value!=='all'&&!candidates.includes(option.value);
    if(option.disabled&&option.selected)$('strategy').value='all';
  }
  const kinds=tab==='closed'?{overnight:'隔日卖出',overdue:'超过 3 日',stop:'止损',take:'止盈',weak:'走弱',timeout:'到期'}
    :tab==='leaders'?{qualified:'形态通过',unqualified:'形态不符',held:'通过且已持有',queued:'已排队'}
    :['trades','rejected','end'].includes(tab)?{BUY:'买入',SELL:'卖出'}:{};
  $('hint').textContent=tab==='leaders'
    ?'只列三个候选。价格按信号日因子对齐，排名使用未舍入比值。持有判断在当日开盘成交后进行。'
    :'信号强度依次为突破领先的较前高涨幅、多日领涨的五日涨幅、反攻领先的当日涨幅。对照组不按强度选股，相关列留空。';
  $('kind').hidden=!Object.keys(kinds).length;
  $('kind').replaceChildren(new Option('全部分类',''),...Object.entries(kinds).map(([k,v])=>new Option(v,k)));
  document.querySelectorAll('[data-table]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.table===tab));
  const file=tab==='inputs'?'inputs/'+year:['rejected','end'].includes(tab)?'orders':tab;
  $('download').href=file+'.csv';
  $('download').textContent=file+'.csv';
  $('rows').closest('.scroll').scrollLeft=0;
  filter();
}
function reset(){
  $('strategy').value='all';
  $('search').value='';
  openTab(tab);
}
for(const [k,[text]] of Object.entries(tabs)){
  const b=document.createElement('button');
  b.textContent=text;b.dataset.table=k;
  b.onclick=()=>openTab(k);
  document.querySelector('nav').append(b);
}
$('reset').onclick=reset;
$('specific').onclick=()=>{specific=null;filter()};
$('search').oninput=$('strategy').onchange=$('kind').onchange=filter;
$('prev').onclick=()=>{page--;render()};
$('next').onclick=()=>{page++;render()};
function showDay(key){
  $('strategy').value='all';
  $('search').value='';
  openTab(key);
  specific={key:'date',prefix:series[0][index].date};
  filter();
  $('records').scrollIntoView();
}
$('inspect').onclick=()=>showDay('holdings');
$('leadersOnDay').onclick=()=>showDay('leaders');
document.querySelectorAll('[data-year]').forEach(b=>b.onclick=()=>changeYear(b.dataset.year));
changeYear('2025');
</script>
</body>
</html>
"""
