"""Issue #21 两策略组合报告。静态 CSV 内嵌，直接用浏览器打开，不发出网络请求。"""

import csv
import json
from decimal import Decimal
from pathlib import Path


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _comparison(rows):
    """裁决用原始权益和整数笔数，避免显示精度影响结果。"""
    by_name = {r["strategy"]: r for r in rows}
    a, b = by_name["ma_cross"], by_name["ma_anchor_break"]
    if Decimal(a["initial_cash"]) != Decimal(b["initial_cash"]):
        raise ValueError("同一期的两条路径必须同本金。")
    return [
        Decimal(b["end_equity"]) > Decimal(a["end_equity"]),
        int(b["wins"]) * int(a["closed"]) > int(a["wins"]) * int(b["closed"])
        and int(a["closed"]) > 0 and int(b["closed"]) > 0,
    ]


def write_html(folder: Path):
    folder = Path(folder)
    data = {}
    for yr in ("2025", "2026"):
        inputs = _read(folder / "inputs" / f"{yr}.csv")
        data[yr] = {"inputs": [{k: r[k] for k in ("code", "name", "status", "reason_detail")}
                                for r in inputs]}
    for kind in ("summary", "daily", "holdings", "orders", "dividends"):
        # 共享字段名，订单按结果拆表，不再重复嵌入 trades 和 squeezed。
        with (folder / f"{kind}.csv").open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            fields = next(reader)
            if fields[:2] != ["year", "strategy"]:
                raise ValueError(f"{kind} 表头不符合预期。")
            for group in data.values():
                group[kind] = []
            for year, *row in reader:
                data[year][kind].append(row)
            for group in data.values():
                if kind == "summary":
                    summary = [dict(zip(fields[1:], r, strict=True)) for r in group[kind]]
                    group["passed"] = _comparison(summary)
                group[kind].insert(0, fields[1:])
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    path = folder / "index.html"
    path.write_text(_HTML.replace("__DATA__", payload), encoding="utf-8", newline="\n")
    return path


_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>共享账户组合回测 · 均线与前高突破</title>
<style>
*{box-sizing:border-box}
:root{--ink:#132e42;--dim:#546b7c;--edge:#dbe3e7;--blue:#275cba;--orange:#bd4a0b;--green:#006b61}
body{margin:0;background:#f2f6f7;color:var(--ink);font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;
 font-variant-numeric:tabular-nums}
main{width:min(1240px,94%);margin:26px auto 40px}
h1,h2,p{margin:0}h1{font-size:clamp(23px,3.5vw,32px);letter-spacing:-.4px}h2{font-size:17px}
small,.muted,footer{color:var(--dim);font-size:13px}
.flex,header,.tabs,nav{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header,.spread{justify-content:space-between}
.stamp{font-size:12px;color:var(--green);letter-spacing:1.8px;font-weight:700}
.stamp:before{content:"";display:inline-block;background:var(--green);height:9px;width:9px;margin-right:8px}
button,input,select{font:inherit;border:1px solid #cbd8de;padding:6px 12px;border-radius:7px;background:white;color:inherit}
button,select{cursor:pointer}button:disabled{opacity:.45;cursor:default}
button:hover:not(:disabled){border-color:var(--green)}
button[aria-pressed=true]{color:white;background:var(--ink);border-color:var(--ink)}
:focus-visible{outline:3px solid #2c92cc;outline-offset:2px}
.banner{margin:18px 0 14px;background:#15384b;color:white;padding:15px 21px;border-radius:12px}
.banner strong{font-size:18px;color:#b8f3e2}.banner span{font-size:13px}
.banner b{font-size:13px;border-left:1px solid #53707f;padding-left:15px}
.hero,.pair{display:grid;grid-template-columns:minmax(0,2fr) minmax(330px,1fr);gap:14px}
.pair{grid-template-columns:1fr 1fr;gap:26px;margin:10px 0}
article,section{background:#fff;border:1px solid var(--edge);padding:18px 21px;border-radius:12px;min-width:0}
section{margin-top:14px}
#chart{width:100%;height:245px;cursor:crosshair;display:block;touch-action:pan-y}
#chart text{font:12px "Segoe UI",sans-serif;fill:#597181}
#chart polyline{stroke-linecap:round;stroke-linejoin:round;fill:none;stroke-width:2.3}
.base{color:var(--blue)}.candidate{color:var(--orange)}
.keys b:before{content:"";display:inline-block;vertical-align:middle;width:17px;border-top:3px solid;margin-right:6px}
#asof{padding:4px 7px;font-weight:600}#inspect{background:#e6f5f2;border:none;color:#005d56}
#checks h3{margin:13px 0 0;font-size:14px;font-weight:600}
.ok,.fail{font-size:12px;color:var(--green);background:#dcf3ec;border-radius:5px;padding:2px 8px}
.fail{color:#91390f;background:#fcecdf}
.score{font-size:25px;font-weight:650;line-height:1.3;margin:5px 0}
#checks>div{border-bottom:1px solid var(--edge);padding-bottom:11px;margin-bottom:10px}
.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:13px}
th,td{padding:7px 10px;border-bottom:1px solid #e7edef;text-align:right}
th{font-weight:600;background:#f2f6f8;color:#415971}
td:first-child,th:first-child{text-align:left}tbody tr:hover{background:#f4f9fb}
tr:last-child td{border-bottom:0}
#metrics tr:first-child{font-weight:600}
nav{margin:16px 0 12px;gap:6px}
nav button{padding:4px 10px}#tools{margin:0 0 14px}
#search{width:min(310px,100%)}#download{margin-left:auto}
#records .scroll{max-height:610px}#records th{position:sticky;top:0}
#records th,#records td{text-align:left}
#records td.long{white-space:normal;min-width:235px;max-width:440px}
#records td.n{text-align:right}
#pager{margin-top:14px}
footer{padding:16px 3px}a{color:#14618d;text-underline-offset:3px}
details{margin-top:10px}summary{cursor:pointer;font-weight:600}
@media(max-width:930px){.hero,.pair{grid-template-columns:100%;gap:12px}#checks{display:grid;grid-template-columns:1fr 1fr;gap:20px}}
@media(max-width:620px){main{margin-top:13px}article,section,.banner{padding:14px}#chart{height:206px}
 .banner b{border:none;padding:0}#checks{display:block}.keys{font-size:12px}th,td{padding:6px 7px}.score{font-size:23px}}
</style>
</head>
<body>
<main>
<header>
 <div><div class="stamp">A 股策略研究　/　实验 21</div>
 <h1>共享账户下的均线与前高突破</h1>
 <p class="muted">初始本金 100 万元　·　最多持有 10 只　·　每次新仓预算为前一日权益的 10%</p></div>
 <div class="tabs"><button data-year="2025">2025 全年</button><button data-year="2026">2026 年 1–11 月</button></div>
</header>
<div class="banner flex spread"><strong id="verdict"></strong><span>两期的净收益和每笔胜率都须严格超过基线</span><b id="totals"></b></div>
<div class="hero">
 <article>
  <div class="flex spread"><h2>组合净值</h2><small id="period"></small></div>
  <div class="flex keys" style="margin:8px 0 2px">
   <select id="asof" aria-label="选择交易日"></select><b class="base">均线基线　<span id="first"></span></b>
   <b class="candidate">前高突破　<span id="second"></span></b>
  </div>
  <svg id="chart" role="slider" aria-label="按交易日查看组合净值" aria-valuemin="0" tabindex="0"></svg>
  <div class="flex spread"><small>移动指针或按 ← → 选日，净值从 1 开始</small><button id="inspect">查看当日持仓 →</button></div>
 </article>
 <article>
  <div class="flex spread"><h2>本期比较</h2><small id="pool"></small></div>
  <div id="checks"></div>
  <p class="muted">差额与裁决按未舍入值计算。每个策略单独运行，全池共用一个账户。每期只有一条组合路径，没有“盈利账户比例”，与逐股等权平均收益不可直接互换。</p>
 </article>
</div>
<section>
 <div class="flex spread"><h2>持仓、风险与成交</h2><small>金额单位为元，收益与回撤均未年化</small></div>
 <div id="metrics" class="pair"></div>
 <p class="muted">胜率只计已平仓的卖出，净利含应计税前股息并扣除买卖费用。单笔极值按金额和收益率分别统计。平均持仓和资金使用率涵盖空仓日，使用率按每日持股市值除以当日权益计算。</p>
</section>
<section>
 <div class="flex spread"><h2>样本与排队核对</h2><small id="samples"></small></div>
 <div class="scroll" style="margin:12px 0"><table id="audit"></table></div>
 <p class="muted">买入信号减去成交、挤出、拒单和末日待执行四类之和，差额应为零。未完成的卖单会重试，卖出拒单按尝试次数统计。排名取信号日成交额降序，同额按代码升序。</p>
</section>
<section id="records">
 <div class="flex spread"><h2>逐日复核</h2><a href="orders.csv" download>全部订单 CSV</a></div>
 <nav aria-label="数据表"></nav>
 <div class="flex" id="tools">
  <select id="strategy" aria-label="策略"><option value="all">两种策略</option>
   <option value="ma_cross">均线基线</option><option value="ma_anchor_break">前高突破</option></select>
  <input type="search" placeholder="搜索日期、代码、名称或原因" aria-label="搜索记录" id="search">
  <button id="reset">重置</button><a download id="download">原始 CSV</a>
 </div>
 <div class="scroll"><table><thead id="columns"></thead><tbody id="rows"></tbody></table></div>
 <div id="pager" class="flex spread"><span id="count" aria-live="polite"></span>
  <div class="flex"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div></div>
</section>
<footer>
 <b>解读限制</b>　2025 年股票池含事后筛选和幸存者偏差，2026 年区间经过多次观察。成交额优先会偏向流动性高的股票。单一路径受少数仓位和进场顺序影响，不能据此推断未来表现。两策略均未使用消息面，历史消息的完整性、首发时间及原版无法同时核实。
 <details><summary>交易规则与原始文件</summary>
 均线基线在 MA5 上穿 MA20 时买入。前高突破另允许收盘价高于前 20 日最高可比收盘、且当日成交额高于前 20 日均额时买入。两者重合只发一单。持仓遇死叉或收盘跌至可比入场价的 92% 及以下时退出。
 T 日收盘判断，下一交易日开盘先卖后买，卖出净款立即可用，现金股息在实际到账后可用。沿用 T+1、100 股整手买入、停牌及涨跌停拒单、双向 1 tick 不利滑点和成交日费率。买入失败或挤出均不顺延，末日按收盘估值不强平。
 <a href="summary.csv" download>汇总 CSV</a> · <a href="daily.csv" download>每日账户 CSV</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/21#issuecomment-7658361078">预登记原文</a>
 </details>
</footer>
<noscript>启用浏览器 JavaScript 后可查看交互图表，或直接查看同目录中的 CSV。</noscript>
</main>
<script>
'use strict';
const data=__DATA__;
const $=id=>document.getElementById(id);
const names={ma_cross:"均线基线",ma_anchor_break:"前高突破"};
const keys=Object.keys(names), colors=['#275cba','#bd4a0b'];
const num=(v,n=2)=>Number(v).toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n});
const count=v=>num(v,0), pct=v=>num(v*100)+'%', signed=v=>(v>0?'+':'')+num(v);
const fmt=(f,v)=>v===''?'—':f(v);
const passed=Object.values(data).flatMap(g=>g.passed).filter(Boolean).length;
$('verdict').textContent=(passed===4?'前高突破通过组合门槛':'前高突破未通过组合门槛')+'　'+passed+'/4';
$('totals').textContent=Object.entries(data).map(([yr,g])=>yr+' 年 '+g.passed.filter(Boolean).length+'/2').join('　·　 ');
const unpack=([fields,...rows])=>rows.map(r=>Object.fromEntries(fields.map((k,i)=>[k,r[i]])));
let year,group,series,lines,index,universe;
function changeYear(yr){
  year=yr;
  const source=data[yr];
  group={inputs:source.inputs};
  universe=new Map(group.inputs.map(r=>[r.code,r.name]));
  for(const k of ['summary','daily','orders','holdings','dividends']) group[k]=unpack(source[k]);
  document.querySelectorAll('[data-year]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.year===yr));
  series=keys.map(k=>group.daily.filter(r=>r.strategy===k));
  const [a,b]=keys.map(k=>group.summary.find(r=>r.strategy===k));
  const days=series[0];
  $('period').textContent=days[0].date+' — '+days.at(-1).date+'　·　'+days.length+' 个交易日';
  $('pool').textContent=(yr==='2026'?'沪深 300 可比股':'冻结股票池')+'　'+a.symbols+' 只';
  $('asof').replaceChildren(...days.map((d,i)=>new Option(d.date,i)));
  $('checks').innerHTML=[['净收益','net_return'],['每笔胜率','win_rate']].map(([label,k],i)=>{
    const ok=source.passed[i], diff=(a[k]!==''&&b[k]!=='')?signed((b[k]-a[k])*100)+' 个百分点':'无可比平仓';
    return `<div><h3 class="flex spread">${label}<span class="${ok?'ok':'fail'}">${ok?'通过':'未通过'}</span></h3>
    <div class="flex spread score"><span class="base">${fmt(pct,a[k])}</span><span class="candidate">${fmt(pct,b[k])}</span></div>
    <div class="flex spread muted"><span>均线基线</span><b>${diff}</b><span>前高突破</span></div></div>`;
  }).join('');
  const metrics=[
    [['期末权益','end_equity',num],['最大回撤','max_drawdown',pct],['平均持仓数','avg_positions',num],
     ['资金使用率','avg_usage',pct],['期末持仓数','end_positions',count],['总费用','fees',num]],
    [['成交笔数','trades',count],['盈利 / 平仓',null,r=>count(r.wins)+' / '+count(r.closed)],
     ['单笔最高净利','best_pnl',signed],['单笔最低净利','worst_pnl',signed],
     ['单笔最高收益率','best_return',pct],['单笔最低收益率','worst_return',pct]]
  ];
  $('metrics').innerHTML=metrics.map(m=>`<div class="scroll"><table><thead><tr><th>指标</th><th class="base">均线基线</th>
    <th class="candidate">前高突破</th></tr></thead><tbody>${m.map(([label,k,f])=>`<tr><td>${label}</td>`+
    [a,b].map(r=>'<td>'+fmt(f,k?r[k]:r)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`).join('');
  const n=k=>group.inputs.filter(r=>r.status===k).length;
  $('samples').textContent=`冻结清单 ${group.inputs.length} 只　·　纳入 ${n('success')}　·　跳过 ${n('skipped')}　·　失败 ${n('failed')}`;
  $('audit').innerHTML=`<thead><tr><th>策略</th><th>买入信号</th><th>买成</th><th>挤出</th><th>买拒单</th>
    <th>末日买</th><th>买入差额</th><th>卖成</th><th>卖拒单</th><th>末日卖</th></tr></thead><tbody>`+[a,b].map(r=>{
    const gaps=r.buy_signals-r.buys-r.squeezed-r.rejected_buys-r.end_buys;
    return '<tr><td>'+names[r.strategy]+'</td>'+[r.buy_signals,r.buys,r.squeezed,r.rejected_buys,r.end_buys,gaps,
      r.sells,r.rejected_sells,r.end_sells].map(v=>'<td>'+count(v)+'</td>').join('')+'</tr>';
  }).join('')+'</tbody>';
  index=days.length-1;
  draw();
  reset();
}
const svg=$('chart');
let left,x,y;
function draw(){
  const w=svg.clientWidth,h=svg.clientHeight,right=w-15,bottom=h-28;
  left=45;
  const values=series.flat().map(d=>Number(d.nav));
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
    body+=`<polyline points="${points}" stroke="${colors[j]}"/>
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
    $(j?'second':'first').textContent=v.toFixed(4);
  });
  svg.setAttribute('aria-valuenow',index);
  svg.setAttribute('aria-valuetext',series[0][index].date+' 均线 '+$('first').textContent+' 突破 '+$('second').textContent);
}
$('asof').onchange=e=>show(e.target.selectedIndex);
svg.onpointermove=svg.onpointerdown=e=>show(Math.round((e.clientX-svg.getBoundingClientRect().left-left)*
    (series[0].length-1)/(svg.clientWidth-left-15)));
svg.onkeydown=e=>{
  if(e.key==='Enter') return $('inspect').click();
  const next={ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:series[0].length-1}[e.key];
  if(next!==undefined){e.preventDefault();show(next)}
};
window.addEventListener('resize',draw);
const labels={
  strategy:'策略',date:'交易日',signal_date:'信号日',trade_date:'执行日',symbol:'股票',side:'方向',rank:'排名',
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
const cols='strategy signal_date trade_date symbol side rank trigger';
const tabs={
  trades:['逐笔成交',cols+' quantity fill_price total_fee net_pnl net_return reason amount cash_after position_after signal_amount commission transfer_fee stamp_tax','filled'],
  squeezed:['满仓挤出',cols+' signal_amount reason detail','squeezed'],
  rejected:['执行拒单',cols+' detail reason signal_amount','rejected'],
  end:['末日新信号','strategy signal_date symbol side rank trigger reason signal_amount','end'],
  holdings:['每日持仓','date strategy symbol shares sellable close market_value suspended'],
  daily:['每日账户','date strategy nav equity cash market_value receivable drawdown positions usage buys sells squeezed entitled paid'],
  dividends:['股息送转','strategy symbol record_date ex_date pay_date settled_date shares_entitled cash_div_per_share gross_cash_amount bonus_shares bonus_ratio share_listing_date'],
  inputs:['样本清单','code name status reason_detail']
};
const moneyFields='signal_amount fill_price amount total_fee cash_after net_pnl market_value cash receivable equity paid entitled gross_cash_amount commission transfer_fee stamp_tax'.split(' ');
const rates=['net_return','drawdown','usage'];
const dict={strategy:names,side:{BUY:'买',SELL:'卖'},trigger:{golden:'金叉',extra:'突破',both:'重合',exit:'退出'},
 status:{success:'纳入',skipped:'跳过',failed:'失败'},suspended:{True:'是',False:'否',1:'是',0:'否'}};
function cell(k,v){
  if(v===''||v===undefined) return '—';
  if(k==='symbol') return v+' '+(universe.get(v)||'');
  if(dict[k]) return dict[k][v]??v;
  if(rates.includes(k)) return pct(v);
  if(moneyFields.includes(k)) return num(v);
  if(k==='nav') return num(v,4);
  return v;
}
let tab='trades',columns,visible,page;
const pageSize=15;
function render(){
  const body=$('rows');
  body.replaceChildren();
  visible.slice(page*pageSize,(page+1)*pageSize).forEach(r=>{
    const row=body.insertRow();
    for(const k of columns){
      const td=row.insertCell();
      td.textContent=cell(k,r[k]);
      if(['reason','reason_detail','detail'].includes(k)) td.className='long';
      if(moneyFields.includes(k)||rates.includes(k)) td.className='n';
      if(k==='strategy') td.className=r[k]===keys[0]?'base':'candidate';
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
  const query=$('search').value.trim().toLowerCase(),key=$('strategy').value;
  const [,fields,status]=tabs[tab];
  columns=fields.split(' ');
  $('columns').innerHTML='<tr>'+columns.map(k=>'<th>'+labels[k]+'</th>').join('')+'</tr>';
  $('strategy').disabled=tab==='inputs';
  visible=group[status?'orders':tab].filter(r=>{
    if(status&&r.status!==status) return false;
    if(r.strategy&&key!=='all'&&key!==r.strategy) return false;
    return !query||columns.some(k=>String(cell(k,r[k])).toLowerCase().includes(query));
  });
  page=0;
  render();
}
function openTab(key){
  tab=key;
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
$('search').oninput=$('strategy').onchange=filter;
$('prev').onclick=()=>{page--;render()};
$('next').onclick=()=>{page++;render()};
$('inspect').onclick=()=>{
  $('strategy').value='all';
  $('search').value=series[0][index].date;
  openTab('holdings');
  $('records').scrollIntoView();
};
document.querySelectorAll('[data-year]').forEach(b=>b.onclick=()=>changeYear(b.dataset.year));
changeYear('2025');
</script>
</body>
</html>
"""
