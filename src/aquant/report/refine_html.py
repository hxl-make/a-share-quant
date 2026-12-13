"""#37 反攻短退的三个独立试验。离线查看双对照、交易明细与风险。"""

import csv
import json
from decimal import Decimal
from pathlib import Path


NAMES = {
    "ma_anchor_break": "#21 前高突破",
    "pay_floor": "C 反攻短退",
    "c_add": "D 盈利加仓",
    "c_weight": "E 名次预算",
    "c_trail": "F 峰值保护",
}
REFERENCE = "ma_anchor_break"
ORIGINAL = "pay_floor"


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _check(year, summary):
    """只比较两期各自的期末权益，不用显示时舍入的百分数。"""
    if len(summary) != len(NAMES) or summary.keys() != NAMES.keys():
        raise ValueError(f"{year} 年未取得五个账户。")
    base = summary[REFERENCE]
    equity = Decimal(base["end_equity"])
    original = Decimal(summary[ORIGINAL]["end_equity"])
    limit = abs(Decimal(summary[ORIGINAL]["max_drawdown"])) * Decimal("1.5")
    for key, row in summary.items():
        if Decimal(row["initial_cash"]) != Decimal("1000000"):
            raise ValueError(f"{year} {key} 初始现金不符。")
        if key not in (ORIGINAL, REFERENCE):
            end = Decimal(row["end_equity"])
            alert = abs(Decimal(row["max_drawdown"])) > limit
            actual = tuple(int(row[k]) for k in ("beats_return", "beats_c", "dd_warning"))
            if actual != (end > equity, end > original, alert):
                raise ValueError(f"{year} {key} 收益裁决或回撤警告不符。")
        if Decimal(row["closed_pnl"]) + Decimal(row["open_pnl"]) != Decimal(row["net_pnl"]):
            raise ValueError(f"{year} {key} 组合损益未对平。")


def write_html(folder: Path):
    folder = Path(folder)
    data = {}
    controls = {
        REFERENCE: _read(folder / "inputs" / "portfolio21.csv"),
        ORIGINAL: _read(folder / "inputs" / "payoff35.csv"),
    }
    totals = _read(folder / "summary.csv")
    if len(totals) != len(NAMES) * 2:
        raise ValueError("应有两期各五个账户。")
    for yr in ("2025", "2026"):
        inputs = _read(folder / "inputs" / f"{yr}.csv")
        summary = {r["strategy"]: r for r in totals if r["year"] == yr}
        _check(yr, summary)
        for key, records in controls.items():
            old = next(r for r in records if r["year"] == yr and r["strategy"] == key)
            if any(Decimal(old[k]) != Decimal(summary[key][k])
                   for k in ("end_equity", "max_drawdown", "wins", "closed", "fees", "trades")):
                raise ValueError(f"{yr} 年 {key} 和登记对照不符。")
        data[yr] = dict(
            summary=summary,
            inputs=[{k: r[k] for k in ("code", "name", "status", "reason_detail")} for r in inputs],
        )
    # 成交、挤出、拒单和末日信号均从订单筛选。金额及完整因子保留在原始 CSV。
    for kind in ("daily", "holdings", "orders", "dividends", "closed", "monthly", "leaders", "open", "distribution"):
        with (folder / f"{kind}.csv").open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            fields = next(reader)
            if fields[:2] != ["year", "strategy"]:
                raise ValueError(f"{kind} 表头不符合预期。")
            selected = list(range(1, len(fields)))
            if kind == "orders":
                selected = [i for i in selected if i <= fields.index("slippage")
                            or fields[i] in ("strength", "pool_rank", "pool_size", "up5", "exit_type",
                                             "held_at_signal", "target_weight", "entry_aligned", "peak_close", "low5", "close_t")]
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
<title>反攻短退的三项改动，哪项能连续两期胜出？ · A 股短线轮动</title>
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
section:not(#records) tr>*:first-child{position:sticky;left:0;background:white;z-index:1}
section:not(#records) tr>th:first-child{background:var(--cloud)}
#flow button,#byExit button,#tails button,#bridge button,#payoff button{font-weight:600;padding:3px 8px;color:var(--aqua)}
#payoff td:nth-child(5),#bridge td:nth-child(6),#tails td:nth-child(3){font-weight:650}
#drawdownAlert{padding:9px 14px;border-left:3px solid var(--aqua);background:#e1f4f1;margin:14px 0}
#drawdownAlert.warn{background:#fff2de;border-color:#b35314;color:#843509;font-weight:650}
#distribution td{padding:3px 4px}
#distribution button{font-size:13px;display:block;min-width:96px;width:100%;padding:6px 4px;border-color:transparent}
#distribution button:hover{border-color:var(--aqua)}
#distribution button b,#distribution button small{display:block;color:inherit}
#distribution button b{font-size:16px}
#distribution button small{font-size:11px}
#byExit td{line-height:1.95}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(270px,100%),1fr));gap:10px;margin:10px 0}
.steps p{background:var(--cloud);padding:10px 14px;border-radius:7px}
.steps b{color:var(--aqua)}
#effects button{color:var(--aqua);padding:1px 6px;font-weight:600}
#effects button:hover{border-color:var(--aqua)}
#focus p{line-height:2.05}
#outcome td:last-child{font-weight:650}
#outcome .sub{display:block;font-size:12px;color:var(--dim)}
#outcome .sub.fail{color:#91390f}
#checks th,#checks td{white-space:nowrap}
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
 <div><div class="stamp">A 股策略研究　/　实验 37</div>
 <h1>反攻短退的三项改动，哪项能连续两期胜出？</h1>
 <p class="note">每组独立账户 100 万元　·　每次只改一项　·　同样本反复使用，存在过拟合风险</p></div>
 <div class="tabs"><button data-year="2025">2025 全年</button><button data-year="2026">2026 年 1–11 月</button></div>
</header>
<div class="banner flex spread"><div><strong id="verdict"></strong><p>每期净收益须同时严格超过 C 与 #21，右侧计数为通过的比较项。</p></div><div class="flex" id="totals"></div></div>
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
  <p class="note">✓ 表示本期同时超过两个对照。按期末权益比较到分，持平不通过。净收益计入期末持仓和应收股息。</p>
  <div id="single" class="note">C 与三组变体均持有至多 5 只。D 在浮盈时加仓，E 按名次分配预算，F 增加峰值保护。胜率只供观察。</div>
 </article>
</div>
<div id="drawdownAlert" role="status"></div>
</div>
<section id="decision">
 <div class="flex spread"><h2>四项收益比较与回撤警告</h2><a href="summary.csv" download>账户汇总 CSV</a></div>
 <div class="scroll"><table id="outcome"></table></div>
 <p class="note">相对 C 与 #21 的差额为同期期末权益之差（元）。两期四个差额均为正才通过收益检验。回撤按含本金的日终权益峰值计算，最大回撤绝对值严格超过同期 C 的 1.5 倍即标记。上方只警告候选，下表也标记对照。警告独立于收益判定。</p>
 <div class="steps">
  <p><b>D　盈利加仓</b><br>首次收盘比可比首仓价高出至少 5%，且可加仓时，再用信号日权益的 10% 买一次。首仓仍用 20%，不改变退出条件。</p>
  <p><b>E　名次预算</b><br>按信号日全池原始名次，从第一到第五名依次分配 24%、22%、20%、18%、16%。未用额度不重分。</p>
  <p><b>F　峰值保护</b><br>保留 C 的两条退出条件。若均未触发，再检查收盘是否从持仓期最高可比收盘回落至少 8%。</p>
 </div>
 <p class="note"><b>原版 C</b>　每只预算 20%。首仓成交当天起，收盘不高于可比首仓价，或严格低于此前五日最低可比收盘，即发出清仓单。次日开盘尝试执行。</p>
</section>
<section id="effects">
 <div class="flex spread"><h2>本期改动实际影响了哪些交易？</h2><small>点击下方笔数查原始记录</small></div>
 <div class="steps" id="focus"></div>
 <div class="scroll"><table id="weights"></table></div>
 <p class="note">逐名次比较 C 与 E。首仓成交额为全期累计，不含费用。盈利笔数、平仓笔数和净利只看已平仓。D 的追加交易按首仓到清空合并计算，不能把整笔盈利归功于追加。F 的峰值回撤按发单日计，实际成交可能更晚。</p>
</section>
<section id="account">
 <div class="flex spread"><h2>净利润中有多少还在持仓里？</h2><a href="open.csv" download>未平仓 CSV</a></div>
 <div class="scroll"><table id="bridge"></table></div>
 <p class="note">已平净利为已平仓盈利与亏损之和。未平净利按期末市值加归属股息减去含买费成本计算，尚未扣未来卖出成本。点击持仓数看各只股票的贡献。金额均为元。</p>
</section>
<section id="winners">
 <div class="flex spread"><h2>盈利仓赚多少，亏损仓亏多少？</h2><small>每笔平均金额为元　·　持有时间为交易日</small></div>
 <div class="scroll"><table id="payoff"></table></div>
 <p class="note">点击赢、亏笔数筛选平仓。盈亏比为平均盈利除以平均亏损的绝对值。持平计入胜率分母，不进入赢亏均值。单笔损益已计费用、滑点和归属股息。</p>
</section>
<section id="tail">
 <div class="flex spread"><h2>前五笔盈利贡献</h2><a href="closed.csv" download>平仓 CSV</a></div>
 <div class="scroll"><table id="tails"></table></div>
 <p class="note">点击前五盈利金额看原交易。扣前五后的金额仅在原账本相减，未重跑资金分配。同一股票可多次入列。正利润只加盈利笔，已平净利扣除已平亏损，组合净利还包括未平贡献。分母非正时显示横线。占净利比例可超过 100%。</p>
</section>
<section id="spread">
 <div class="flex spread"><h2>平仓净收益率分布</h2><a href="distribution.csv" download>分布 CSV</a></div>
 <div class="scroll"><table id="distribution"></table></div>
 <p class="note">上行为笔数，下行为这一档的净损益合计（元）。橙色表示亏损，青色表示盈利，颜色越深占该策略平仓笔数越多。点击任一格查明细。方括号含端点，圆括号不含端点。</p>
</section>
<section id="expect">
 <div class="flex spread"><h2>平均每笔赚了多少</h2><small>只计已平仓交易　·　按笔等权</small></div>
 <div class="scroll"><table id="expectation"></table></div>
 <p class="note">各笔毛收益率减去往返成本率得到净收益率，分母均为含买入费用的归属成本。往返成本包括买卖两侧的费用及实际滑点。每笔等权，不同仓位下平均净收益率与账户总收益可能异号。</p>
</section>
<section id="selection">
 <div class="flex spread"><h2>反攻组首仓怎样选股</h2><a href="ranks.csv" download>全池逐日排名 CSV</a></div>
 <p class="note">先排全池，再判断形态和持仓。D 追加不依赖上榜，在上方单独核对。已持有、条件不符、拒单或满仓都不递补第六名。点击表内数字查看明细。</p>
 <div class="scroll"><table id="flow"></table></div>
 <p class="note">形态通过数包含已持有的股票。通过数减去其中已持有数即为排队数，含末日新单。全池强度相同时先取当日成交额大的股票，再按代码升序排列。<a href="leaders.csv" download>前五判定 CSV</a></p>
</section>
<section id="metrics">
 <div class="flex spread"><h2>持仓节奏与交易结果</h2><a href="summary.csv" download>汇总 CSV</a></div>
 <div class="scroll"><table id="pace"></table></div>
 <div class="scroll"><table id="risk"></table></div>
 <div class="scroll"><table id="idle"></table></div>
 <p class="note">空仓按当日收盘无持股统计。全期口径包含预热，另列至少一只股票满足 21 日有效窗口的交易日。两个对照也按同一组日期计算有效日空仓率。</p>
 <p class="note">持有日数按实际卖出与买入之间经过的交易日计算，隔日卖出计 1 日。停牌、跌停或股份尚未解锁都可能延长持有。持有天数从首仓成交算起，加仓不重置。换手倍数按买卖成交总额的一半除以日均收盘权益，未年化。单笔极值按金额和收益率分别统计。</p>
</section>
<section id="costs">
 <div class="flex spread"><h2>组合毛收益与成本</h2><small>全期成交路径固定　·　单位为元</small></div>
 <div class="scroll"><table id="cost"></table></div>
 <div class="scroll"><table id="fee"></table></div>
 <p class="note">毛损益按实际净损益加回全部显性费用和成交滑点计算，包含未平仓买入已付成本。费用为佣金、过户费和印花税之和，总成本还含滑点。毛损益非正时占毛利的比例不适用，用横线表示。这里没有重跑免成本策略。</p>
</section>
<section id="exits">
 <div class="flex spread"><h2>发出卖单后，实际赚了多少</h2><a href="closed.csv" download>平仓 CSV</a></div>
 <p class="note">点击分类中的数字查看对应平仓。每格为盈利笔数 / 平仓笔数，下方是这类交易合计净损益（元）。退出类型只表示收盘时发单的原因，下一次开盘可能跳空，卖单也可能被拒。</p>
 <div class="scroll"><table id="byExit"></table></div>
 <p id="delays" class="note"></p>
</section>
<section id="months">
 <div class="flex spread"><h2>每月买入多少只不同股票</h2><a href="monthly.csv" download>月度 CSV</a></div>
 <div class="scroll"><table id="matrix"></table></div>
 <p class="note">颜色越深，月内实际买入的不同股票越多。点击数字查看当月买入成交。同股月内多次买入只计一只，买入包含 D 的追加成交。</p>
</section>
<section id="audit">
 <div class="flex spread"><h2>全池扫描与排队核对</h2><small id="samples"></small></div>
 <div class="scroll"><table id="auditTable"></table></div>
 <p class="note">买入统计包含 D 的每笔追加。扫描量按全池股票数乘交易日计，含预热及已持仓股票。买入差额等于全部买入信号减成交、满仓挤出、拒单和末日新单。首仓差额为首仓成交减平仓笔数与期末持仓数，两项均应为零。卖出拒单按尝试次数统计，待卖占用名额直到归零。已核对 <a href="inputs/portfolio21.csv">#21</a> 和 <a href="inputs/payoff35.csv">C</a> 对照的期末权益、最大回撤、笔数、胜笔和显性费用。</p>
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
 <b>过拟合风险</b>　设计变体前已经看过两期结果。即使四项比较全通过，也须在未参与设计的全新样本中验证。2025 年有事后选股偏差。2026 年沪深 300 样本仅纳入 242 只，覆盖到 11 月末。股票池和年份同步变化，两期均被反复研究。赢家是否出现、能否继续上涨都只在事后可知。日线不能还原开盘排队、盘口深度和真实冲击成本。结果只适用于本次历史检验。
 <details><summary>买入、退出及执行细节</summary>
 <p>前高组在五日均线上穿二十日均线时买入，也允许收盘突破此前 20 日最高收盘且成交额高于此前 20 日均额时买入，按成交额降序排队。反攻组先按全池当日涨幅取前五，再要求昨日跌至少 3%、今日收盘严格高过前天且成交额比昨天大。涨幅相同先取成交额大者，再按代码升序。</p>
 <p>前高补充买点及反攻组需要连续 21 个交易日有效窗口，含今日。C、D、E、F 依次检查收盘不高于可比首仓价、严格低于此前五日最低可比收盘，后者允许用到买入前的价格。F 再检查从首仓成交日起的最高可比收盘回撤。可比买价按已知因子对齐，含滑点，不含费用。#21 原版持仓上限 10 只，每只预算 10%，按 8% 止损或死叉卖出。</p>
 <p>各策略每期初空仓。收盘发单，次日开盘先卖再买，买入按 100 股整手，T+1 可卖。双边各 1 tick 不利滑点并受价格边界约束。买单只尝试一次，卖出受阻沿用原信号重试。期末不强平。收盘触发退出不保证下一次开盘的成交价格。</p>
 <p>D 在首仓成交日即可发追加信号，须无退出信号、无待卖、无停牌或 ST。次日先卖，再按名次开首仓，最后按代码顺序追加。追加不占新名额，次日行情回落仍执行，若被拒则清仓前不再尝试。追加股次日起可卖，持有日、首仓价与峰值均不重置。预算约束成交本金，总支出不得超过现金。</p>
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
const ranked=keys.slice(1);
const points=k=>Object.values(data).reduce((n,g)=>n+Number(g.summary[k].beats_return)+Number(g.summary[k].beats_c),0);
const passed=candidates.filter(k=>points(k)===4);
const bands={lt_m10:'低于 −10%',m10_m5:'[−10%, −5%)',m5_m3:'[−5%, −3%)',m3_zero:'[−3%, 0)',flat:'持平',
  zero_3:'(0, 3%)',p3_5:'[3%, 5%)',p5_10:'[5%, 10%)',ge10:'不低于 10%'};
const reasons={trail:'峰值回撤',scratch:'未高于首仓价',floor:'跌破五日低点'};
$('verdict').textContent=passed.length?passed.map(k=>names[k]).join('、')+' 通过两期收益检验':'三个候选均未通过两期收益检验';
$('totals').innerHTML=candidates.map(k=>'<b>'+names[k]+'　'+points(k)+'/4</b>').join('');
function result(r){
  const v=pct(r.net_return);
  if(!candidates.includes(r.strategy))return v;
  const ok=+r.beats_return && +r.beats_c;
  return '<span class="'+(ok?'ok':'fail')+'">'+(ok?'✓ ':'× ')+v+'</span>';
}
const cents=value=>Math.round(Number(value)*100);
const delta=(a,b)=>signed((cents(a)-cents(b))/100);
function drawOutcome(){
  const warnings=[];
  const head=Object.keys(data).map(y=>'<th>'+y+' 净收益</th><th>较 C（元）</th><th>较 #21（元）</th><th>最大回撤 / C 倍数</th>').join('');
  const rows=keys.map(k=>{
    const cells=Object.entries(data).map(([y,d])=>{
      const r=d.summary[k],trial=candidates.includes(k),alert=+r.dd_warning;
      const ratio=Math.abs(+r.max_drawdown/+d.summary.pay_floor.max_drawdown);
      if(alert&&trial)warnings.push(y+' 年 '+names[k]+' 回撤 '+pct(r.max_drawdown)+'，为同期 C 的 '+num(ratio,3)+' 倍');
      const gaps=['pay_floor','ma_anchor_break'].map(base=>'<td>'+(trial?delta(r.end_equity,d.summary[base].end_equity):'—')+'</td>');
      return '<td>'+result(r)+'</td>'+gaps.join('')+'<td>'+pct(r.max_drawdown)+
        '<span class="sub'+(alert?' fail':'')+'">'+(alert?(trial?'警告　':'对照超线　'):'')+num(ratio,3)+' 倍</span></td>';
    });
    const desc=candidates.includes(k)?(points(k)===4?'通过':'未通过'):k===keys[0]?'对照':'原版';
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'<td>'+desc+'</td></tr>';
  });
  $('outcome').innerHTML='<thead><tr><th>策略</th>'+head+'<th>裁决</th></tr></thead><tbody>'+rows.join('')+'</tbody>';
  const limits=Object.entries(data).map(([yr,g])=>yr+' 年 '+pct(1.5*Math.abs(+g.summary.pay_floor.max_drawdown)));
  $('drawdownAlert').textContent=(warnings.length?'回撤警告　'+warnings.join('。')+'。':'三个候选两期均未触发回撤警告。')+
    ' 警戒线为原版 C 最大回撤绝对值的 1.5 倍（'+limits.join('，')+'）。';
  $('drawdownAlert').classList.toggle('warn',warnings.length>0);
}
drawOutcome();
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
function lookup(k,key,kind=''){
  $('strategy').value=k;$('search').value='';openTab(key);
  $('kind').value=kind;filter();$('records').scrollIntoView();
}
function drawExits(){
  const head='<thead><tr><th>策略</th>'+Object.values(reasons).map(r=>'<th>'+r+'</th>').join('')+
    '<th>卖出延迟</th></tr></thead>';
  const rows=keys.slice(1).map(k=>{
    const closed=group.closed.filter(r=>r.strategy===k);
    const cells=Object.keys(reasons).map(key=>{
      const matches=closed.filter(r=>r.exit_type===key);
      if(!matches.length)return '<td>—</td>';
      const wins=matches.filter(r=>+r.net_pnl>0).length;
      const cents=matches.reduce((s,r)=>s+Math.round(+r.net_pnl*100),0);
      return '<td><button data-key="'+k+'" data-reason="'+key+'">'+wins+' / '+matches.length+
         '</button><br>'+signed(cents/100)+'</td>';
    });
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'<td>'+closed.filter(r=>+r.delay_days>0).length+'</td></tr>';
  });
  $('byExit').innerHTML=head+'<tbody>'+rows.join('')+'</tbody>';
  $('delays').textContent='卖出延迟为首次信号发出后的下一个交易日未能完成的平仓笔数。#21 原账本未编码退出类型，其止损、死叉请查看平仓明细中的卖出理由。';
  $('byExit').querySelectorAll('button').forEach(b=>b.onclick=()=>lookup(b.dataset.key,'closed',b.dataset.reason));
}
function drawSelection(){
  const filters={all:'前五记录',qualified:'形态通过',held:'通过且已持有',queued:'首仓排队',filled:'首仓买成',
    squeezed:'挤出',rejected:'拒单',end:'末日新单'};
  const header=Object.values(filters).map(t=>'<th>'+t+'</th>').join('');
  const rows=ranked.map(k=>{
    const leaders=group.leaders.filter(r=>r.strategy===k);
    const passed=leaders.filter(r=>r.qualified==='1');
    const summary=group.summary[k];
    const counts=[leaders.length,passed.length,passed.filter(r=>r.held==='1').length,
      leaders.filter(r=>r.queued==='1').length,summary.initial_buys,summary.squeezed,
      summary.rejected_buys-summary.add_rejected,summary.end_buys-summary.add_end];
    const cells=Object.keys(filters).map((f,i)=>'<td><button data-select="'+f+'" data-key="'+k+
      '" aria-label="'+names[k]+' '+filters[f]+' '+counts[i]+'">'+count(counts[i])+'</button></td>');
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'</tr>';
  });
  $('flow').innerHTML='<thead><tr><th>反攻组</th>'+header+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
  $('flow').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    const choice=b.dataset.select;
    $('strategy').value=b.dataset.key;$('search').value='';
    const table=({filled:'trades',squeezed:'squeezed',rejected:'rejected',end:'end'})[choice];
    openTab(table||'leaders');
    $('kind').value=table?(table==='squeezed'?'':'initial'):(choice==='all'?'':choice);
    filter();$('records').scrollIntoView();
  });
}
function drawChanges(){
  const jump=(k,tab,kind,text)=>'<button data-key="'+k+'" data-view="'+tab+'" data-filter="'+kind+'">'+text+'</button>';
  const subtotal=(rows,f)=>rows.reduce((n,r)=>n+cents(r[f]),0)/100;
  const wins=rows=>rows.filter(r=>+r.net_pnl>0).length;
  const d=group.summary.c_add,base=group.summary.pay_floor;
  const added=group.closed.filter(r=>r.strategy==='c_add'&&r.add_date);
  const trailed=group.closed.filter(r=>r.strategy==='c_trail'&&r.exit_type==='trail');
  const filled=k=>group.orders.filter(r=>r.strategy===k&&r.status==='filled'&&r.side==='BUY');
  const add=filled('c_add').filter(r=>r.trigger==='add');
  const weight=filled('c_weight');
  const entries=filled('pay_floor');
  const revised=weight.filter(r=>+r.pool_rank!==3);
  $('focus').innerHTML=[
    '<b>D　追加 '+d.add_signals+' 次</b><br>成交 '+jump('c_add','trades','add',d.add_fills)+
      '，拒单 '+jump('c_add','rejected','add',d.add_rejected)+'，末日信号 '+jump('c_add','end','add',d.add_end)+
      '。<br>追加本金合计 '+num(subtotal(add,'amount'))+' 元。<br>已平的追加仓位 '+jump('c_add','closed','added',added.length)+
      ' 笔，其中盈利 '+wins(added)+' 笔。',
    '<b>E　调整首仓预算</b><br>首仓成交 '+jump('c_weight','trades','initial',weight.length)+
      ' 笔，其中 '+revised.length+' 笔预算偏离 20%。<br>累计首仓成交额较 C 变化 '+
      delta(group.summary.c_weight.buy_amount,base.buy_amount)+' 元。',
    '<b>F　新增退出条件</b><br>峰值保护触发并已平仓 '+jump('c_trail','closed','trail',trailed.length)+
      ' 笔，盈利 '+wins(trailed)+' 笔。<br>这组交易合计净损益 '+signed(subtotal(trailed,'net_pnl'))+' 元。'
  ].map(s=>'<p>'+s+'</p>').join('');
  const pair=['pay_floor','c_weight'];
  const head=['C','E'].map(s=>'<th>'+s+' 预算</th><th>首仓成交额</th><th>盈利 / 平仓</th><th>已平净利</th>');
  const rows=[1,2,3,4,5].map(rank=>{
    const cells=pair.map((k,j)=>{
      const trades=(j?weight:entries).filter(r=>+r.pool_rank===rank);
      const closed=group.closed.filter(r=>r.strategy===k&&+r.pool_rank===rank);
      const weightLabel=trades.length?pct(trades[0].target_weight):'—';
      return '<td>'+weightLabel+'</td><td>'+num(subtotal(trades,'amount'))+'</td><td>'+
        jump(k,'closed','rank'+rank,wins(closed)+' / '+closed.length)+'</td><td>'+signed(subtotal(closed,'net_pnl'))+'</td>';
    });
    return '<tr><td>第 '+rank+' 名</td>'+cells.join('')+'</tr>';
  });
  $('weights').innerHTML='<thead><tr><th>原始名次</th>'+head.join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
  $('effects').querySelectorAll('button').forEach(b=>b.onclick=()=>lookup(b.dataset.key,b.dataset.view,b.dataset.filter));
}
function drill(r,kind,value){
  return '<button data-key="'+r.strategy+'" data-kind="'+kind+'">'+value+'</button>';
}
function drawPayoff(){
  drawTable('bridge',[['盈利合计','positive_pnl',signed],['亏损合计','negative_pnl',signed],['已平净利','closed_pnl',signed],
    ['未平净利','open_pnl',signed],['组合净利','net_pnl',signed],['期末权益','end_equity'],
    ['期末持仓数',r=>drill(r,'open',r.end_positions)]]);
  drawTable('payoff',[['赢 / 亏 / 平',r=>drill(r,'win',r.wins)+' / '+drill(r,'loss',r.losses)+' / '+r.flat],
    ['平均赢','avg_win',signed],['平均亏','avg_loss',signed],['盈亏比','payoff'],['每笔期望','expect_pnl',signed],
    ['赢家持有日','avg_win_days'],['输家持有日','avg_loss_days'],['最大单笔盈利','best_pnl',signed],['最大单笔亏损','worst_pnl',signed]]);
  drawTable('tails',[['前五盈利（元）',r=>drill(r,'top5',num(r.top5_pnl))],
    ['占全部正利润','top5_positive_share',pct],['占已平净利','top5_closed_share',pct],
    ['占组合净利','top5_net_share',pct],['扣前五后原账净利（元）',r=>signed(r.net_pnl-r.top5_pnl)]]);
  document.querySelectorAll('[data-kind]').forEach(b=>b.onclick=()=>{
    const kind=b.dataset.kind;
    if(kind==='open')lookup(b.dataset.key,'open');
    else lookup(b.dataset.key,'closed',kind);
  });
  const header=Object.values(bands).map(v=>'<th>'+v+'</th>').join('');
  const rows=keys.map(k=>{
    const cells=Object.keys(bands).map((id,i)=>{
      const r=group.distribution.find(row=>row.strategy===k&&row.band===id);
      const color=i<4?'189,75,21':i>4?'0,143,117':'97,126,144';
      const bg=+r.count ? .05+.42*Math.sqrt(+r.share) : 0;
      return '<td><button data-key="'+k+'" data-band="'+id+'" title="'+names[k]+' '+bands[id]+' · '+pct(r.share)+
        ' · 平均持有 '+fmt(num,r.avg_days)+' 日" style="background:rgba('+color+','+bg+')">'+
        '<b>'+count(r.count)+'</b><small>'+signed(r.net_pnl)+'</small></button></td>';
    });
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'</tr>';
  });
  $('distribution').innerHTML='<thead><tr><th>策略</th>'+header+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
  $('distribution').querySelectorAll('button').forEach(b=>b.onclick=()=>lookup(b.dataset.key,'closed',b.dataset.band));
}
function changeYear(yr){
  year=yr;group=data[yr];
  universe=new Map(group.inputs.map(r=>[r.code,r.name]));
  if(!group.ready){
    for(const k of ['daily','orders','holdings','dividends','closed','monthly','leaders','open','distribution']){
      const [fields,...rows]=group[k];
      group[k]=rows.map(r=>Object.fromEntries(fields.map((s,i)=>[s,r[i]])));
    }
    group.ready=true;
  }
  document.querySelectorAll('[data-year]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.year===yr));
  series=keys.map(k=>group.daily.filter(r=>r.strategy===k));
  drawExits();
  drawSelection();drawPayoff();drawChanges();
  const days=series[0];
  $('period').textContent=days[0].date+' — '+days.at(-1).date+'　·　'+days.length+' 个交易日';
  $('pool').textContent=(yr==='2026'?'沪深 300 可比股':'冻结股票池')+'　'+group.summary.ma_anchor_break.symbols+' 只';
  $('asof').replaceChildren(...days.map(d=>new Option(d.date,d.date)));
  drawTable('checks',[['净收益',result],['最大回撤','max_drawdown',pct],['胜率','win_rate',pct],['盈亏比','payoff']]);
  const preciseRate=v=>num(v*100,3)+'%';
  drawTable('expectation',[['平均毛收益率','mean_gross_rate',preciseRate],['平均往返成本率','mean_cost_rate',preciseRate],
    ['平均净收益率','expect_return',preciseRate],['平均净利（元）','expect_pnl',signed],
    ['盈利 / 平仓',r=>count(r.wins)+' / '+count(r.closed)],['胜率','win_rate',pct]]);
  drawTable('idle',[['持仓上限','slots',count],['首仓预算',r=>r.strategy==='c_weight'?'16% – 24%':pct(r.weight)],['空仓 / 全期',r=>r.empty_days+' / '+r.days],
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
    ['买成','buys',count],['其中首仓','initial_buys',count],['其中追加','add_fills',count],
    ['挤出','squeezed',count],['买拒单','rejected_buys',count],['末日买','end_buys',count],
    ['买入差额',r=>count(r.buy_signals-r.buys-r.squeezed-r.rejected_buys-r.end_buys)],['卖成','sells',count],
    ['卖拒单','rejected_sells',count],['末日卖','end_sells',count],['首仓差额',r=>count(r.initial_buys-r.closed-r.end_positions)]]);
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
  target_weight:'本金预算',add_date:'追加日',add_price:'追加价',add_quantity:'追加股数',
  entry_aligned:'可比首仓价',low5:'此前五日低点',peak_close:'持仓最高收盘',exit_close:'退出信号收盘',
  prior1:'前一日收盘',prior2:'前两日收盘',prior3:'前三日收盘',prior4:'前四日收盘',prior5:'前五日收盘',
  held_at_signal:'信号时持有日',band:'收益档位',top5_rank:'盈利前五名次',strength:'入场信号涨幅',pool_size:'有效池股数',pool_rank:'全池排名',up5:'五日上涨天数',cost_rate:'往返成本率',
  gross_rate:'毛收益率',qualified:'形态通过',held:'已持有',queued:'排队',close_t:'当日收盘',c1:'昨收',
  c2:'前日收盘',c5:'五日前收盘',high20:'此前 20 日前高',avg_amount:'此前 20 日均额',prev_amount:'昨日成交额',
  hold_days:'持有日数',entry_date:'买入日',exit_date:'卖出日',entry_price:'首仓价',exit_price:'卖出价',
  entry_signal:'买入信号日',exit_signal:'卖出信号日',entry_rank:'排队顺序',entry_quantity:'首仓股数',
  entry_reason:'入场理由',exit_type:'退出类型',exit_reason:'卖出理由',entry_cost_total:'归属成本',
  exit_proceeds_net:'卖出净款',dividend_income:'归属股息',delay_days:'延迟日数',raw_open:'开盘价',slippage:'滑点金额',
  month:'月份',unique_buys:'买入股票数',fees:'费用',turnover:'换手倍数',end_equity:'月末权益',
  strategy:'策略',date:'交易日',signal_date:'信号日',trade_date:'执行日',symbol:'股票',side:'方向',rank:'排队顺序',
  signal_amount:'信号日成交额（元）',trigger:'条件',reason:'信号原因',detail:'处理说明',quantity:'股数',
  fill_price:'成交价',amount:'成交额',total_fee:'费用',cash_after:'成交后现金',position_after:'成交后股数',
  net_pnl:'平仓净利',net_return:'净收益率',shares:'总股数',sellable:'可卖',close:'估值价',
  market_value:'市值',suspended:'停牌',is_st:'ST',cash:'现金',receivable:'应收',equity:'总权益',nav:'净值',
  drawdown:'回撤',positions:'持仓数',usage:'使用率',paid:'到账',entitled:'新增应收',buys:'买成',sells:'卖成',
  squeezed:'挤出',record_date:'登记日',ex_date:'除权日',pay_date:'派息日',settled_date:'到账日',
  shares_entitled:'登记股数',cash_div_per_share:'每股派息',gross_cash_amount:'现金分红',bonus_shares:'送转股',
  code:'代码',name:'名称',status:'样本状态',reason_detail:'原因',commission:'佣金',transfer_fee:'过户费',
  stamp_tax:'印花税',bonus_ratio:'送转比例',share_listing_date:'新增股份上市日'
};
const cols='strategy signal_date trade_date symbol side rank trigger target_weight strength pool_rank pool_size up5';
const tabs={
  open:['期末未平','strategy symbol entry_date hold_days shares entry_cost_total dividend_income market_value net_pnl'],
  closed:['平仓配对','strategy symbol entry_date exit_date hold_days net_pnl net_return top5_rank band exit_type add_date add_price add_quantity entry_aligned exit_close peak_close low5 strength pool_rank pool_size up5 gross_rate cost_rate fees slippage exit_reason entry_reason entry_price exit_price quantity entry_signal entry_rank exit_signal delay_days entry_quantity entry_cost_total exit_proceeds_net dividend_income'],
  leaders:['全池前五','date strategy symbol pool_rank pool_size strength qualified held queued up5 close_t c1 c2 c5 high20 signal_amount avg_amount prev_amount'],
  monthly:['月度轮动','strategy month unique_buys buys sells turnover fees slippage net_pnl net_return end_equity'],
  trades:['逐笔成交',cols+' quantity raw_open fill_price slippage total_fee net_pnl net_return exit_type entry_aligned close_t peak_close low5 held_at_signal reason amount cash_after position_after signal_amount commission transfer_fee stamp_tax','filled'],
  squeezed:['满仓挤出',cols+' signal_amount reason detail','squeezed'],
  rejected:['执行拒单',cols+' detail reason signal_amount close_t entry_aligned peak_close low5 held_at_signal','rejected'],
  end:['末日新信号','strategy signal_date symbol side rank trigger target_weight strength pool_rank pool_size up5 reason signal_amount close_t entry_aligned peak_close low5 held_at_signal','end'],
  holdings:['每日持仓','date strategy symbol entry_date hold_days shares sellable close market_value entry_aligned peak_close low5 prior1 prior2 prior3 prior4 prior5 suspended is_st'],
  daily:['每日账户','date strategy nav equity cash market_value receivable drawdown positions pool_size usage buys sells squeezed entitled paid'],
  dividends:['股息送转','strategy symbol record_date ex_date pay_date settled_date shares_entitled cash_div_per_share gross_cash_amount bonus_shares bonus_ratio share_listing_date'],
  inputs:['样本清单','code name status reason_detail']
};
const moneyFields='avg_amount prev_amount add_price entry_price exit_price entry_cost_total exit_proceeds_net dividend_income raw_open slippage fees turnover end_equity signal_amount fill_price amount total_fee cash_after net_pnl market_value cash receivable equity paid entitled gross_cash_amount commission transfer_fee stamp_tax'.split(' ');
const rates=['target_weight','net_return','drawdown','usage','gross_rate','cost_rate','strength'];
const flag={True:'是',False:'否',1:'是',0:'否'};
const dict={strategy:names,band:bands,exit_type:reasons,side:{BUY:'买',SELL:'卖'},trigger:{...names,add:'追加',break:'放量突破',dip:'缩量回踩',reclaim:'放量收复',golden:'金叉',extra:'突破',both:'重合',exit:'退出'},
 status:{success:'纳入',skipped:'跳过',failed:'失败'},suspended:flag,is_st:flag,qualified:flag,held:flag,queued:flag};
function cell(k,v){
  if(v===''||v===undefined) return '—';
  if(k==='symbol') return v+' '+(universe.get(v)||'');
  if(dict[k]) return dict[k][v]??v;
  if(k==='strength') return num(v*100,4)+'%';
  if(['peak_close','low5','entry_aligned','exit_close','close_t','c1','c2','c5','high20'].includes(k)) return num(v,4);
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
  $('columns').innerHTML='<tr>'+columns.map(k=>'<th>'+(k==='net_pnl'&&tab==='open'?'未平净利':k==='net_pnl'&&tab==='monthly'?'月度净损益':labels[k])+'</th>').join('')+'</tr>';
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
    if(kind==='initial'&&(r.side!=='BUY'||r.trigger==='add'))return false;
    if(kind==='add'&&r.trigger!=='add')return false;
    if(kind==='added'&&!r.add_date)return false;
    if(kind.startsWith('rank')&&r.pool_rank!==kind.slice(4))return false;
    if(kind==='win'&&+r.net_pnl<=0)return false;
    if(kind==='loss'&&+r.net_pnl>=0)return false;
    if(kind==='top5'&&!+r.top5_rank)return false;
    if(kind in reasons&&kind!==r.exit_type)return false;
    if(kind in bands&&kind!==r.band)return false;
    if(r.strategy&&key!=='all'&&key!==r.strategy) return false;
    return !query||columns.some(k=>String(dict[k]?cell(k,r[k]):k==='symbol'?cell(k,r[k]):r[k]??'').toLowerCase().includes(query));
  });
  if($('kind').value==='top5') visible.sort((a,b)=>+a.top5_rank- +b.top5_rank);
  page=0;
  render();
}
function openTab(key){
  tab=key;specific=null;
  for(const option of $('strategy').options){
    option.disabled=tab==='leaders'&&option.value!=='all'&&!ranked.includes(option.value);
    if(option.disabled&&option.selected)$('strategy').value='all';
  }
  const kinds=tab==='closed'?{win:'盈利',loss:'亏损',top5:'前五盈利',overnight:'隔日卖出',overdue:'超过 3 日',
     added:'曾追加',rank1:'全池第 1 名',rank2:'全池第 2 名',rank3:'全池第 3 名',rank4:'全池第 4 名',rank5:'全池第 5 名',...reasons,...bands}
    :tab==='leaders'?{qualified:'形态通过',unqualified:'形态不符',held:'通过且已持有',queued:'已排队'}
    :['trades','rejected','end'].includes(tab)?{BUY:'全部买入',SELL:'卖出',initial:'首仓买入',add:'追加买入'}:{};
  $('hint').textContent=tab==='leaders'
    ?'仅列 C、D、E、F 的首仓筛选。先看有效池排名，再判断形态和持仓。'
    :tab==='closed'?'盈利排名按净利润金额排序。D 从首仓到清空合为一笔。退出信号的价格均对齐至发出卖单时的可比尺度。原账本未记录的项目留空。'
    :tab==='open'?'未平净利为期末市值加归属股息减含买费入场成本，未计未来卖出成本。'
    :'入场涨幅和全池名次只用于反攻组首仓。D 的追加预算为增量，占信号日权益 10%。峰值从首仓日算起，五日低点不含当日。';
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
