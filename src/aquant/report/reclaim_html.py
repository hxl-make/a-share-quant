"""实验 #33。按表压缩重复行，把所有账户的筛选与曲线保存在单个离线页面。"""

import csv
import json
from pathlib import Path


# 同一订单、持仓或日账可在多个参数组合完全相同，按所显示的字段只保存一次。
DETAIL = {
    "daily": "date equity positions cash market_value receivable drawdown buys sells paid entitled squeezed pool_size",
    "holdings": "date symbol name hold_days shares sellable close market_value entry_date suspended",
    "orders": ("signal_date trade_date symbol name side status detail rank pool_rank fill_price quantity amount "
               "total_fee slippage commission transfer_fee stamp_tax raw_open cash_after position_after exit_type"),
    "closed": ("symbol name entry_signal pool_rank pool_size strength entry_date exit_date hold_days exit_type "
               "net_pnl net_return fees slippage gross_rate cost_rate entry_price exit_price entry_quantity "
               "quantity dividend_income exit_signal delay_days entry_cost_total exit_proceeds_net"),
    "monthly": "month buys sells unique_buys fees slippage net_pnl net_return turnover end_equity",
    "dividends": ("symbol record_date ex_date pay_date shares_entitled cash_div_per_share gross_cash_amount "
                  "bonus_shares settled_date bonus_ratio share_listing_date"),
    "leaders": ("date symbol name pool_rank pool_size strength qualified close_t c1 c2 signal_amount prev_amount up5"),
}


def _read(folder, key):
    with (folder / f"{key}.csv").open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _pack(folder, key, columns):
    fields = columns.split()
    groups, pool = {}, {}
    with (folder / f"{key}.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f)
        header = next(rows)
        ix = [header.index(k) for k in fields]
        year = header.index("year")
        scenario = header.index("scenario") if key != "leaders" else None
        for row in rows:
            group = row[year] + ("/" + row[scenario] if scenario is not None else "")
            item = tuple(row[i] for i in ix)
            groups.setdefault(group, []).append(pool.setdefault(item, len(pool)))
    return [fields, list(pool), groups]


def write_html(folder):
    folder = Path(folder)
    names = ("summary", "grid", "benchmark", "concentration", "periods", "bootstrap", "winners",
             "market_context", "industries", "signal_context", "attribution")
    data = {key: _read(folder, key) for key in names}
    data["baseline"] = [r for r in _read(folder, "inputs/portfolio21") if r["strategy"] == "ma_anchor_break"]
    data["details"] = {key: _pack(folder, key, columns) for key, columns in DETAIL.items()}
    if len(data["grid"]) != 81 or len(data["summary"]) != 164:
        raise ValueError("报告需要两期完整网格和两次去四笔重播。")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    output = folder / "index.html"
    output.write_text(_HTML.replace("__PAYLOAD__", payload), encoding="utf-8", newline="\n")
    return output


_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>反攻领先 · 两期收益归因与稳健性诊断</title>
<style>
*{box-sizing:border-box}
:root{--ink:#142f40;--dim:#526a7b;--line:#dce5e7;--teal:#006e64;--sea:#ebf5f4;--loss:#a7462b;--paper:#f3f6f7}
body{background:var(--paper);color:var(--ink);font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;margin:0}
main{width:min(1360px,94%);margin:25px auto 44px}
h1,h2,h3,p{margin:0}h1{font-size:clamp(24px,3.4vw,34px);letter-spacing:-.6px}h2{font-size:19px}h3{font-size:15px}
small,.note,footer,summary{font-size:13px;color:var(--dim)}
.flex,.spread,nav,header{display:flex;align-items:center;flex-wrap:wrap;gap:9px}
.spread,header{justify-content:space-between}
a{color:#145875;text-underline-offset:3px}
button,input,select{font:inherit;color:inherit;border:1px solid #c4d5da;background:white;border-radius:7px;padding:6px 11px;max-width:100%}
button,select,summary{cursor:pointer}
button:hover,select:hover{border-color:var(--teal);box-shadow:0 0 0 1px var(--teal)}
button[aria-pressed=true]{background:var(--ink);border-color:var(--ink);color:white}
button:focus-visible,select:focus-visible,input:focus-visible,svg:focus-visible{outline:3px solid #da9629;outline-offset:2px}
button:disabled{opacity:.5;cursor:auto}
.tag{font-size:12px;font-weight:700;letter-spacing:2px;color:var(--teal)}
.tag:before{content:"";display:inline-block;width:24px;height:4px;background:var(--teal);margin:0 8px 3px 0}
article,section,.hero,.banner{border:1px solid var(--line);border-radius:14px;background:white;padding:19px;min-width:0}
section,article,.banner,.hero{margin-top:14px;scroll-margin-top:12px}
section>p,article>p,.note{margin-top:8px}
.cols{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(0,1fr);gap:14px}
.equal{grid-template-columns:repeat(2,minmax(0,1fr))}
.banner{background:#123548;color:#f4fafb;border:0;display:grid;grid-template-columns:1.55fr repeat(3,1fr);gap:22px;align-items:center}
.banner>div+div{border-left:1px solid #537080;padding-left:20px}
.banner b{display:block;font-size:25px;line-height:1.35}
.banner span{color:#a4e9d8;font-weight:600;font-size:13px}
.banner small{color:#d6e4eb}
.banner strong{font-size:18px;display:block}
.scroll{width:100%;overflow:auto;margin-top:11px}
table{border-spacing:0;border-collapse:separate;width:100%;font-size:13px;white-space:nowrap;text-align:right}
th,td{padding:8px 9px;border-bottom:1px solid #e2e9ec}
th{background:#eff4f5;color:#415c69;font-weight:600;position:sticky;top:0;z-index:1}
th:first-child,td:first-child{text-align:left;position:sticky;left:0}
th:first-child{z-index:2}td:first-child{background:white}
tbody tr:hover td{background:#eef7f7}
tbody tr:last-child td{border-bottom:0}
.positive{color:var(--teal)}.negative{color:var(--loss)}
strong.positive,strong.negative{font-weight:650}
#chart{width:100%;height:246px;display:block;touch-action:pan-y;cursor:crosshair}
#legend{gap:6px 18px;margin-top:8px}#legend span{font-size:13px;font-weight:600}
#legend i{width:15px;display:inline-block;border-top:3px solid;vertical-align:middle;margin-right:5px}
#legend b{margin-left:6px}
.call{background:#eef6f6;border-radius:9px;padding:12px 14px;margin-top:14px;line-height:1.8}
#quick th,#quick td{padding:9px 6px}
nav{gap:7px 17px;padding:15px 4px 0;font-size:13px}
nav a{text-decoration:none}nav a:hover{text-decoration:underline}
.note code{color:var(--ink)}
.gridwrap{overflow:auto;margin-top:15px}
#grid{display:grid;gap:10px;grid-template-columns:repeat(3,minmax(266px,1fr));min-width:832px}
.facet{padding:11px;border:1px solid var(--line);border-radius:10px}
.facet h3{font-size:13px;display:flex;justify-content:space-between;align-items:center}
.facet h3 span{font-size:12px;color:var(--dim);font-weight:400}
.matrix{display:grid;grid-template-columns:38px repeat(3,1fr);text-align:center;align-items:center;gap:4px;margin-top:5px;font-size:13px}
.matrix small{font-size:12px}
#grid button{font-size:13px;border:1px solid transparent;padding:6px 1px;border-radius:5px;position:relative;color:#143344;font-weight:600}
#grid button[data-adj="1"]:before{content:"";position:absolute;left:4px;top:4px;border-radius:50%;width:5px;height:5px;background:#335e74}
#grid button[data-origin="1"]{border:2px solid var(--ink);padding:5px 0}
#grid button[aria-pressed=true]{box-shadow:0 0 0 2px #c98409;z-index:1}
#grid button:hover{border-color:var(--ink)}
#gridInfo{font-weight:600;margin-top:10px}
.link{border:0;background:transparent;padding:2px 3px;color:#165e77;text-decoration:underline;text-underline-offset:3px}
#records .scroll{max-height:470px}
#records td.long{max-width:260px;min-width:160px;white-space:normal;text-align:left}
#tabs{margin:14px 0 10px;gap:6px}#tabs button{font-size:13px}
#pager{margin-top:10px}
#search{width:min(290px,100%)}
#filterNote{background:var(--sea);border:0;color:var(--teal)}
#choice{padding:9px 12px;border-radius:8px;background:var(--sea);margin-top:14px}
footer{margin:18px 4px}
details{margin-top:10px}
@media(max-width:1100px){.cols{grid-template-columns:minmax(0,1fr);gap:0}.banner{gap:12px}.banner>div+div{padding-left:10px}}
@media(max-width:740px){main{width:95%;margin:14px auto}.banner{grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.banner b{font-size:21px}.banner strong{font-size:16px}.banner>div:nth-child(3){border:none;padding:0}article,section,.hero,.banner{padding:14px}th,td{padding:7px 8px}#chart{height:210px}h2{font-size:17px}#legend{gap:5px 10px}#legend span{font-size:12px}button,select{padding:6px 8px}small,.note{font-size:12px}}
</style></head>
<body><main>
<div id="overview">
<header>
 <div><div class="tag">A 股策略研究　/　实验 33</div>
 <h1>反攻领先，盈利有多稳？</h1>
 <p class="note">全池涨幅前五　·　急跌后放量收复　·　次日开盘买入　·　原版持有上限 3 日</p></div>
 <div class="flex"><button data-year="2025">2025 全年</button><button data-year="2026">2026 年 1–11 月</button></div>
</header>
<div class="banner" id="kpi"></div>
<div class="cols">
 <article>
  <div class="spread"><h2>组合净值</h2><small id="range"></small></div>
  <div id="legend" class="flex"></div>
  <svg id="chart" role="slider" tabindex="0" aria-label="选择交易日" aria-valuemin="0"></svg>
  <div class="spread"><select id="asof" aria-label="选择日期"></select><small>点击曲线锁定日期，回车查持仓</small>
  <div class="flex"><button id="onDay">当日排名</button><button id="inspect">当日持仓</button></div></div>
 </article>
 <article>
  <div class="spread"><h2>本期比较</h2><small id="sample"></small></div>
  <div class="scroll"><table id="quick"></table></div>
  <div class="call" id="stress"></div>
  <p class="note">原版即 #31 反攻领先。去四笔重播根据事后结果屏蔽每年净盈利最高的四次买入，再按实际现金下单。这个压力情景不能用于交易。</p>
 </article>
</div>
</div>
<nav><a href="#reason">盈亏归因</a><a href="#tails">四笔大赢家</a><a href="#time">季度与月份</a><a href="#chance">抽样波动</a><a href="#context">市场和行业</a><a href="#sensitivity">81 格参数</a><a href="#ledger">成本与计数</a><a href="#records">逐笔核账</a></nav>
<section id="reason">
 <div class="spread"><h2>两期差异主要来自亏损收窄</h2><a download href="concentration.csv">两期归因 CSV</a></div>
 <div class="scroll"><table id="bridge"></table></div>
 <p id="attribution" class="call"></p>
 <div class="scroll"><table id="exitReasons"></table></div>
 <p class="note">盈亏比按平均盈利金额除以平均亏损绝对值计算。保本胜率沿用该期实际盈亏幅度反推。平仓含归属股息和成本，账户还含期末未平仓市值和应收。</p>
</section>
<section id="tails">
 <div class="spread"><h2>原版最赚钱的四笔交易</h2><a download href="winners.csv">平仓前四 CSV</a></div>
 <div class="scroll"><table id="winners"></table></div><p id="tailNote" class="call"></p>
 <p class="note">按平仓净利金额从大到小排序。点击股票名查看原交易。昨跌、今涨为信号日前一日及当日的可比收盘涨跌幅，成交额比一栏为当日成交额除以前一日成交额。</p>
</section>
<section id="time">
 <div class="spread"><h2>损益落在哪些月份？</h2><a download href="periods.csv">月度、季度 CSV</a></div>
 <p class="call" id="timeNote"></p>
 <div class="scroll"><table id="periods"></table></div>
 <p class="note">原版账户按月末、季末权益计收益，四笔大赢家的贡献按平仓月份归属。去掉该期是将其收益因子从整段复利中移除，未重排交易。2026 年第四季度仅含 10 月和 11 月。</p>
</section>
<section id="chance">
 <div class="spread"><h2>相同日收益换个顺序和组合，结果能差多少？</h2><a download href="bootstrap.csv">抽样结果 CSV</a></div>
 <div class="scroll"><table id="bootstrap"></table></div>
 <p class="call" id="riskNote"></p>
 <details><summary>重采样方法与限制</summary><p class="note">去掉前 20 个强制预热日，保留其余空仓日。以原版账户日对数收益为单位，随机等概率选择起点，连续取 5、10、20 个交易日，越过期末就循环到期初。有放回抽取多个块，截取至原观察期长度。每档 20,000 次，PCG64 种子为 33000000 加年份乘 100 再加块长，线性插值得到复合净收益分位数。尾频率把日对数收益减去样本均值后重新累计，统计达到原观察值的次数，分子分母各加 1。区块只保留部分时间相关性，不能消除行情切换、选股和多轮试验偏差。</p></details>
</section>
<section id="context">
 <div class="spread"><h2>市场环境与行业分布</h2><a download href="market_context.csv">市场分组 CSV</a></div>
 <p class="call" id="environment"></p><div class="scroll"><table id="market"></table></div>
 <p class="note">沪深 300 涨跌按信号日划分。上涨占比为全市场上涨家数除以上涨与下跌家数之和。波动为日收益样本标准差，未年化。每一对条件单独分组，不能跨组相加。交易结果按买入信号日归属，仅计已平仓交易。</p>
 <div class="spread" style="margin-top:17px"><h3>原版买单所属行业</h3><a download href="industries.csv">行业 CSV</a></div>
 <div class="scroll" style="max-height:344px"><table id="industries"></table></div>
 <p class="note">点击行业名称查买单。按信号日查询 BaoStock 的证监会行业分类，股票数按实际买入去重。天赐材料按该数据源列为 C39，其他分类体系可能给出 C26。同一分类不代表同一题材或产业链。历史分类可能修订。指数和行业仅供事后解释，未用于下单。</p>
</section>
<section id="sensitivity">
 <div class="spread"><h2>81 格参数敏感性</h2><div class="flex"><select id="metric" aria-label="热图指标"><option value="net_return">本期净收益</option><option value="win_rate">本期胜率</option><option value="hits">两期严格胜出项数</option></select><a download href="grid.csv">全部参数 CSV</a></div></div>
 <p class="note">每张小表固定排名上限和到期日。行是止损，列是止盈。黑框为原版，圆点表示只改一项的八个邻格，金框表示所选参数。点击任一格查看两期比较、成本和原始记录。</p>
 <p id="gridInfo"></p>
 <div class="gridwrap"><div id="grid"></div></div>
 <p class="note">正收益为青色，负收益为橙色。切换胜率或项数后，颜色越深代表数值越大。通过需要两期净收益与胜率均严格高于 #21 前高突破组合，持平也不算。全表用于检查敏感性，不能事后挑一格当作新验证。</p>
</section>
<section id="ledger">
 <div class="spread"><h2>核对所选账户</h2><div class="flex"><select id="scenario" aria-label="选择参数或压力情景"></select><button id="backChart">回看净值</button><a href="summary.csv" download>账户汇总 CSV</a></div></div>
 <div id="choice"></div>
 <div class="scroll"><table id="summary"></table></div>
 <p class="note">每个参数、每个区间独立以 100 万元起算。空仓率含预热日。累计换手为买卖总额之半除以日均权益。每笔平均收益只计平仓。</p>
 <h3 style="margin-top:17px">两期成本拆解</h3><div class="scroll"><table id="costs"></table></div>
 <p class="note">金额单位为元。按实际成交路径加回显性费用和滑点得到组合毛损益，含未平仓部分的已付成本。毛损益不为正时不列成本占毛利比。单笔往返成本按各笔费用与滑点除以归属入场成本等权平均。</p>
 <h3 style="margin-top:17px">买单去向与资金核对</h3><div class="scroll"><table id="checks"></table></div>
 <p class="note">发单含末日未执行，拒卖按受阻次数计算。完整核账请在仓库运行 <code>python tools/verify_issue33.py</code>。</p>
</section>
<section id="records">
 <div class="spread"><h2>逐笔与逐日复核</h2><a id="download" download>本表 CSV</a></div>
 <div id="tabs" class="flex"></div>
 <div class="flex"><strong id="active"></strong><input id="search" type="search" aria-label="搜索" placeholder="搜日期、代码、名称或原因">
 <select id="kind" aria-label="分类"></select><button id="filterNote" hidden></button><button id="reset">重置筛选</button></div>
 <p class="note" id="hint"></p>
 <div class="scroll"><table><thead id="columns"></thead><tbody id="rows"></tbody></table></div>
 <div class="spread" id="pager"><span id="count"></span><div class="flex"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div></div>
</section>
<footer>
 <p><b>解释范围</b>　2025 年股票池含事后选股偏差。2026 年沪深 300 可比样本仅 242 只，覆盖至 11 月末。样本和年份同时变化，无法分开归因，且历次试验已观察这些数据。本次没有全新盲测，不能据此认定策略可上线。</p>
 <p>全池先排前 N，再判断昨日跌幅至少 3%、今日收复前日收盘且成交额高于昨日。持仓也参与排名，买不到不递补。每只预算 20%，最多五只。收盘依次检查止损、止盈、低于昨收且低于五日线、持有到期。次日开盘先卖后买。涨停拒买、跌停拒卖并重试卖单，日线无法还原盘口和真实冲击成本。</p>
 <p><a download href="ranks.csv">全池逐日排名</a>　<a download href="leaders.csv">前七名判定</a>　<a download href="benchmark.csv">#21 每日账本</a>　<a download href="inputs/market33.csv">指数与宽度</a>　<a download href="inputs/industry33.csv">行业映射</a></p>
</footer></main>
<script>
'use strict';
const data=__PAYLOAD__;
const $=id=>document.getElementById(id), all=s=>[...document.querySelectorAll(s)];
const money=(v,n=2)=>Number(v).toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n});
const pct=(v,n=2)=>v===''||v==null?'—':money(v*100,n)+'%';
const tint=(v,s)=>'<strong class="'+(+v>0?'positive':+v<0?'negative':'')+'">'+s+'</strong>';
const rp=v=>tint(v,pct(v)), amt=v=>tint(v,money(v));
const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const base='r5_d3_l3_p5', drop='drop4', years=['2025','2026'];
const cells=Object.fromEntries(data.grid.map(c=>[c.scenario,c]));
const desc=c=>'前 '+c.top+' 名 · '+c.days_limit+' 日 · 止损 '+c.loss_pct+'% · 止盈 '+c.profit_pct+'%';
const title=k=>k===base?'#31 原版':k===drop?'去四笔重播':desc(cells[k]);
const reason={stop:'止损',take:'止盈',weak:'走弱',timeout:'到期'};
const cache=new Map();
let year='2025', selected=base, day=0, pinned=false, lines=[], geom;
function group(key,y=year){return data[key].filter(r=>r.year===y)}
function detail(key,scenario=selected,y=year){
  const code=y+(key==='leaders'?'':'/'+scenario), index=key+code;
  if(!cache.has(index)){
    const [fields,rows,lookup]=data.details[key];
    cache.set(index,(lookup[code]||[]).map(i=>Object.fromEntries(fields.map((f,j)=>[f,rows[i][j]]))));
  }
  return cache.get(index);
}
const summary=(k,y=year)=>group('summary',y).find(r=>r.scenario===k);
const gridHits=data.grid.filter(c=>c.passed==='1').length;
const adjacent=data.grid.filter(c=>c.adjacent==='1');
function table(id,headers,rows){
  $(id).innerHTML='<thead><tr>'+headers.split('|').map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+
    rows.map(row=>'<tr>'+row.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody>';
}
const link=(text,i)=>'<button class="link" data-idx="'+i+'">'+esc(text)+'</button>';
function drawOverview(){
  const a=summary(base),d=summary(drop),ref=group('baseline')[0],c=group('concentration')[0];
  const labels=['#21 前高突破','#31 原版','去四笔重播'],stats=[ref,a,d];
  lines=[group('benchmark'),detail('daily',base),detail('daily',drop)];
  if(![base,drop].includes(selected)){lines.push(detail('daily'));labels.push('所选参数');stats.push(summary(selected))}
  $('kpi').innerHTML='<div><span>原版严格胜出 '+cells[base].hits+' / 4 项</span><strong>两期检验未通过</strong><small>全网格 '+gridHits+' / 81 格四项全胜，未验证优化版</small></div>'+
    '<div><span>本期原版净收益</span><b>'+pct(a.net_return)+'</b><small>毛收益 '+pct(a.gross_return)+'　·　回撤 '+pct(a.max_drawdown)+'</small></div>'+
    '<div><span>原版胜率</span><b>'+pct(a.win_rate)+'</b><small>'+a.wins+' 胜 / '+a.closed+' 笔　·　均笔 '+money(a.expect_pnl)+' 元</small></div>'+
    '<div><span>事后去四笔重播</span><b>'+pct(d.net_return)+'</b><small>重新撮合　·　'+money(d.net_pnl)+' 元</small></div>';
  $('range').textContent=lines[0][0].date+' — '+lines[0].at(-1).date+'　·　'+a.days+' 个交易日';
  $('sample').textContent=(year==='2025'?'冻结股票池':'沪深 300 可比股')+' · '+a.symbols+' 只';
  table('quick','账户|净收益|胜率|最大回撤',stats.map((r,i)=>[labels[i],rp(r.net_return),pct(r.win_rate),pct(r.max_drawdown)]));
  $('stress').innerHTML='四笔合赚 <b>'+money(c.top4_pnl)+'</b> 元，占全部盈利交易的 <b>'+pct(c.top4_positive_share)+'</b>。'+
    '固定原路径扣除四笔后，账户剩 '+amt(c.other_account_pnl)+' 元。屏蔽对应信号并重播后剩 '+amt(d.net_pnl)+' 元。';
  $('asof').replaceChildren(...lines[0].map(r=>new Option(r.date,r.date)));
  $('legend').innerHTML=labels.map((k,i)=>'<span style="color:'+colors[i]+'"><i></i>'+k+' <b id="nav'+i+'"></b></span>').join('');
  drawChart();
}
const colors=['#576c9a','#006d63','#bf5c20','#933486'];
function drawChart(){
  const svg=$('chart'),w=svg.clientWidth,h=svg.clientHeight,n=lines[0].length;
  const vals=lines.flat().map(r=>r.equity/1e6),lo=Math.floor(Math.min(...vals)*20)/20,hi=Math.ceil(Math.max(...vals)*20)/20;
  const x=i=>43+(w-55)*i/(n-1),y=v=>12+(h-39)*(hi-v)/(hi-lo||1);
  svg.setAttribute('viewBox','0 0 '+w+' '+h);svg.setAttribute('aria-valuemax',n-1);
  let html='';
  for(let i=0;i<=5;i++){
    const val=lo+(hi-lo)*i/5,yy=y(val);
    html+='<path d="M43 '+yy+'H'+(w-12)+'" stroke="#e3e9ed"/><text x="35" y="'+(yy+4)+'" fill="#596f7b" text-anchor="end" font-size="11">'+val.toFixed(2)+'</text>';
  }
  let last=-100;
  lines[0].forEach((r,i)=>{
    const month=+r.date.slice(5,7);
    if((i===0||month!==+lines[0][i-1].date.slice(5,7))&&x(i)-last>33){
      html+='<text x="'+x(i)+'" y="'+(h-6)+'" text-anchor="middle" fill="#596f7b" font-size="11">'+month+'月</text>';
      last=x(i);
    }
  });
  html+='<path d="M43 '+y(1)+'H'+(w-12)+'" stroke="#a0b3be" stroke-dasharray="2 3"/>';
  lines.forEach((rows,j)=>{
    const xy=rows.map((r,i)=>x(i).toFixed(2)+','+y(r.equity/1e6).toFixed(2)).join(' ');
    html+='<polyline stroke="'+colors[j]+'" stroke-width="'+(j===1?'2.6':'1.9')+'" '+(j===0?'stroke-dasharray="5 3"':'')+' fill="none" points="'+xy+'"/>';
  });
  svg.innerHTML=html+'<g id="cursor"></g>';
  geom={x,y,n,w};showDay(day);
}
function showDay(i){
  day=Math.max(0,Math.min(i,geom.n-1));const x=geom.x(day);
  $('asof').selectedIndex=day;
  $('chart').setAttribute('aria-valuenow',day);$('chart').setAttribute('aria-valuetext',lines[0][day].date);
  $('cursor').innerHTML='<path d="M'+x+' 12V'+($('chart').clientHeight-27)+'" stroke="#91a3b0" stroke-dasharray="3 3"/>'+
    lines.map((rows,j)=>{
      const val=rows[day].equity/1e6;
      $('nav'+j).textContent=val.toFixed(4);
      return '<circle cx="'+x+'" cy="'+geom.y(val)+'" r="3.5" stroke="'+colors[j]+'" stroke-width="2" fill="white"/>';
    }).join('');
}
function follow(e){showDay(Math.round((e.clientX-$('chart').getBoundingClientRect().left-43)*(geom.n-1)/(geom.w-55)))}
$('chart').onpointermove=e=>{if(!pinned&&e.pointerType!=='touch')follow(e)};
$('chart').onpointerdown=e=>{follow(e);pinned=!pinned};
$('chart').onkeydown=e=>{
  if(e.key==='Enter')return $('inspect').click();
  const target={Home:0,End:geom.n-1,ArrowLeft:day-1,ArrowRight:day+1}[e.key];
  if(target!==undefined){e.preventDefault();pinned=true;showDay(target)}
};
$('asof').onchange=e=>{pinned=true;showDay(e.target.selectedIndex)};
window.addEventListener('resize',drawChart);

function drawAnalysis(){
  const c=group('concentration')[0], a=summary(base);
  table('bridge','原版|平仓|平均盈利|平均亏损|盈亏比|保本胜率|实绩胜率|盈利合计|亏损合计|平仓净损益|未平损益|均笔净损益',
    data.concentration.map(r=>[r.year,r.closed,money(r.avg_win),money(r.avg_loss),money(r.payoff_ratio),pct(r.breakeven_win_rate),
      pct(r.win_rate),money(r.positive_pnl),money(r.negative_pnl),amt(r.closed_net_pnl),amt(r.open_net_pnl),amt(r.expect_pnl)]));
  const [old,now]=data.concentration,values=Object.fromEntries(data.attribution.map(r=>[r.component,r.contribution]));
  $('attribution').innerHTML='每笔净损益改善 <b>'+money(now.expect_pnl-old.expect_pnl)+'</b> 元。按两期平均权重拆开，平均亏损收窄贡献 <b>'+
    money(values.avg_loss)+'</b> 元，胜率变化贡献 '+money(values.win_rate)+' 元，平均盈利变化贡献 '+money(values.avg_win)+
    ' 元。这是账面拆解，不能据此认定哪项条件导致盈利。';
  table('exitReasons','原版平仓|止损 · 笔数 / 净损益|止盈 · 笔数 / 净损益|走弱 · 笔数 / 净损益|到期 · 笔数 / 净损益|平仓毛损益|费用和滑点',
    data.concentration.map(r=>[r.year,...Object.keys(reason).map(k=>{
      const rows=detail('closed',base,r.year).filter(t=>t.exit_type===k);
      return rows.length+' / '+amt(rows.reduce((s,t)=>s+Number(t.net_pnl),0));
    }),amt(r.closed_gross_pnl),money(+r.closed_fees + +r.closed_slippage)]));
  const winners=group('winners'),leaders=detail('leaders');
  table('winners','股票|信号日|昨跌|今涨|成交额比|排名|买入日|卖出日|持有日|买价|卖价|退出|净损益|净收益率',winners.map((r,i)=>{
    const s=leaders.find(t=>t.date===r.entry_signal&&t.symbol===r.symbol);
    return [link(r.name+' '+r.symbol,i),r.entry_signal,pct(s.c1/s.c2-1),pct(r.strength),money(s.signal_amount/s.prev_amount)+' 倍',
       r.pool_rank+'/'+r.pool_size,r.entry_date,r.exit_date,r.hold_days,r.entry_price,r.exit_price,reason[r.exit_type],amt(r.net_pnl),rp(r.net_return)];
  }));
  all('#winners button').forEach(b=>b.onclick=()=>{
    const r=winners[b.dataset.idx];choose(base);jump('closed','entry_signal',r.entry_signal,r.symbol);
  });
  $('tailNote').innerHTML=(c.top4_net_share?'前四笔相当于账户净利的 <b>'+pct(c.top4_net_share)+'</b>。':'账户净利为负，不计算前四笔占净利的比例。')+
    '固定原交易路径，余下 '+c.other_closed+' 笔已平仓交易合计 '+amt(c.other_closed_pnl)+' 元，均笔 '+amt(c.other_expect_pnl)+' 元。';
  const periods=group('periods').sort((x,y)=>y.frequency.localeCompare(x.frequency));
  table('periods','原版期间|收益率|净损益|买入|卖出|盈利笔数|卖出净损益|前四笔平仓贡献|费用|滑点|去掉该期后收益',
    periods.map((r,i)=>[r.frequency==='month'?link(r.period,i):'<b>'+r.period+'</b>',rp(r.net_return),amt(r.net_pnl),r.buys,r.sells,r.wins,
      amt(r.closed_net_pnl),money(r.top4_exit_pnl),money(r.fees),money(r.slippage),rp(r.without_return)]));
  all('#periods button').forEach(b=>b.onclick=()=>{choose(base);jump('trades','trade_date',periods[b.dataset.idx].period)});
  $('timeNote').innerHTML=c.positive_months+' 个月盈利，'+c.negative_months+' 个月亏损，'+c.flat_months+' 个月持平。金额最高的两个月合赚 <b>'+money(c.best_two_pnl)+
    '</b> 元'+(c.best_two_net_share?'，相当于净利的 '+pct(c.best_two_net_share):'')+'。点击月份查看当月成交。';
  const boot=group('bootstrap');
  table('bootstrap','区块长度|有效天数|原净收益|2.5% 分位|中位数|97.5% 分位|亏损频率|零增长假设下的单侧尾频率',
    boot.map(r=>[r.block+' 日',r.days,rp(r.net_return),rp(r.q025),rp(r.q50),rp(r.q975),pct(r.loss_rate),pct(r.null_p)]));
  $('riskNote').innerHTML='三种块长的中央 95% 重采样范围均跨过零。零日均对数增长假设下，重采样达到实绩的单侧尾频率为 <b>'+
    boot.map(r=>pct(r.null_p)).join(' / ')+'</b>。这些频率不能解释成靠运气的概率或未来亏损概率。';
  const market=group('market_context'), m=market.find(r=>r.scope==='all'),s=market.find(r=>r.scope==='signal_days');
  $('environment').innerHTML='沪深 300 同期涨跌 <b>'+pct(m.index_return)+'</b>，日波动 '+pct(m.index_volatility)+'。'+a.valid_days+
    ' 个有效交易日中，'+s.days+' 日发出买单，共 '+s.signals+' 次，实际买入 '+s.buys+' 次。';
  const scope={all:'全部交易日',signal_days:'发单信号日',index_up:'指数上涨',index_other:'指数平或跌',advancers:'上涨多于下跌',others:'上涨不多于下跌'};
  table('market','市场条件|日数|指数日均|日波动|日均上涨占比|日均涨停数|日均跌停数|买单|平仓|胜率|净损益|均笔收益率',
    market.map(r=>[scope[r.scope],r.days,pct(r.index_mean),pct(r.index_volatility),pct(r.mean_breadth),money(r.mean_limit_up),
      money(r.mean_limit_down),r.signals,r.closed,+r.closed?pct(r.wins/r.closed):'—',amt(r.net_pnl),rp(r.mean_return)]));
  const industries=group('industries');
  table('industries','行业|买入股数|买单|买入|平仓|盈利笔数|净损益|均笔收益率',industries.map((r,i)=>
    [link(r.industry,i),r.stocks,r.signals,r.buys,r.closed,r.wins,amt(r.net_pnl),rp(r.mean_return)]));
  all('#industries button').forEach(b=>b.onclick=()=>{choose(base);jump('signal_context','industry',industries[b.dataset.idx].industry)});
}
function drawGrid(){
  const metric=$('metric').value;
  $('gridInfo').textContent='本期 '+data.grid.filter(r=>+r['net_'+year]>0).length+' / 81 格盈利。两期四项全胜 '+gridHits+
    ' / 81 格，原版八个邻格中有 '+adjacent.filter(r=>r.passed==='1').length+' 格四项全胜。';
  let html='';
  for(const top of [3,5,7])for(const days of [2,3,4]){
    html+='<div class="facet"><h3>前 '+top+' 名 · '+days+' 日到期<span>止损 ↓　止盈 →</span></h3><div class="matrix"><small></small><small>4%</small><small>5%</small><small>6%</small>';
    for(const loss of [2,3,4]){
      html+='<small>'+loss+'%</small>';
      for(const profit of [4,5,6]){
        const key='r'+top+'_d'+days+'_l'+loss+'_p'+profit,c=cells[key],v=+(metric==='hits'?c.hits:summary(key)[metric]);
        const intensity=metric==='hits'?v/4:metric==='win_rate'?Math.max(0,(v-.25)/.38):Math.abs(v)/.22;
        const rgba=(v<0?'215,105,54,':'0,150,135,')+(.045+.34*Math.min(1,intensity));
        html+='<button data-scenario="'+key+'" data-adj="'+c.adjacent+'" data-origin="'+Number(key===base)+'" aria-pressed="'+(selected===key)+
          '" title="'+desc(c)+'，2025 净收益 '+pct(c.net_2025)+'，2026 净收益 '+pct(c.net_2026)+'" style="background:rgba('+rgba+')">'+
          (metric==='hits'?v+' / 4':pct(v))+'</button>';
      }
    }
    html+='</div></div>';
  }
  $('grid').innerHTML=html;
  all('#grid button').forEach(b=>b.onclick=()=>{choose(b.dataset.scenario);$('ledger').scrollIntoView()});
}
function drawAccount(){
  const both=years.map(y=>summary(selected,y)),g=cells[selected];
  $('scenario').value=selected;
  $('choice').textContent=title(selected)+(g?'　·　两期 '+g.hits+' / 4 项严格胜出'+(g.adjacent==='1'?'　·　原版邻格':''):'　·　事后压力情景，不参与裁决');
  table('summary','期间|净收益|胜率|盈利 / 平仓|每笔净损益|每笔净收益率|最大回撤|平均持有日|换手倍数|空仓率|持有超期笔数',
    both.map(r=>[r.year,rp(r.net_return),pct(r.win_rate),r.wins+' / '+r.closed,amt(r.expect_pnl),rp(r.expect_return),pct(r.max_drawdown),
      money(r.avg_hold),money(r.turnover),pct(r.empty_ratio),r.overdue]));
  table('costs','期间|毛收益|毛损益|佣金|过户费|印花税|费用合计|滑点|净损益|成本占毛利|单笔往返成本',
    both.map(r=>[r.year,rp(r.gross_return),amt(r.gross_pnl),money(r.commission),money(r.transfer_fee),money(r.stamp_tax),money(r.fees),
      money(r.slippage),amt(r.net_pnl),pct(r.cost_share),pct(r.mean_cost_rate,3)]));
  table('checks','期间|发单|买入|挤出|拒买|末日买单|卖出|拒卖|末日卖单|期末持股|期末权益|计数与权益',
    both.map(r=>{
      const orders=detail('orders',selected,r.year),closed=detail('closed',selected,r.year),days=detail('daily',selected,r.year),last=days.at(-1);
      const ok=(+r.buy_signals===+r.buys + +r.squeezed + +r.rejected_buys + +r.end_buys
        && +r.buys===+r.sells + +r.end_positions && +r.closed===closed.length && +r.days===days.length
        && +r.trades===orders.filter(o=>o.status==='filled').length && +r.end_equity===+last.equity
        && Math.abs(+last.cash + +last.market_value + +last.receivable - +last.equity)<.005);
      return [r.year,r.buy_signals,r.buys,r.squeezed,r.rejected_buys,r.end_buys,r.sells,r.rejected_sells,r.end_sells,r.end_positions,
        money(r.end_equity),ok?'一致':'需复查'];
    }));
}
const tabs={closed:'平仓',trades:'成交',orders:'全部订单',rejected:'拒单',squeezed:'挤出',end:'末日信号',daily:'每日权益',holdings:'持仓',monthly:'月度',
  dividends:'股息',leaders:'全池前七',signal_context:'原版信号环境'};
const labels={date:'日期',equity:'权益',positions:'持股数',cash:'现金',market_value:'市值',receivable:'应收',drawdown:'回撤',buys:'买入',sells:'卖出',
 paid:'股息到账',entitled:'新增应收',squeezed:'挤出',pool_size:'有效股数',symbol:'代码',name:'名称',hold_days:'持有日',shares:'股数',sellable:'可卖',
 close:'收盘',entry_date:'买入日',suspended:'停牌',signal_date:'信号日',trade_date:'执行日',side:'方向',status:'状态',detail:'说明',rank:'排队次序',
 pool_rank:'全池排名',fill_price:'成交价',quantity:'成交股数',amount:'成交额',total_fee:'费用',slippage:'滑点',commission:'佣金',transfer_fee:'过户费',
 stamp_tax:'印花税',raw_open:'原开盘',cash_after:'成交后现金',position_after:'成交后持股',exit_type:'退出',entry_signal:'买入信号日',strength:'当日涨幅',
 exit_date:'卖出日',net_pnl:'净损益',net_return:'净收益率',fees:'费用',gross_rate:'毛收益率',cost_rate:'往返成本率',entry_price:'买价',exit_price:'卖价',
 entry_quantity:'买入股数',dividend_income:'归属股息',exit_signal:'卖出信号日',delay_days:'延迟日',entry_cost_total:'入场成本',exit_proceeds_net:'卖出净款',
 month:'月份',unique_buys:'买入股数去重',turnover:'换手倍数',end_equity:'月末权益',record_date:'登记日',ex_date:'除权日',pay_date:'派息日',
 shares_entitled:'权益股数',cash_div_per_share:'每股股息',gross_cash_amount:'股息金额',bonus_shares:'送股数',settled_date:'到账日',bonus_ratio:'送转比',
 share_listing_date:'上市日',qualified:'符合形态',close_t:'当日收盘',c1:'昨收',c2:'前日收盘',signal_amount:'当日成交额',prev_amount:'昨日成交额',
 up5:'五日上涨天数',industry:'行业',update_date:'分类更新日',index_return:'指数涨跌',breadth:'上涨占比',limit_up:'涨停家数',limit_down:'跌停家数'};
const kinds={filled:'成交',rejected:'拒单',squeezed:'满仓挤出',end:'末日信号'};
const dict={exit_type:reason,side:{BUY:'买入',SELL:'卖出'},status:kinds,suspended:{True:'是',False:'否'},qualified:{'0':'否','1':'是'}};
const rates='drawdown strength net_return gross_rate cost_rate index_return breadth'.split(' ');
const amounts='equity cash market_value receivable paid entitled amount total_fee slippage commission transfer_fee stamp_tax cash_after net_pnl fees dividend_income entry_cost_total exit_proceeds_net turnover end_equity gross_cash_amount signal_amount prev_amount'.split(' ');
function format(k,v){
  if(v===undefined||v==='')return '—';
  if(dict[k])return dict[k][v]||v;
  if(rates.includes(k))return pct(v,k==='strength'?4:3);
  if(amounts.includes(k))return money(v);
  if(['c1','c2','close_t'].includes(k))return money(v,4);
  return v;
}
let tab='closed',cols=[],visible=[],page=0,rows=[],specific=null;
function render(){
  const body=$('rows');body.replaceChildren();
  visible.slice(page*15,page*15+15).forEach(r=>{
    const row=body.insertRow();
    cols.forEach(k=>{
      const td=row.insertCell();td.textContent=format(k,r[k]);
      if(k==='detail'||k==='industry')td.className='long';
      if(k==='net_pnl'||k==='net_return')td.className=+r[k]>0?'positive':+r[k]<0?'negative':'';
    });
  });
  if(!visible.length){const td=body.insertRow().insertCell();td.colSpan=cols.length;td.textContent='没有符合条件的记录'}
  $('count').textContent=year+' 年　·　共 '+money(visible.length,0)+' 条';
  const pages=Math.ceil(visible.length/15);
  $('page').textContent=(pages?page+1:0)+' / '+pages;
  $('next').disabled=page+1>=pages;$('prev').disabled=!page;
  body.closest('.scroll').scrollTop=0;
}
function filter(){
  page=0;
  const q=$('search').value.trim().toLowerCase(),kind=$('kind').value;
  $('filterNote').hidden=!specific;
  if(specific)$('filterNote').textContent=specific.value+' ×';
  visible=rows.filter(r=>{
    if(specific&&!r[specific.key].startsWith(specific.value))return false;
    if(kind&&kind!==r.side&&kind!==r.exit_type&&kind!==r.qualified)return false;
    return !q||cols.some(k=>String(dict[k]?format(k,r[k]):r[k]).toLowerCase().includes(q));
  });
  render();
}
function openTab(key){
  tab=key;specific=null;
  const status={trades:'filled',rejected:'rejected',squeezed:'squeezed',end:'end'}[key];
  const file=status?'orders':tab;
  if(file==='signal_context'){
    rows=group(file);cols=Object.keys(rows[0]).filter(k=>k!=='year');
  }else{
    rows=detail(file);cols=data.details[file][0];
    if(status)rows=rows.filter(r=>r.status===status);
  }
  $('active').textContent=tab==='leaders'?'全池前七名':tab==='signal_context'?'#31 原版':title(selected);
  $('hint').textContent=tab==='leaders'?'展示全池前七名，符合形态仅指急跌、放量和收复三项，不代表实际入队。':
    tab==='signal_context'?'仅原版账户，按买入信号日关联市场和行业。':'按所选账户展示。CSV 下载包含两个区间的全部参数和去四笔情景。';
  $('search').value='';
  const filters=file==='closed'?reason:file==='orders'?dict.side:file==='leaders'?{'1':'符合形态','0':'不符形态'}:{};
  $('kind').replaceChildren(new Option('全部类别',''),...Object.entries(filters).map(([k,v])=>new Option(v,k)));
  $('kind').hidden=!Object.keys(filters).length;
  $('columns').innerHTML='<tr>'+cols.map(k=>'<th>'+labels[k]+'</th>').join('')+'</tr>';
  $('rows').closest('.scroll').scrollLeft=0;
  const csv=(['trades','squeezed'].includes(tab)?tab:file)+'.csv';
  $('download').href=csv;$('download').textContent=csv;
  all('[data-table]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.table===tab));filter();
}
function jump(key,field,value,query=''){
  openTab(key);specific={key:field,value};$('search').value=query;filter();$('records').scrollIntoView();
}
function choose(key){
  selected=key;drawOverview();drawAccount();
  all('#grid button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.scenario===selected));
  openTab(['leaders','signal_context'].includes(tab)?'closed':tab);
}
function changeYear(y){
  year=y;day=summary(base).days-1;pinned=false;
  all('[data-year]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.year===year));
  drawOverview();drawAnalysis();drawGrid();drawAccount();openTab('closed');
}
for(const [k,v] of Object.entries(tabs)){
  const b=document.createElement('button');b.textContent=v;b.dataset.table=k;b.onclick=()=>openTab(k);$('tabs').append(b);
}
$('scenario').replaceChildren(new Option('#31 原版 · '+desc(cells[base]),base),new Option(title(drop),drop),
  ...data.grid.filter(c=>c.scenario!==base).map(c=>new Option(desc(c),c.scenario)));
$('scenario').onchange=e=>choose(e.target.value);$('metric').onchange=drawGrid;
$('backChart').onclick=()=>$('overview').scrollIntoView();
$('inspect').onclick=()=>jump('holdings','date',lines[0][day].date);
$('onDay').onclick=()=>jump('leaders','date',lines[0][day].date);
$('next').onclick=()=>{page++;render()};$('prev').onclick=()=>{page--;render()};
$('reset').onclick=()=>openTab(tab);$('filterNote').onclick=()=>{specific=null;filter()};
$('kind').onchange=$('search').oninput=filter;
all('[data-year]').forEach(b=>b.onclick=()=>changeYear(b.dataset.year));
changeYear('2025');
</script>
</body></html>
"""
