"""#43 本地交互复核。只读取已导出的六组账户及同一批输入，不调用策略。"""

import csv
import json
from decimal import Decimal
from pathlib import Path

NAMES = {
    "half": "A 对半分账", "shared": "B 共享优先", "reserve": "C 限制突破仓",
    "c_weight": "E 名次预算", "ma_anchor_break": "前高突破", "ma_cross": "均线金叉",
}
YEARS = {"2023": 242, "2024": 242, "2025": 243, "2026": 219}
# 明细表使用列头和紧凑的行数组。成交详情包含买卖依据，全部信号只嵌入排队与拒单相关列。
FIELDS = {
    "trades": "trade_date strategy owner symbol side quantity fill_price amount total_fee slippage "
              "cash_after position_after signal_date rank pool_rank target_weight commission transfer_fee "
              "stamp_tax raw_open net_pnl net_return exit_type reason",
    "holdings": "date strategy owner symbol shares sellable close market_value entry_date hold_days suspended",
    "orders": "signal_date trade_date strategy owner symbol side rank status trigger pool_rank target_weight detail",
    "closed": "exit_date strategy owner symbol entry_date hold_days net_pnl net_return fees slippage dividend_income "
              "entry_quantity entry_price exit_price delay_days entry_reason exit_reason",
    "open": "strategy owner symbol entry_date hold_days shares entry_cost_total dividend_income market_value net_pnl",
    "dividends": "ex_date strategy owner symbol record_date pay_date settled_date shares_entitled "
                 "cash_div_per_share gross_cash_amount bonus_shares share_listing_date",
    "conflicts": "date strategy symbol reason chosen blocked",
    "comparison": "signal_date strategy symbol control_status plan_status control_qty plan_qty control_amount plan_amount",
    "attribution": "date strategy owner cash_flow market_value net_pnl cumulative_pnl",
    "sleeves": "date strategy owner equity cash receivable market_value nav drawdown positions usage paid entitled "
               "buys sells squeezed",
}


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def _check(report):
    ref = report["summary"]["c_weight"]
    if Decimal(ref["end_equity"]) != Decimal("113684.31"):
        raise ValueError("E 与 #41 的期末权益不符。")
    pairs = {"c_weight", "ma_anchor_break"}
    combos = set(tuple(NAMES)[:3])
    if ({(r["strategy"], r["owner"]) for r in report["components"]} != {(k, o) for k in combos for o in pairs}
            or len(report["components"]) != 6 or len(report["windows"]) != 6
            or {(r["strategy"], r["window"]) for r in report["windows"]}
            != {(k, w) for k in combos for w in ("idle", "sep2024")}):
        raise ValueError("双策略归属或空仓观察窗口不完整。")
    for strategy in NAMES:
        days = report["daily"][strategy]
        if [d["date"] for d in days] != report["dates"]:
            raise ValueError("六条净值曲线的日期必须逐日相同。")
        initial = Decimal("100000")
        row = report["summary"][strategy]
        if Decimal(row["initial_cash"]) != initial:
            raise ValueError("每个账户只在期初投入 10 万元。")
        for year, n in YEARS.items():
            annual = report["annual"][year][strategy]
            section = [d for d in days if d["date"][:4] == year]
            size = sum(s["status"] == "success" for s in report["inputs"] if s["year"] == year)
            if (len(section) != n or int(annual["days"]) != n or int(annual["symbols"]) != size
                    or initial != Decimal(annual["initial_cash"])
                    or Decimal(annual["end_equity"]) != Decimal(section[-1]["equity"])):
                raise ValueError(f"{strategy} {year} 年的日历、股票池或权益衔接错误。")
            initial = Decimal(annual["end_equity"])
        if initial != Decimal(row["end_equity"]) or Decimal(row["net_pnl"]) != initial - 100000:
            raise ValueError("全程期末权益或净损益与日结不符。")
        if strategy in combos:
            components = [r for r in report["components"] if r["strategy"] == strategy]
            for field in ("net_pnl", "open_pnl", "closed_pnl", "costs", "trades"):
                if Decimal(row[field]) != sum(Decimal(r[field]) for r in components):
                    raise ValueError(f"{strategy} {field} 与两种策略分项不符。")
            beat = initial > Decimal(ref["end_equity"])
            safe = Decimal(row["max_drawdown"]) >= Decimal(ref["max_drawdown"])
            expected = ("通过" if safe else "风险换收益") if beat else "未通过"
            if row["verdict"] != expected:
                raise ValueError("披露的裁决与原始精度比较不符。")


def write_html(folder: Path):
    """由当前文件夹的 CSV 生成一个无外部脚本、可直接打开的 HTML 文件。"""
    folder = Path(folder)
    report = {"names": NAMES, "inputs": [], "stock": {}, "daily": {k: [] for k in NAMES}, "detail": {}}
    for y in YEARS:
        stocks = list(_rows(folder / "inputs" / f"{y}.csv"))
        if len(stocks) != 300 or len({r["code"] for r in stocks}) != 300:
            raise ValueError(f"{y} 年成分不足或重复。")
        for stock in stocks:
            report["inputs"].append(dict(year=y, **stock))
            if stock["status"] == "success":
                report["stock"].setdefault(stock["code"], stock["name"])
    for kind in ("summary", "annual", "components", "windows"):
        report[kind] = list(_rows(folder / f"{kind}.csv"))
    if len(report["summary"]) != 6 or len(report["annual"]) != 24:
        raise ValueError("全程比较或年度拆分笔数有误。")
    report["summary"] = {r["strategy"]: r for r in report["summary"]}
    report["annual"] = {y: {r["strategy"]: r for r in report["annual"] if r["year"] == y} for y in YEARS}
    for row in _rows(folder / "daily.csv"):
        report["daily"][row["strategy"]].append(row)
    report["dates"] = sorted({d["date"] for d in report["daily"]["c_weight"]})
    _check(report)
    for key, spec in FIELDS.items():
        columns = spec.split()
        values = []
        for row in _rows(folder / f"{key}.csv"):
            if key == "orders" and row["status"] in ("end", "filled"):
                row["detail"] = ""
            if row.get("symbol") and row.get("name"):
                report["stock"].setdefault(row["symbol"], row["name"])
            values.append([row[k] for k in columns])
        report["detail"][key] = [columns, values]
    payload = json.dumps(report, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    path = folder / "index.html"
    path.write_text(_HTML.replace("__PAYLOAD__", payload), encoding="utf-8", newline="\n")
    return path


_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>反攻 E 与前高突破 · 四年连续账户对比</title>
<style>
*{box-sizing:border-box}
:root{--ink:#17314b;--dim:#526a7e;--line:#d7e3ec;--accent:#006861;--sea:#007969;--sky:#edf5f9}
body{margin:0;background:#eef3f7;color:var(--ink);font:14px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{width:min(1410px,94%);margin:20px auto 46px}
header,.flex,nav,.group,.bar,footer,.numbers{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
header,.bar,footer,.numbers{justify-content:space-between}
a{color:#105984;text-underline-offset:3px}
a:hover{color:var(--accent)}
nav{gap:15px}
p,h1,h2,h3{margin:0}
h1{font-size:clamp(23px,3vw,31px);letter-spacing:.3px;font-weight:700}
h2{font-size:18px}
h3{font-size:14px}
small,.note,footer{font-size:13px;color:var(--dim)}
.eyebrow{font-size:12px;color:var(--accent);letter-spacing:1.6px;font-weight:650}
.eyebrow:before{content:"";display:inline-block;width:11px;height:11px;background:var(--sea);margin-right:10px;vertical-align:-1px}
button,select,input{font:inherit;font-size:13px;color:inherit;background:#fff;border:1px solid #c5d5e0;border-radius:6px;padding:5px 9px;max-width:100%}
button,select{cursor:pointer}
button:disabled{opacity:.5;cursor:default}
button:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
button[aria-pressed="true"],button[aria-pressed="true"]:hover{background:var(--ink);border-color:var(--ink);color:#fff}
:focus-visible{outline:3px solid #1e88bb;outline-offset:2px}
article,section{background:#fff;border:1px solid var(--line);border-radius:11px;padding:16px 19px;min-width:0}
section{margin-top:14px}
.hero{display:grid;grid-template-columns:minmax(0,1.7fr) minmax(435px,1fr);gap:14px}
#headline{display:grid;grid-template-columns:1.3fr repeat(3,1fr);background:#11344c;color:#fff;gap:14px;border-radius:11px;padding:15px 21px;margin:14px 0}
#headline>div+div{border-left:1px solid #57758c;padding-left:21px}
#headline strong{font-size:22px;line-height:1.35;display:block}
#headline small{color:#d1e3ef}
#headline div:first-child strong{color:#a4f7db}
#headline span{font-weight:600;font-size:13px}
#chart{display:block;width:100%;height:300px;touch-action:pan-y;cursor:crosshair}
#chart text{font:12px "Segoe UI",sans-serif;fill:var(--dim)}
#chart polyline{stroke-linecap:round;stroke-linejoin:round;fill:none}
#legend{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));column-gap:9px;margin:7px 0}
#legend button{border:0;background:#fff;display:flex;justify-content:space-between;align-items:center;padding:4px 5px;font-weight:650;font-size:13px;color:var(--c)}
#legend button[aria-pressed=false]{opacity:.5;text-decoration:line-through}
#legend button:hover{background:var(--sky)}
.key{color:var(--c);font-weight:650;white-space:nowrap}
.key:before{content:"";vertical-align:middle;width:17px;display:inline-block;margin-right:6px;border-top:3px solid}
.key.control:before{border-top-style:dashed}
#switch,#view{gap:4px}#switch button,#view button{padding:4px 7px;font-size:12px;font-weight:650}
#inspect,#fills{font-weight:600;border:0;background:#e0f2ed;color:#005d52}
#chartHelp{margin-top:8px}
#outcome .bar{align-items:baseline}
.verdict{font-weight:650;font-size:12px;padding:2px 7px;border-radius:4px;display:inline-block;background:#edf1f5;color:#344f66}
.pass{color:#006152;background:#dcf4e9}
.risk{color:#953800;background:#ffefdf}
.judge{border-top:1px solid var(--line);padding:10px 0 9px;margin-top:2px}
.judge h3{display:flex;align-items:center;justify-content:space-between}
.judge .pair{margin-top:6px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.pair strong{font-size:17px;margin-right:5px}
.pair span{font-size:12px}
.good{color:#007362}
.bad{color:#a94313}
#criteria{padding:6px 0 10px}
#answer{padding:8px 11px;border-left:3px solid var(--sea);background:#e6f5f0;margin-top:4px}
.scroll{overflow:auto;margin:10px 0}
table{border-collapse:separate;border-spacing:0;width:100%;white-space:nowrap;font-size:13px}
td,th{padding:7px 9px;text-align:right;border-bottom:1px solid #e7eef3}
tr:last-child td{border-bottom:0}
th{color:#425f74;font-weight:600;background:var(--sky)}
tbody tr:hover td{background:#f6fafd}
td:first-child,th:first-child{text-align:left}
section:not(#records) th:first-child,section:not(#records) td:first-child{position:sticky;left:0;z-index:1}
section:not(#records) td:first-child{background:#fff}
tr.tier>*{border-top:2px solid var(--line)}
td button,.link{border:none;background:#edf6f5;color:#00675f;padding:2px 8px;min-width:32px;font-weight:650}
td button:hover,.link:hover{box-shadow:inset 0 0 0 1px var(--accent)}
td b{font-weight:650}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:10px;margin:10px 0}
.steps p{background:#f1f6f9;border-radius:6px;padding:10px 13px}
.steps b{color:var(--accent)}
#windowNote,#effects,#failure{margin-top:8px;padding:8px 11px;background:#f1f6f9}
#failure{border-left:3px solid #bf6529;background:#fff7e9}
#detailTabs{margin:12px 0 8px;gap:6px}
#search{width:216px}
#download{margin-left:auto}
#records .scroll{max-height:515px}
#records th{position:sticky;top:0}
#records th,#records td{text-align:left}
#records td.num{text-align:right}
#records td.long{white-space:normal;min-width:225px;max-width:460px}
#records .key:before{display:none}
#records input,#records select{min-width:0}
#pager{gap:4px}#pager button{padding:4px 9px}
#shortcuts{margin-top:10px}
footer{padding:14px 4px}
[hidden]{display:none!important}
@media(max-width:1160px){.hero{grid-template-columns:1fr}.judges{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}.pair{grid-template-columns:1fr}}
@media(max-width:850px){#headline{grid-template-columns:1fr 1fr}#headline>div:nth-child(3){border:0;padding:0}#headline>div:nth-child(2n){padding-left:12px}#headline strong{font-size:18px}.judges{display:block}.pair{grid-template-columns:1fr 1fr}}
@media(max-width:650px){
main{margin-top:12px}article,section,#headline{padding:13px}
header nav{gap:10px;font-size:13px}
#legend{grid-template-columns:repeat(2,minmax(0,1fr));gap:0 6px}#legend button{font-size:11px;padding:4px 1px}
.key:before{width:11px;margin-right:4px}
#chart{height:230px}
#switch{gap:3px}#switch button{font-size:11px;padding:4px 5px}
#headline{gap:10px;padding:12px}#headline small{font-size:11px}
#headline strong,.pair strong{font-size:16px}
#headline span{font-size:12px}
td,th{padding:6px 8px}
#download{margin:0}
#search{width:165px}
#detailTabs{gap:4px}#detailTabs button{padding:4px 7px}
}
</style>
</head>
<body>
<main>
<header>
 <div>
  <div class="eyebrow">A 股策略研究　/　实验 43　·　样本内对比</div>
  <h1>反攻 E 与前高突破能否互补？</h1>
  <p class="note">2023-01-03 至 2026-11-30　·　946 个交易日　·　各方案初始 10 万元，跨年不重置</p>
 </div>
 <nav><a href="#comparison">六组表现</a><a href="#owner">贡献拆分</a><a href="#windows">空仓期</a><a href="#queue">信号冲突</a><a href="#records">逐笔复核</a></nav>
</header>
<div id="headline"></div>
<div class="hero">
 <article id="curve">
  <div class="bar"><h2 id="chartTitle">六组净值</h2>
   <div id="switch" class="group"><button data-period="all">全程</button><button data-period="2023">2023</button><button data-period="2024">2024</button><button data-period="2025">2025</button><button data-period="2026">2026 *</button><button data-period="sep">2024.09</button></div>
  </div>
  <div id="legend"></div>
  <svg id="chart" role="slider" aria-label="选择交易日查看数值" aria-valuemin="0" tabindex="0"></svg>
  <div class="bar">
   <select id="asof" aria-label="当日日期"></select>
   <div class="group" id="view"><button data-mode="nav">净值</button><button data-mode="dd">回撤</button></div>
   <div class="group"><button id="inspect">当日持仓 →</button><button id="fills">成交 →</button></div>
  </div>
  <p id="chartHelp" class="note"></p>
 </article>
 <article id="outcome">
  <div class="bar"><h2>全程裁决</h2><small>基准为 E 单策略</small></div>
  <p id="criteria" class="note"></p>
  <div id="judges" class="judges"></div>
  <div id="answer"></div>
 </article>
</div>
<section id="comparison">
 <div class="bar"><h2>六组连续账户</h2><a href="summary.csv" download>全程指标 CSV</a></div>
 <div class="scroll"><table id="summary"></table></div>
 <p class="note">净损益含未平仓市值变动、应收股息和实际成本。回撤按含初始资金的历史最高权益计算。胜率与盈亏比统计已平仓交易，空仓日按收盘无持仓计算。点击成交或平仓笔数查看明细。</p>
 <div class="scroll"><table id="annual"></table></div>
 <div class="bar"><small>按上年末权益分年，首年按 10 万元。数字为净收益率，点击可切换图表。2026 年只计至 11 月 30 日，不年化。</small><a href="annual.csv" download>分年指标 CSV</a></div>
</section>
<section id="owner">
 <div class="bar"><h2>谁贡献了净损益</h2><a href="components.csv" download>贡献拆分 CSV</a></div>
 <div class="steps" id="method"></div>
 <div class="scroll"><table id="attribution"></table></div>
 <p class="note">贡献按持仓的开仓策略归属，收益贡献以原始总本金 10 万元为分母。已平和未平损益均已扣除实际费用与滑点。A 的两个子账同股可分别买卖，不抵销。归属损益不能替代单策略的独立回测。</p>
 <div id="effects"></div>
 <div class="bar"><small>按开仓归属追踪现金流、持仓市值和日损益。</small><a href="attribution.csv" download>逐日贡献 CSV</a></div>
</section>
<section id="windows">
 <div class="bar"><h2>E 空仓时，组合赚了多少</h2><a href="windows.csv" download>窗口明细 CSV</a></div>
 <div class="scroll"><table id="windowTable"></table></div>
 <p class="note">以 E 单策略收盘零持仓的 401 个日期作事后切片，按日汇总各方案权益变化，含当天卖出及未平损益。2024 年 9 月 19 个开市日已包含在这 401 天中，两项不可相加。切片不参与交易决策或裁决。</p>
 <div class="bar" id="windowNote"></div>
</section>
<section id="queue">
 <div class="bar"><h2>买入排队与持仓冲突</h2><a href="conflicts.csv" download>冲突 CSV</a></div>
 <div class="scroll"><table id="matching"></table></div>
 <div class="bar"><small>以 E 单策略已成交买单为起点，按信号日和代码匹配。额外成交单列，不抵减漏掉的信号。</small><a href="comparison.csv" download>E 信号匹配 CSV</a></div>
 <div class="scroll"><table id="flow"></table></div>
 <div class="scroll"><table id="collisions"></table></div>
 <p class="note">B、C 同股双买仅保留 E，持股期由原策略管理，另一侧的买入不排队。先卖后买，名额释放后才接新股。受阻卖单重试，买单不重试。名额挤出与交易拒单分开计数。拒单中的一手不足含预算或现金不足以支付 100 股及费用。</p>
</section>
<section id="cost">
 <div class="bar"><h2>交易成本与跨年交易</h2><a href="trades.csv" download>逐笔成交 CSV</a></div>
 <div class="scroll"><table id="fees"></table></div>
 <p class="note">佣金按万三、每笔最低 5 元。下限多收部分已包含在佣金中。两侧各 1 tick 不利滑点，按涨跌停价截断。A 的两份账本分别受 100 股整手及最低佣金限制。期内调出持仓按下一年首个开盘清仓，受阻则延后。</p>
</section>
<section id="coverage">
 <div class="bar"><h2>时点名单与计数完整性</h2><small>每年 300 只，三个方案和三个对照共用同一合格池</small></div>
 <div class="scroll"><table id="counts"></table></div>
 <div id="failure"></div>
 <div class="group"><a href="ranks.csv" download>全池排名 CSV</a><a href="leaders.csv" download>E 单策略前五名 CSV</a></div>
 <p class="note">使用上一年末的沪深 300 静态名单。2022 年末的免费接口返回 8 月旧表，按当年 12 月调样重建，并与两份 ETF 年报交叉核验。首次进池或重新调入前预热 20 个开市日。留池股票的持仓、现金、成本和订单跨年延续。</p>
 <p class="note">全程数据已在此前研究中观察过。主板范围、区间内退市和年度完整性筛选会带来选择偏差。日线无法复原集合竞价排队与盘口冲击。结果只用于样本内比较。</p>
</section>
<section id="records">
 <div class="bar"><h2>账本明细</h2><small>按日期、方案、持仓归属与代码筛选，下载链接保留完整原表</small></div>
 <nav id="detailTabs"></nav>
 <div class="group">
  <select id="account" aria-label="账户"></select><select id="ownerKey" aria-label="归属"></select>
  <select id="year" aria-label="年份"></select><select id="filter" aria-label="分类"></select>
  <input id="search" placeholder="代码、名称或日期" aria-label="搜索代码、名称或日期">
  <button id="reset">重置</button><a id="download" download>原始 CSV</a>
 </div>
 <div id="shortcuts" class="bar"><span id="count" role="status"></span>
  <div class="group" id="pager"><button id="prev">上一页</button><small id="page"></small><button id="next">下一页</button></div>
 </div>
 <div class="scroll"><table id="recordsTable"></table></div>
 <p class="note" id="scope"></p>
</section>
<footer><span>本地离线报告　·　金额为人民币元　·　样本内研究</span><a href="#top">回到顶部 ↑</a></footer>
</main>
<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
'use strict';
const src=document.getElementById('payload'),report=JSON.parse(src.textContent);
src.remove();
const {names,summary,annual,components,windows,daily,detail,dates,stock,inputs}=report;
const keys=Object.keys(names),plans=keys.slice(0,3),controls=keys.slice(3),years=Object.keys(annual),E='c_weight',AB='ma_anchor_break';
const $=id=>document.getElementById(id);
const colors={half:'#1261b2',shared:'#b64d00',reserve:'#007663',c_weight:'#803ba2',ma_anchor_break:'#985369',ma_cross:'#536e83'};
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const num=(n,d=2)=>Number(n).toLocaleString('zh-CN',{minimumFractionDigits:d,maximumFractionDigits:d});
const count=n=>num(n,0),signed=(n,d=2)=>(n>0?'+':'')+num(n,d),pct=x=>num(100*x)+'%',rate=x=>signed(100*x)+'%';
const fmt=(fn,x)=>x===undefined||x===''?'—':fn(x);
const label=k=>'<span class="key'+(controls.includes(k)?' control':'')+'" style="--c:'+colors[k]+'">'+names[k]+'</span>';
const tint=x=>'<b class="'+(x>0?'good':x<0?'bad':'')+'">'+rate(x)+'</b>';
const badge=v=>'<span class="verdict '+(v==='通过'?'pass':v==='风险换收益'?'risk':'')+'">'+v+'</span>';
const tr=(cells,cls='')=>'<tr class="'+cls+'">'+cells.map(x=>'<td>'+x+'</td>').join('')+'</tr>';
function table(id,head,rows){
  $(id).innerHTML='<thead><tr>'+head.map(x=>'<th>'+x+'</th>').join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
}
const btn=(val,tab,k='',owner='',filter='',year='')=>'<button data-tab="'+tab+'" data-k="'+k+'" data-owner="'+owner+
  '" data-class="'+filter+'" data-y="'+year+'">'+val+'</button>';
const sum=(obj,k)=>obj.reduce((a,r)=>a+Number(r[k]),0);
const passed=plans.filter(k=>summary[k].verdict==='通过');
const nref=summary[E];
function overview(){
  $('headline').innerHTML='<div><span>预登记的两项条件</span><strong>'+passed.length+' / 3 组合通过</strong>'+
    '<small>期末权益更高，最大回撤不更深</small></div>'+plans.map(k=>{
      const r=summary[k];
      return '<div><span>'+names[k]+'</span><strong>'+rate(r.net_return)+'</strong><small>期末 '+num(r.end_equity)+' 元</small></div>';
    }).join('');
  $('criteria').textContent='E 期末权益 '+num(nref.end_equity)+' 元，全程最大回撤 '+pct(nref.max_drawdown)+
    '。按原始精度比较，以下差额为组合减 E。';
  $('judges').innerHTML=plans.map(k=>{
    const r=summary[k], rich=+r.end_equity>+nref.end_equity, safer=+r.max_drawdown>=+nref.max_drawdown;
    return '<div class="judge"><h3>'+label(k)+badge(r.verdict)+'</h3><div class="pair"><p>期末权益差（元）<br><strong class="'+
      (rich?'good':'bad')+'">'+signed(r.end_equity-nref.end_equity)+'</strong><span>'+(rich?'更高':'未胜出')+'</span></p>'+
      '<p>回撤差（百分点）<br><strong class="'+(safer?'good':'bad')+'">'+signed((r.max_drawdown-nref.max_drawdown)*100)+
      '</strong><span>'+(safer?'不更深':'更深')+'</span></p></div></div>';
  }).join('');
  const risky=plans.filter(k=>summary[k].verdict==='风险换收益');
  const best=plans.slice().sort((a,b)=>summary[b].end_equity-summary[a].end_equity)[0];
  $('answer').textContent=(passed.length?'通过的组合为 '+passed.map(k=>names[k]).join('、')+'。':'没有组合同时满足两项条件。')+
    (risky.length?risky.map(k=>names[k]).join('、')+'提高了收益，也加深了回撤。':
      '组合中期末权益最高的是 '+names[best]+'，为 '+num(summary[best].end_equity)+' 元。');
  table('summary',['账户','期末权益','净收益','全程回撤','成交','平仓','胜率','盈亏比','平均持有日','空仓占比','换手倍数','费用及滑点'],keys.map(k=>{
    const r=summary[k];
    return tr([label(k),'<b>'+num(r.end_equity)+'</b>',tint(r.net_return),pct(r.max_drawdown),
      btn(count(r.trades),'trades',k),btn(count(r.closed),'closed',k),fmt(pct,r.win_rate),fmt(num,r.payoff),
      fmt(num,r.avg_hold),pct(r.empty_ratio),num(r.turnover),num(r.costs)],k===E?'tier':'');
  }));
  table('annual',['期间',...keys.map(label)],years.map(y=>tr([y+(y==='2026'?' *':''),...keys.map(k=>{
    const r=annual[y][k];
    return '<button data-jump="'+y+'" title="期末权益 '+num(r.end_equity)+'，年内回撤 '+pct(r.max_drawdown)+'">'+tint(r.net_return)+'</button>';
  })])));
  $('method').innerHTML=[
    '两份子账各投入 5 万元。E 最多 5 只，突破最多 10 只，分别按自己的权益下单。现金和仓位互不调拨。',
    '一个资金池共 10 个名额，E 最多 5 只。先排 E 的新买单，再由突破使用剩余名额。保留此前已持有的仓位。',
    '沿用 B 的资金与执行顺序。突破最多 5 只，给 E 留出其余 5 个名额。名额独立，现金仍然共用。'
  ].map((v,i)=>'<p>'+label(plans[i])+'<br>'+v+'</p>').join('');
  const parts=plans.flatMap(k=>[E,AB].map(o=>components.find(r=>r.strategy===k&&r.owner===o)));
  table('attribution',['组合','持仓归属','净损益','收益贡献','已平损益','未平损益','持仓天数','成交','胜率','盈亏比','费用及滑点'],parts.map(r=>{
    const k=r.strategy,o=r.owner;
    return tr([label(k),names[o],'<b>'+signed(r.net_pnl)+'</b>',tint(r.contribution),signed(r.closed_pnl),signed(r.open_pnl),
      count(r.holding_days),btn(count(r.trades),'trades',k,o),fmt(pct,r.win_rate),fmt(num,r.payoff),num(r.costs)],o===E&&k!=='half'?'tier':'');
  }));
  $('effects').textContent='盈亏核对　'+plans.map(k=>{
    const sub=parts.filter(r=>r.strategy===k);
    return names[k].at(0)+'　'+num(sub[0].net_pnl)+(Number(sub[1].net_pnl)<0?' − ':' + ')+
      num(Math.abs(sub[1].net_pnl))+' = '+num(summary[k].net_pnl)+' 元';
  }).join('　　 ');
  const cuts=['idle','sep2024'].flatMap(w=>plans.map(k=>windows.find(r=>r.strategy===k&&r.window===w)));
  table('windowTable',['观察期','方案','开市日','有仓日','组合净损益','其中 E','其中突破','逐日账本'],cuts.map(r=>{
    const sept=r.window==='sep2024';
    return tr([sept?'2024 年 9 月':'E 收盘空仓日',label(r.strategy),count(r.days),count(r.invested_days),
      '<b>'+signed(r.net_pnl)+'</b>',signed(r.e_pnl),signed(r.anchor_pnl),btn('查看','daily',r.strategy,'',r.window)],sept&&r.strategy==='half'?'tier':'');
  }));
  const green=window=>cuts.filter(r=>r.window===window&&+r.net_pnl>0).length;
  $('windowNote').innerHTML='<span>2024 年 9 月有 '+green('sep2024')+' 个组合盈利，扩展到全部空仓日后有 '+green('idle')+
    ' 个组合盈利。</span><button data-jump="sep" class="link">对比 2024 年 9 月曲线 ↑</button>';
  const [matchFields,matchRows]=detail.comparison;
  table('matching',['方案','E 基准买单','同日同股成交','名额已满','突破已持有或在退出','买单被拒','额外成交'],
    plans.map(k=>{
      const rows=matchRows.filter(r=>r[matchFields.indexOf('strategy')]===k);
      const base=rows.filter(r=>r[matchFields.indexOf('control_status')]==='filled');
      const hits=(key,values)=>btn(base.filter(r=>values.includes(r[matchFields.indexOf('plan_status')])).length,'comparison',k,'',key);
      return tr([label(k),btn(base.length,'comparison',k,'','base'),hits('same',['filled']),hits('squeezed',['squeezed']),
        hits('prior',['held','exit']),hits('rejected',['rejected']),btn(rows.length-base.length,'comparison',k,'','more')]);
    }));
  table('flow',['组合','信号归属','排队买单','买入成交','名额挤出','买入拒单','其中不足一手','末日待买'],parts.map(r=>{
    const k=r.strategy,o=r.owner;
    return tr([label(k),names[o],btn(count(r.signals),'orders',k,o,'buy'),btn(count(r.buys),'trades',k,o,'buy'),
      btn(count(r.squeezed),'orders',k,o,'squeezed'),btn(count(r.rejected),'orders',k,o,'rejected'),
      btn(count(r.lot_rejections),'orders',k,o,'lot'),btn(count(r.signals-r.buys-r.squeezed-r.rejected),'orders',k,o,'endbuy')],
    o===E&&k!=='half'?'tier':'');
  }));
  const [head,values]=detail.conflicts;
  table('collisions',['共享方案','同股双买','已有持仓','原持仓退出','E 买入让位','突破买入让位','冲突合计'],
    ['shared','reserve'].map(k=>{
      const rows=values.filter(r=>r[head.indexOf('strategy')]===k);
      const hits=(field,what)=>btn(count(rows.filter(r=>r[head.indexOf(field)]===what).length),'conflicts',k,'',what);
      return tr([label(k),...['both','held','exit'].map(v=>hits('reason',v)),hits('blocked',E),hits('blocked',AB),
        btn(count(rows.length),'conflicts',k)]);
    }));
  table('fees',['账户','佣金','下限加收笔数','下限多收','过户费','印花税','滑点','总成本','跨年平仓','强制调出','期末持仓'],
    keys.map(k=>{
      const r=summary[k];
      return tr([label(k),num(r.commission),count(r.min_commissions),num(r.min_extra),num(r.transfer_fee),num(r.stamp_tax),
        num(r.slippage),'<b>'+num(r.costs)+'</b>',btn(r.cross_year,'closed',k,'','cross'),btn(r.forced_sells,'trades',k,'','forced'),
        btn(r.end_positions,'open',k)],k===E?'tier':'');
    }));
  table('counts',['期间','交易日','时点成分','成功','跳过','失败','停牌股日¹','公司行为¹','逐股清单'],
    years.map(y=>{
      const v=inputs.filter(r=>r.year===y),ok=v.filter(r=>r.status==='success');
      return tr([y,count(annual[y][E].days),'<a download href="inputs/hs300_'+y+'.csv">'+v.length+' 只</a>',
        ...['success','skipped','failed'].map(t=>btn(v.filter(r=>r.status===t).length,'inputs','','',t,y)),
        count(sum(ok,'suspended')),count(sum(ok,'actions')),'<a download href="inputs/'+y+'.csv">下载 CSV</a>']);
    }));
  $('failure').textContent='¹ 按合格股逐日或逐事件汇总，含预热。'+inputs.filter(r=>r.status==='failed').map(r=>r.year+' 年 '+r.code+' '+r.name+'　'+r.reason).join('　');
}
const offsets=dates.map((d,i)=>i);
let period='all',mode='nav',points=offsets,chosen=points.length-1,values={},hidden=new Set(),dims={};
function showPeriod(y){
  period=y;
  points=offsets.filter(i=>dates[i].startsWith(y==='all'?'':y==='sep'?'2024-09':y));
  chosen=points.length-1;
  values={};
  for(const k of keys){
    const start=points[0]===0?100000:+daily[k][points[0]-1].equity;
    let peak=start;
    values[k]=points.map(i=>{
      const equity=+daily[k][i].equity;
      peak=Math.max(peak,equity);
      return mode==='nav'?equity/start:equity/peak-1;
    });
  }
  $('chartTitle').textContent=(y==='all'?'全程':y==='sep'?'2024 年 9 月':y+' 年')+(mode==='nav'?'净值':'回撤');
  $('asof').innerHTML=points.map((i,j)=>'<option value="'+j+'">'+dates[i]+'</option>').join('');
  $('chart').setAttribute('aria-valuemax',points.length-1);
  $('chartHelp').textContent=(mode==='nav'?'曲线按所选区间期初权益归一。':'回撤以区间期初权益和区间内高点为准。')+
    '点击图例显隐，点图或用方向键选日。';
  document.querySelectorAll('[data-period]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.period===period));
  document.querySelectorAll('[data-mode]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.mode===mode));
  draw();
}
function draw(){
  const svg=$('chart'),width=svg.clientWidth,height=svg.clientHeight;
  if(!width)return;
  const line=mode==='nav'?1:0;
  const vals=keys.filter(k=>!hidden.has(k)).flatMap(k=>values[k]);
  const low=Math.min(line,...vals),high=Math.max(line,...vals);
  const padding=Math.max((high-low)*.045,.005);
  const lower=low-padding,upper=high+padding;
  const left=mode==='nav'?42:52,right=width-11,top=10,bottom=height-27;
  const x=i=>left+i/(points.length-1)*(right-left);
  const y=v=>bottom-(v-lower)/(upper-lower)*(bottom-top);
  dims={x,y,top,bottom,left,right};
  const lines=[];
  const vline=i=>'<line x1="'+x(i)+'" x2="'+x(i)+'" y1="'+top+'" y2="'+bottom+'" stroke="#d9e5ed" stroke-dasharray="3 3"/>';
  const step=[.005,.01,.02,.025,.04,.05,.075,.1,.15,.2,.25,.3,.4,.5,.75,1,2,5,10].find(q=>q>=(upper-lower)/6)||1;
  for(let idx=Math.ceil(lower/step);idx<=Math.floor(upper/step);idx++){
    const v=idx*step, cy=y(v);
    lines.push('<line x1="'+left+'" x2="'+right+'" y1="'+cy+'" y2="'+cy+'" stroke="#d9e5ed"/>'+
      '<text x="'+(left-7)+'" y="'+(cy+4)+'" text-anchor="end">'+
      (mode==='nav'?v.toFixed(step<.01||step===.025||step===.075?3:2):(100*v).toFixed(step<.01||step===.025||step===.075?1:0)+'%')+'</text>');
  }
  lines.push('<line x1="'+left+'" x2="'+right+'" y1="'+y(line)+'" y2="'+y(line)+'" stroke="#668298" stroke-dasharray="5 3"/>');
  for(let j=0;j<points.length;j++){
    const d=dates[points[j]],last=dates[points[j-1]]||'';
    let label='';
    if(period==='all'&&d.slice(0,4)!==last.slice(0,4))label=d.slice(0,4);
    if(period==='sep'&&j%(width<470?5:3)===0)label=d.slice(-2)+'日';
    if(years.includes(period)&&d.slice(0,7)!==last.slice(0,7)&&((Number(d.slice(5,7))-1)%(width<470?3:2)===0))label=+d.slice(5,7)+'月';
    if(label&&x(j)<right-15)lines.push(vline(j),'<text x="'+x(j)+'" y="'+(height-6)+'" text-anchor="middle">'+label+'</text>');
  }
  for(const k of [...controls.slice().reverse(),...plans]){
    if(hidden.has(k))continue;
    const style=controls.includes(k)?' stroke-width="1.7" stroke-dasharray="5 3"':' stroke-width="2.1"';
    lines.push('<polyline stroke="'+colors[k]+'"'+style+' points="'+
      values[k].map((v,i)=>x(i).toFixed(2)+','+y(v).toFixed(2)).join(' ')+'"/>');
  }
  svg.innerHTML=lines.join('')+'<g id="marker"></g>';
  mark(chosen);
}
function mark(j){
  chosen=Math.max(0,Math.min(j,points.length-1));
  const {x,y,top,bottom}=dims, cx=x(chosen);
  $('chart').setAttribute('aria-valuenow',chosen);
  $('chart').setAttribute('aria-valuetext',dates[points[chosen]]);
  $('asof').value=chosen;
  let cursor='<line x1="'+cx+'" x2="'+cx+'" y1="'+top+'" y2="'+bottom+'" stroke="#7f9db2" stroke-dasharray="4 3"/>';
  for(const k of keys){
    const v=values[k][chosen];
    $('number-'+k).textContent=mode==='nav'?num(v,4):pct(v);
    $('legend-'+k).setAttribute('aria-pressed',!hidden.has(k));
    if(!hidden.has(k))cursor+='<circle cx="'+cx+'" cy="'+y(v)+'" r="3.6" fill="white" stroke="'+colors[k]+'" stroke-width="1.9"/>';
  }
  $('marker').innerHTML=cursor;
}
function bindChart(){
  $('legend').innerHTML=keys.map(k=>'<button id="legend-'+k+'" style="--c:'+colors[k]+'">'+label(k)+
    '<span id="number-'+k+'"></span></button>').join('');
  keys.forEach(k=>$('legend-'+k).onclick=()=>{
    if(hidden.has(k))hidden.delete(k);else if(hidden.size<5)hidden.add(k);else hidden.clear();
    draw();
  });
  $('chart').onclick=e=>mark(Math.round((e.clientX-$('chart').getBoundingClientRect().left-dims.left)/
    (dims.right-dims.left)*(points.length-1)));
  $('chart').onkeydown=e=>{
    const movement={ArrowRight:chosen+1,ArrowLeft:chosen-1,Home:0,End:points.length-1};
    if(Object.hasOwn(movement,e.key)){e.preventDefault();mark(movement[e.key]);}
    if(e.key==='Enter')$('inspect').click();
  };
  $('asof').onchange=e=>mark(+e.target.value);
  document.querySelectorAll('[data-period]').forEach(b=>b.onclick=()=>showPeriod(b.dataset.period));
  document.querySelectorAll('[data-mode]').forEach(b=>b.onclick=()=>{mode=b.dataset.mode;showPeriod(period);});
  document.querySelectorAll('[data-jump]').forEach(b=>b.onclick=()=>{
    mode='nav';hidden.clear();showPeriod(b.dataset.jump);$('curve').scrollIntoView({block:'start'});
  });
  $('inspect').onclick=()=>jump('holdings','','','','',dates[points[chosen]]);
  $('fills').onclick=()=>jump('trades','','','','',dates[points[chosen]]);
  showPeriod('all');
  new ResizeObserver(draw).observe($('chart'));
}
const tabs={trades:'逐笔成交',holdings:'每日持仓',daily:'日结',orders:'买卖意图',closed:'平仓',open:'未平仓',
  conflicts:'同股冲突',comparison:'E 信号匹配',attribution:'逐日贡献',sleeves:'A 子账',dividends:'股息',inputs:'样本'};
const columns={
  control_status:'E 单策略',plan_status:'组合内 E',control_qty:'基准股数',plan_qty:'组合股数',control_amount:'基准金额',
  plan_amount:'组合金额',cash_flow:'净现金流',cumulative_pnl:'累计净损益',
  date:'日期',trade_date:'成交或尝试日',signal_date:'信号日',strategy:'账户',owner:'归属',symbol:'代码及名称',side:'方向',
  quantity:'股数',fill_price:'成交价',amount:'成交额',total_fee:'显性费用',slippage:'滑点',cash_after:'成交后现金',
  position_after:'成交后股数',rank:'买入排队',pool_rank:'全池名次',target_weight:'预算比例',commission:'佣金',transfer_fee:'过户费',
  stamp_tax:'印花税',raw_open:'开盘价',net_pnl:'净损益',net_return:'净收益率',reason:'依据',shares:'股数',sellable:'可卖股数',
  close:'收盘价',market_value:'市值',entry_date:'买入日期',hold_days:'持有日',suspended:'停牌',status:'状态',trigger:'触发',
  detail:'详情',exit_date:'卖出日期',fees:'显性费用',dividend_income:'股息',entry_quantity:'买入股数',entry_price:'买入价',
  exit_price:'卖出价',delay_days:'延迟天数',entry_reason:'买入依据',exit_reason:'退出依据',entry_cost_total:'买入总成本',
  ex_date:'除权日',record_date:'登记日',pay_date:'派息日',settled_date:'到账日',shares_entitled:'登记股数',cash_div_per_share:'每股现金',
  gross_cash_amount:'现金股息',bonus_shares:'送转股数',share_listing_date:'新增股上市日',chosen:'保留归属',blocked:'让位归属',
  equity:'权益',cash:'现金',receivable:'应收',nav:'净值',drawdown:'回撤',positions:'持仓数',usage:'仓位',paid:'现金到账',
  entitled:'新增应收',buys:'买入',sells:'卖出',squeezed:'挤出',pool_size:'排名池',e_positions:'E 持仓',anchor_positions:'突破持仓',
  exit_type:'退出类型',year:'年度',code:'代码',name:'名称',board:'板块',bars:'日线数',actions:'公司行为',st_days:'ST 天数'
};
const flag={True:'是',False:'否',1:'是',0:'否'};
const statuses={filled:'成交',rejected:'拒单',squeezed:'挤出',end:'末日待执行',success:'纳入',skipped:'跳过',failed:'失败'};
const conflictTypes={both:'同股双买',held:'已有持仓',exit:'原持仓退出'};
const mappings={control_status:statuses,plan_status:{...statuses,held:'突破已持有',exit:'突破在退出'},owner:names,blocked:names,chosen:names,side:{BUY:'买入',SELL:'卖出'},status:statuses,
  trigger:{...names,golden:'金叉',extra:'突破',both:'双重条件',exit:'退出',strong_reclaim:'反攻'},
  board:{STAR:'科创板',CHINEXT:'创业板',MAINBOARD:'主板',OTHER:'其他'}};
const money='control_amount plan_amount cash_flow cumulative_pnl fill_price amount total_fee slippage cash_after commission transfer_fee stamp_tax raw_open net_pnl close market_value fees dividend_income entry_price exit_price entry_cost_total gross_cash_amount equity cash receivable paid entitled'.split(' ');
const rates=['drawdown','usage','target_weight','net_return'];
const longFields=['reason','entry_reason','exit_reason','detail'];
const idleDates=new Set(daily[E].filter(d=>+d.positions===0).map(d=>d.date));
const filters={
  comparison:{base:'基准买入',same:'同日同股成交',squeezed:'名额已满',prior:'突破已持有或在退出',rejected:'买单被拒',more:'额外成交'},
  trades:{buy:'买入成交',sell:'卖出成交',forced:'调出卖出',nextYear:'跨年订单成交'},
  orders:{buy:'买入意图',sell:'卖出意图',filled:'全部成交',squeezed:'名额挤出',rejectAll:'全部拒单',
    rejected:'买入拒单',lot:'一手资金不足',endbuy:'末日待买',end:'全部末日意图'},
  daily:{idle:'E 单策略空仓日',sep2024:'2024 年 9 月',zero:'本账户空仓日'},
  closed:{win:'盈利',loss:'亏损',cross:'跨年平仓'},
  conflicts:{...conflictTypes,c_weight:'E 买入让位',ma_anchor_break:'突破买入让位'},
  inputs:{success:'纳入',skipped:'跳过',failed:'失败'}
};
const dayFields={comparison:'signal_date',attribution:'date',daily:'date',trades:'trade_date',holdings:'date',closed:'exit_date',conflicts:'date',open:'entry_date',
  dividends:'ex_date',orders:'trade_date',sleeves:'date',inputs:'year'};
const dailyHead='date strategy equity nav drawdown cash receivable market_value positions e_positions anchor_positions usage paid entitled buys sells squeezed pool_size'.split(' ');
const inputHead='year code name board status reason bars actions suspended st_days'.split(' ');
detail.daily=[dailyHead,keys.flatMap(k=>daily[k].map(r=>dailyHead.map(h=>r[h])))];
detail.inputs=[inputHead,inputs.map(r=>inputHead.map(h=>r[h]))];
const options=(all,map)=>'<option value="">'+all+'</option>'+Object.entries(map).map(([k,v])=>'<option value="'+k+'">'+v+'</option>').join('');
function cell(k,v){
  if(v===''||v==null)return '—';
  if(k==='strategy')return label(v);
  if(k==='symbol')return esc(v+' '+(stock[v]||''));
  if(k==='suspended'&&tab!=='inputs')return flag[v]??esc(v);
  if(k==='reason'&&tab==='conflicts')return conflictTypes[v]??esc(v);
  if(mappings[k])return esc(mappings[k][v]??v);
  if(money.includes(k))return num(v);
  if(rates.includes(k))return pct(v);
  if(k==='nav')return num(v,4);
  return esc(v);
}
let tab,filtered=[],page=0;
const pageSize=18;
function render(){
  const [head]=detail[tab],start=page*pageSize,n=filtered.length;
  const names=head.map(k=>{
    if(k==='trade_date'&&tab==='trades')return '成交日';
    if(k==='reason'&&tab==='conflicts')return '冲突类型';
    if(k==='suspended'&&tab==='inputs')return '停牌股日';
    return columns[k]||k;
  });
  const rows=filtered.slice(start,start+pageSize).map(row=>'<tr>'+head.map((k,i)=>{
    const cls=longFields.includes(k)?'long':money.includes(k)||rates.includes(k)||k==='nav'?'num':'';
    return '<td class="'+cls+'">'+cell(k,row[i])+'</td>';
  }).join('')+'</tr>');
  if(!rows.length)rows.push('<tr><td colspan="'+head.length+'">此条件下没有记录。可重置筛选或切换明细类别。</td></tr>');
  table('recordsTable',names,rows);
  $('count').textContent=tabs[tab]+'　共 '+count(n)+' 条'+(n?'，当前 '+count(start+1)+'–'+count(Math.min(start+pageSize,n))+' 条':'');
  $('page').textContent=(n?page+1:0)+' / '+Math.ceil(n/pageSize);
  $('prev').disabled=page===0;
  $('next').disabled=start+pageSize>=n;
  $('recordsTable').parentElement.scrollTop=0;
}
function match(k,row,i){
  if(tab==='comparison'&&k){
    const base=row[i.control_status]==='filled',phase=row[i.plan_status];
    if(k==='more')return !base&&phase==='filled';
    if(k==='base')return base;
    if(k==='same')return base&&phase==='filled';
    if(k==='prior')return base&&['held','exit'].includes(phase);
    return base&&phase===k;
  }
  switch(k){
    case '':return true;
    case 'buy':return row[i.side]==='BUY';
    case 'sell':return row[i.side]==='SELL';
    case 'forced':return row[i.exit_type]==='rebalance';
    case 'nextYear':return row[i.signal_date].slice(0,4)!==row[i.trade_date].slice(0,4);
    case 'rejectAll':return row[i.status]==='rejected';
    case 'rejected':return row[i.status]==='rejected'&&row[i.side]==='BUY';
    case 'lot':return row[i.status]==='rejected'&&row[i.side]==='BUY'&&row[i.detail].startsWith('INSUFFICIENT_CASH');
    case 'endbuy':return row[i.status]==='end'&&row[i.side]==='BUY';
    case 'win':return +row[i.net_pnl]>0;
    case 'loss':return +row[i.net_pnl]<0;
    case 'cross':return row[i.entry_date].slice(0,4)!==row[i.exit_date].slice(0,4);
    case 'zero':return +row[i.positions]===0;
    case 'idle':return idleDates.has(row[i.date]);
    case 'sep2024':return row[i.date].startsWith('2024-09');
    default:return tab==='conflicts'?row[i.blocked]===k||row[i.reason]===k:row[i.status]===k;
  }
}
function filter(){
  const [head,rows]=detail[tab],indices=Object.fromEntries(head.map((k,i)=>[k,i]));
  const k=$('account').value,o=$('ownerKey').value,y=$('year').value,kind=$('filter').value;
  const q=$('search').value.trim().toUpperCase();
  filtered=rows.filter(row=>{
    if(k&&row[indices.strategy]!==k||o&&row[indices.owner]!==o)return false;
    const d=row[indices[dayFields[tab]]]||row[indices.signal_date];
    if(y&&!d.startsWith(y))return false;
    if(!match(kind,row,indices))return false;
    if(!q)return true;
    const s=row[indices.symbol]||row[indices.code]||'';
    return [s,stock[s],row[indices.name],d,row[indices.signal_date],row[indices.entry_date]].some(z=>z&&z.toUpperCase().includes(q));
  });
  if(tab==='inputs'){
    $('download').hidden=!y;
    $('download').href='inputs/'+y+'.csv';
    $('download').textContent=y+' 资格表 CSV';
  }else{
    $('download').hidden=false;
    $('download').href=tab+'.csv';
    $('download').textContent='原始 CSV';
  }
  page=0;render();
}
function selectTab(t,k='',owner='',f='',year='',search=''){
  tab=t;
  document.querySelectorAll('[data-detail]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.detail===tab));
  const accountKeys=tab==='conflicts'?['shared','reserve']:tab==='sleeves'?['half']:['comparison','attribution'].includes(tab)?plans:keys;
  $('account').hidden=tab==='inputs';
  $('account').innerHTML=options('全部账户',Object.fromEntries(accountKeys.map(v=>[v,names[v]])));
  $('account').value=accountKeys.includes(k)?k:'';
  $('ownerKey').hidden=!detail[tab][0].includes('owner');
  $('ownerKey').value=$('ownerKey').hidden?'':owner;
  $('year').value=year;
  $('filter').innerHTML=options('全部分类',filters[tab]||{});
  $('filter').hidden=!filters[tab];
  $('filter').value=f;
  $('search').value=search;
  $('recordsTable').parentElement.scrollLeft=0;
  $('scope').textContent=({
    comparison:'只有 E 单策略或组合内 E 至少一边买入成交的信号才进入此表，按信号日分年。',
    attribution:'当日损益等于该归属当日净现金流与持仓市值变化之和，包含股息归属。',
    trades:'A 的“成交后现金”指相应子账的可用现金，B、C 为共享账户。股数、价格和成本按实际成交列示。',
    inputs:'按名单当年的资格计数，预热日纳入日线、停牌和公司行为数量。选定年份后可下载该年全部 300 行。',
    orders:'按尝试成交日划分年度，末日信号按信号日归属。被同股规则挡下的意图在冲突表中单列。',
    closed:'按退出日分年。跨年平仓的单笔损益包含前一年度持有期间的变化。',
    open:'按买入日分年，所列均为 2026-11-30 尚未平仓的持仓。',
    holdings:'每个交易日收盘仍持有的股票各占一行，A 的两份子账分列。',
    conflicts:'事前规则决定保留归属。获得优先权不保证次日买入成交。',
    daily:'净值以原始 10 万元为基准，回撤高点跨年延续。E 空仓日按 E 单策略收盘持仓确定。'
  })[tab]||'按实际记账日期展示。';
  filter();
}
function jump(...args){selectTab(...args);$('records').scrollIntoView({block:'start'});}
function records(){
  $('ownerKey').innerHTML=options('全部归属',Object.fromEntries(controls.map(v=>[v,names[v]])));
  $('year').innerHTML=options('全部年份',Object.fromEntries(years.map(y=>[y,y])));
  $('detailTabs').innerHTML=Object.entries(tabs).map(([k,v])=>'<button data-detail="'+k+'">'+v+'</button>').join('');
  document.querySelectorAll('[data-detail]').forEach(b=>b.onclick=()=>selectTab(b.dataset.detail,$('account').value));
  for(const key of ['account','ownerKey','year','filter'])$(key).onchange=filter;
  $('search').oninput=filter;
  $('reset').onclick=()=>selectTab(tab);
  $('prev').onclick=()=>{page--;render();};
  $('next').onclick=()=>{page++;render();};
  document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{
    const r=b.dataset;jump(r.tab,r.k,r.owner,r.class,r.y);
  });
  selectTab('trades');
}
overview();
bindChart();
records();
</script>
</body>
</html>
"""
