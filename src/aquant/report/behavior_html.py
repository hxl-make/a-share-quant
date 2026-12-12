"""前高突破、上方成交调仓和恐慌收复的两期验证。曲线、差值和可检索明细全部内嵌。"""

from decimal import Decimal

from jinja2 import Environment

from aquant.report.behavior_charts import render_charts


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


def _concentration(periods, names, passed):
    """以同一股票的期末权益差对比，分母是含变差户的净增额。"""
    for p in periods:
        ok = [row for row in p.accounts if row["status"] == "success" and row.get("final_equity") is not None]
        base = {r["code"]: Decimal(r["final_equity"]) for r in ok if r["strategy"] == "ma_cross"}
        for key, label in names.items():
            if label not in passed:
                continue
            diffs = sorted(((r["code"], Decimal(r["final_equity"]) - base[r["code"]])
                            for r in ok if r["strategy"] == key and r["code"] in base),
                           key=lambda x: (-x[1], x[0]))
            total = sum(diff for _, diff in diffs)
            if len(diffs) < 2 or total <= 0:
                continue
            lead = diffs[0][1] + diffs[1][1]
            yield dict(year=p.year, label=label, total=total, first=diffs[:2], lead=lead,
                       rest=total-lead, share=lead/total)


def render_study(periods, names, passed) -> str:
    env = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "separators": (",", ":")}
    env.filters["pct"] = _pct
    env.filters["points"] = _points
    tables = {
        "accounts": _records(periods, "accounts",
            "year strategy code name status net_return max_drawdown win_rate trade_count total_fees "
            "final_equity buy_signals first_signal first_reason reason_detail occupied_count first_occupied "
            "golden_only extra_only both_count fallback_count mean_exposure"),
        "signals": _records(periods, "signals",
            "year strategy code name status signal_date side trade_date attempt quantity raw_open price fee "
            "reason reject_code reject_detail trigger weight valid_window close_t high20 amount avg_amount "
            "prev_amount c4 c3 c2 c1 overhead"),
        "closed": _records(periods, "closed",
            "year strategy code name entry_date exit_date quantity entry_cost_total exit_proceeds_net "
            "dividend_income net_pnl net_return"),
    }
    return env.from_string(_PAGE).render(
        periods=periods, names=names, passed=passed, tables=tables,
        concentration=list(_concentration(periods, names, passed)),
        comparisons=list(_comparisons(periods)), triggers={"golden": "仅金叉", "extra": "仅补充", "both": "两者同日"},
        charts=[render_charts(p.nav, p.distribution) for p in periods],
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>个股行为与均线信号 · 两期回测</title>
<style>
:root{--ink:#122f47;--sub:#50677b;--rule:#d6e3ea;--green:#006d5a;--rust:#a23d1b}
*{box-sizing:border-box}
body{margin:0;background:#f2f6f8;color:var(--ink);font:14px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1520px;margin:auto;padding:24px clamp(12px,3vw,48px)}
header,section{margin:0 0 20px;border:1px solid var(--rule);border-radius:14px;padding:clamp(15px,2vw,28px);background:#fff}
header{background:#112f49;color:white;border:0}
header p{max-width:110ch;color:#dae9f2;font-size:15px}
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
#detail:focus{outline:0}.filters select{min-height:34px}
#lookup #back{font-size:13px;color:#1b5576;margin-left:auto}
#rules li{margin:5px 0}#rules h3{margin-top:16px}
.lookup-link,.controls .lookup-link{cursor:pointer;background:none;border:none;color:#145777;padding:0;
  font:inherit;text-decoration:underline;text-underline-offset:3px}
#rows .lookup-link{display:block}
#rows td{vertical-align:top}
#rows .readout{white-space:normal;text-align:left;min-width:250px;max-width:310px;font-size:12px;line-height:1.7}
#rows .readout details summary{font-size:12px}
#rows .readout .readout-grid {display:grid;grid-template-columns:1fr auto;gap:2px 12px;font-variant-numeric:tabular-nums}
.readout-grid b{text-align:right}
#rows td.wrap{min-width:300px}
@media(max-width:700px){ #rows td:first-child,#rows th:first-child{position:static}
  #rows td.wrap{min-width:230px}}
.trigger-trades{margin-top:14px}
.trigger-trades p{margin-top:10px}
.trigger-trades .scroll{max-height:470px}
.trigger-trades th{position:sticky;top:0;z-index:1}
.trigger-trades th:first-child{z-index:2}
.trigger-trades tr.trigger-start td{border-top:2px solid #c5d5de}

#rules td:nth-child(2),#rules th:nth-child(2){text-align:left;white-space:normal;min-width:210px}
#rules ol{padding-left:1.5em}
#rules p{max-width:100ch}
.pc-hint{margin-top:9px}
#rows{max-height:75vh}#rows th{position:sticky;top:0;z-index:1}#rows th:first-child{z-index:2}
.pager{display:flex;flex-wrap:wrap;gap:10px;align-items:center}output{margin-right:auto}
[hidden]{display:none!important}
@media(max-width:600px){main{padding:8px}header,section{padding:12px}.filters{gap:7px}.kpi{gap:7px}.kpi b{font-size:18px}}
@media print{body{background:white}main,header,section{padding:0}header{background:white}header *,header .kpi *{color:#132f47}
nav,.controls{display:none}.scroll{overflow:visible}table{font-size:10px}td,th{padding:4px}tr{break-inside:avoid}@page{size:A3 landscape}}
</style></head>
<body><main>
<header>
 <small>本地回测　 /　 ISSUE 19　 /　 事前登记 v1</small>
 <h1>看个股成交和前高，能否改善均线策略？</h1>
 {% if passed %}
 <p><strong>通过两期全部门槛的候选为 {{ passed|join("、") }}。</strong>各项独立比较。通过仅代表超过本轮相对门槛，默认策略保持不变。</p>
 {% for r in periods[1].summary if names[r.strategy] in passed and r.mean_net_return <= 0 %}
 <p>{{ names[r.strategy] }}在 {{ periods[1].year }} 年的平均净收益仍为 {{ r.mean_net_return|pct(true) }}。优于基线不等于未来能盈利。</p>
 {% endfor %}
 {% else %}
 <p><strong>三种候选均未通过两期验证，保留均线基线。</strong>各组只增加一种买点或调整首次买入预算。卖出规则、初始本金和费率保持一致。</p>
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
 <p>用单只股票的历史成交和收盘价，检验追涨、回本卖压和恐慌后的承接。每期四组使用相同的股票与交易日。</p>
 <nav><a href="#decision">两期裁决</a><a href="#y2025">2025 年成功子池</a><a href="#y2026">2026 年沪深 300</a><a href="#detail">逐股与触发检索</a><a href="#rules">行为假设与规则</a><a href="summary.csv">下载汇总 CSV</a></nav>
</header>
<section id="decision">
 <h2>两期裁决 · 相对均线基线的变化</h2>
 <p>下表前三项差值均为候选减基线，单位为<strong>百分点</strong>。每期三项都须严格大于零，两期共六项。按未舍入值判定，持平或没有平仓均不通过。</p>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>候选</th><th>年份</th><th>盈利账户比例差</th><th>平仓胜率差</th><th>平均净收益差</th><th>当期达标</th><th>逐股改善 / 变差 / 不变</th><th>仅补充买点</th><th>持仓占用</th></tr></thead>
 <tbody>{% for c in comparisons %}
 <tr><td>{{ names[c.row.strategy] }}</td><td>{{ c.year }}</td>
 {% for d in c.differences %}
 <td class="{{ 'good' if d is not none and d > 0 else 'bad' }}">{{ d|points }}</td>
 {% endfor %}
 <td class="{{ 'good' if c.wins == 3 else 'bad' }}"><b>{{ c.wins }} / 3</b></td>
 <td title="逐股收益差的均值为 {{ c.row.delta_mean|points }} 个百分点">{{ c.row.improved }} / {{ c.row.worsened }} / {{ c.row.unchanged }}</td><td>{{ c.row.extra_only }}</td><td>{{ c.row.occupied_count }}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">逐股按同一年、同一代码的净收益配对。改善、变差、不变之和等于可比账户数。改善可以是亏损缩小。“仅补充”是在没有金叉时触发的额外买单。“持仓占用”是基线发出买单时，候选因已有持仓无法再买。两者可发生在不同日期，同一只股票也可出现多次。</p>
 {% if concentration %}
 <h3>改善是否集中在少数账户？</h3>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>达标策略</th><th>年份</th><th>全组净增额</th><th>增额第一户</th><th>增额第二户</th><th>前两户合计</th><th>占净增额</th><th>其余账户合计</th></tr></thead>
 <tbody>{% for c in concentration %}
 <tr><td>{{ c.label }}</td><td>{{ c.year }}</td><td>{{ '{:,.2f}'.format(c.total) }}</td>
 {% for code, gain in c.first %}<td>{{ '{:+,.2f}'.format(gain) }}<small>{{ code }}</small></td>{% endfor %}
 <td>{{ '{:,.2f}'.format(c.lead) }}</td><td><b>{{ '{:.2%}'.format(c.share) }}</b></td><td>{{ '{:+,.2f}'.format(c.rest) }}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">按同一股票的期末权益减去基线期末权益排序，金额单位为元。分母包含变差账户的负差额，前两户占比可能超过 100%。若改善集中在少数账户，换一批股票时可能难以复现。此项为结果解释，未用来剔除样本或更改门槛。</p>
 {% endif %}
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
 <thead><tr><th>策略</th><th>盈利账户</th><th>平仓胜率</th><th>平均净收益</th><th>净收益中位数</th><th>回撤中位数</th><th>回撤 P90</th><th>平均仓位</th><th>成交笔数</th><th>总费用（元）</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr><td>{{ names[r.strategy] }}</td><td>{{ r.profitable_ratio|pct }}<small>{{ r.profitable_count }} / {{ r.success }}</small></td>
 <td>{{ r.win_rate|pct }}<small>{% if r.closed_trade_count %}{{ r.closed_trade_wins }} / {{ r.closed_trade_count }}{% else %}无平仓{% endif %}</small></td>
 <td class="{{ 'good' if r.mean_net_return>0 else 'bad' if r.mean_net_return<0 else '' }}"><b>{{ r.mean_net_return|pct(true) }}</b></td>
 <td>{{ r.median_net_return|pct(true) }}</td><td>{{ r.median_max_drawdown|pct }}</td><td>{{ r.p90_max_drawdown|pct }}</td><td>{{ r.mean_exposure|pct }}</td>
 <td>{{ r.trade_count }}</td><td>{{ '{:,.2f}'.format(r.total_fees) }}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">盈利账户比例为期末净收益大于零的账户数除以全部可比账户数。平仓胜率为扣费后盈利的平仓笔数除以全部平仓笔数。平均净收益对全部可比账户取算术平均。成交笔数含买和卖。回撤为逐股最大回撤的分布。平均仓位按账户计算每日收盘持仓市值占权益比例，包含空仓日，先按时间平均再按账户等权平均。零交易账户保留，跳过及失败不计入。</p>
{{ charts[loop.index0]|safe }}
 <p class="note pc-hint">组合净值为各户当天权益之和除以初始总本金。曲线可能重合，点击图例隐藏或恢复各组。移动指针或按左右方向键选日期，按回车查该日信号。收盘后发出的订单最早于下一交易日开盘执行。</p>
 <nav><a href="{{ p.year }}_nav.csv">每日净值</a><a href="{{ p.year }}_distribution.csv">逐股排序</a><a href="trigger_summary.csv">按买点分类</a><a href="#rules">触发条件</a></nav>
 <h3>新增入场和持仓占用</h3>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>策略</th><th>仅金叉</th><th>仅补充</th><th>两者同日</th><th>买入信号合计</th><th>其中窗口无效</th><th>持仓占用</th><th>查看明细</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr><td>{{ names[r.strategy] }}</td><td>{{ r.golden_only }}</td><td>{{ r.extra_only }}</td><td>{{ r.both_count }}</td>
 <td>{{ r.buy_signals }}</td><td>{{ r.fallback_count }}</td><td>{{ r.occupied_count }}</td>
 <td>{% for key,value in [('extra',r.extra_only),('both',r.both_count),('occupied',r.occupied_count)] if value %}
 <button type="button" hidden class="lookup-link" data-entry="{{ key }}" data-year="{{ p.year }}" data-strategy="{{ r.strategy }}">{{ '查占用' if key == 'occupied' else triggers[key] }}</button>
 {% else %}—{% endfor %}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">买入信号等于仅金叉、仅补充和两者同日之和。窗口无效时沿用原金叉和 50% 预算。没有主动拦截开关。持仓占用单列，不计入买单或拒单。预算调整组仍按金叉买入。</p>
 {% if p.trigger_summary %}
 <details class="trigger-trades">
  <summary>按买点来源查看成交、拒单和已平仓损益</summary>
  <p>每笔平仓按当初买入的信号归类。净损益已扣费，包含相应分红，未计入期末未卖持仓的浮动盈亏。只看补充交易的损益会遗漏已经持仓而错过的金叉，评价策略请看完整账户结果。</p>
  <div class="scroll" tabindex="0"><table>
  <thead><tr><th>策略</th><th>买点来源</th><th>买入信号</th><th>买入成交</th><th>买入拒单</th><th>期末未执行</th><th>持仓占用</th><th>盈利 / 平仓</th><th>已平仓净损益（元）</th><th>记录</th></tr></thead>
  <tbody>
  {% for key,name in names.items() %}
  {% for r in p.trigger_summary if r.strategy == key %}
  <tr{% if loop.first %} class="trigger-start"{% endif %}><td>{{ name }}</td><td>{{ triggers[r.trigger] }}</td>
  <td>{{ r.buy_signals }}</td><td>{{ r.buy_count }}</td><td>{{ r.buy_rejected }}</td><td>{{ r.buy_end }}</td><td>{{ r.occupied_count }}</td>
  <td>{{ r.closed_trade_wins }} / {{ r.closed_trade_count }}</td><td>{{ '{:,.2f}'.format(r.net_pnl) }}</td>
  <td>{% if r.buy_signals %}<button class="lookup-link" type="button" data-entry="{{ r.trigger }}" data-strategy="{{ key }}" data-year="{{ p.year }}" hidden>查买点</button>{% else %}—{% endif %}</td></tr>
  {% endfor %}
  {% endfor %}
  </tbody></table></div>
 </details>
 {% endif %}
 <h3>买卖与执行</h3>
 <div class="scroll" tabindex="0"><table><thead><tr><th>策略</th><th>发买单股数</th><th>买入信号</th><th>卖出信号</th><th>买入成交</th><th>卖出成交</th><th>拒单次数</th><th>涨停拒买</th><th>跌停拒卖</th><th>零成交账户</th><th>期末持仓账户</th></tr></thead>
 <tbody>{% for r in p.summary %}<tr><td>{{ names[r.strategy] }}</td>
 {% for k in ['triggered_accounts','buy_signals','sell_signals','buy_count','sell_count','rejection_count','limit_up_rejects','limit_down_rejects','zero_trades','final_positions'] %}<td>{{ r[k] }}</td>{% endfor %}</tr>{% endfor %}
 </tbody></table></div>
 <p class="note">拒单包括停牌、开盘封板、资金不足等。卖单可能重试多次。期末没有下个交易日可执行的信号单列，不计拒单。持仓按期末账本估值，不强平。</p>
</section>
{% endfor %}
<section id="detail" tabindex="-1">
 <h2>逐股结果与交易记录</h2>
 <nav><a href="accounts.csv">逐股账户 CSV</a><a href="signals.csv">信号、占用与执行 CSV</a><a href="closed_trades.csv">平仓明细 CSV</a></nav>
 <p class="note">点击账户代码可查该股信号。选择“仅补充”查新增买点，“两者同日”查金叉与补充条件同时命中，“持仓占用”查未能下单的基线金叉。预算是首次买入的信号日权益占比。展开“指标”核对当时的窗口数据。CSV 中比例以小数记录，金额以元计。</p>
 <noscript>逐股检索需要浏览器启用 JavaScript。也可直接打开上方 CSV。</noscript>
 <div id="lookup" class="controls" hidden>
  <div class="filters" id="tabs"><button data-tab="accounts">逐股账户</button><button data-tab="signals">信号与执行</button><button data-tab="closed">平仓明细</button><button id="back" hidden>返回净值图 ↑</button></div>
  <div class="filters">
   <select id="year" aria-label="年份"><option value="">两期</option><option>2025</option><option>2026</option></select>
   <select id="strategy" aria-label="策略"><option value="">全部策略</option>{% for k,v in names.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
   <select id="state" aria-label="状态"></select>
   <select id="side" aria-label="方向" hidden><option value="">全部方向</option><option value="BUY">买入</option><option value="SELL">卖出</option></select>
   <select id="trigger" aria-label="信号来源" hidden><option value="">全部来源</option>{% for key,label in triggers.items() %}<option value="{{ key }}">{{ label }}</option>{% endfor %}<option value="exit">退出</option></select>
   <select id="day" aria-label="信号日" hidden><option value="">全部信号日</option></select>
   <input id="query" aria-label="查找记录" type="search" placeholder="代码、名称、日期或原因">
   <button id="reset">清除筛选</button>
  </div>
  <div class="scroll" id="rows" tabindex="0"><table><thead></thead><tbody></tbody></table></div>
  <div class="pager"><output aria-live="polite"></output><button id="prev">上一页</button><button id="next">下一页</button></div>
 </div>
</section>
<section id="rules">
 <h2>个股行为假设与订单规则</h2>
 <p><a href="https://github.com/hxl-make/a-share-quant/issues/19#issuecomment-7657663819">公开材料与数据调查</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/19#issuecomment-7657672119">回测前登记的规则与判据</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/11">两期样本与基线</a></p>
 <h3>个股自己的参考点</h3>
 <p>所有候选都从 <a href="https://www.baostock.com/">BaoStock</a> 的个股日线和公司行为计算，不使用全市场情绪。T 是信号日。C 为对齐到 T 日的收盘，A 为原始成交额，V 为成交股数，F 为截至各日的累计价格因子。前 20 日均额和前高均取 T−20 至 T−1，不含 T。</p>
 <p>从 T−20 到 T 的 21 个交易日都要非停牌、非 ST，价格、量、额及因子均为正。窗口不完整或有无效值则只按原金叉和 50% 预算处理，不跨日补齐。</p>
 <ol>
  <li><b>前高突破</b> 考察追涨。空仓时，原金叉或当日收盘严格突破前 20 日最高收盘且成交额高于前 20 日均额，就按 50% 预算买入。成交放大也可能来自高位卖出。</li>
  <li><b>上方成交调仓</b> 考察回本卖压。把历史日均成交价 (A / V) × 当日 F / 信号日 F 换算到信号日尺度。H 为前 20 日中换算后日均成交价严格高于今收的日期对应的成交额占比。仅金叉买入，预算比例为 0.75 − 0.50 × H，四舍五入到 0.0001。历史成交会重复换手，H 不能代表真实套牢持仓。较高预算会放大盈亏。</li>
  <li><b>恐慌收复</b> 考察连续下跌后的承接。空仓遇金叉或同时满足三条就按 50% 预算买入。T−4 至 T−1 的四个收盘依次严格降低，昨日成交额高于含昨日的前 20 日均额，且今收严格高于 T−2 收盘。急跌后的反弹可能短暂。</li>
 </ol>
 <h3>账本与验证范围</h3>
 <p>两期均从年初空仓开始，不跨年预热。基线在空仓、昨日 MA5 ≤ MA20 且今日 MA5 &gt; MA20 时以 50% 预算买入。前高突破与恐慌收复各自独立增加买点，无须均线已转强。只要空仓就按当日条件重判，金叉与补充条件同日满足只发一单。持仓中不加仓或调仓。</p>
 <p>原死叉（昨日 MA5 ≥ MA20 且今日 MA5 &lt; MA20）或收盘价 ≤ 可比入场价的 92% 时发清仓指令。补充买点可能出现在 MA5 仍低于 MA20 时，若之后一直未出现新死叉且未触及止损，可能持有至期末。</p>
 <p>下一交易日开盘尝试，买入只试一次，卖出失败跨日重试，期末按账本估值不强平。统一使用 T+1、100 股一手、成交日费率和双向 1 tick 不利滑点。停牌拒单，涨停开盘拒买，跌停开盘拒卖。每只股票独立记账，资金不能跨股调拨。</p>
 <p>2025 年股票池有前视与幸存者偏差。2026 年区间的基线等结果已知，且两期样本构成不同。历史数据还可能经过修订。成交分布与价格只能用于检验行为假设，日线不能辨认真实交易者、持有成本或交易动机。</p>
</section>
<footer>日线研究 · 每股独立 100,000 元 · 不涉及实盘。查看图表与检索无需联网，来源链接需要网络。</footer>
</main>
<script>
(() => {
const tables={{ tables|tojson }}, names={{ names|tojson }};
const headers={
 accounts:['代码与名称','年份','策略','状态','净收益','持仓占用','首次占用原因','最大回撤','平均仓位','平仓胜率','成交笔数','费用','期末权益','买入信号','仅金叉','仅补充','两者同日','窗口无效','首次买入信号日','首次触发或排除原因'],
 signals:['代码与名称','年份','策略','状态','信号日','方向','来源','预算','信号与执行依据','个股指标','执行日','尝试序号','成交股数','原始开盘','成交价','费用'],
 closed:['代码与名称','年份','策略','买入日','卖出日','股数','买入成本','卖出净额','计入分红','净损益','净收益']
};
const labels={success:'成功',skipped:'跳过',failed:'失败',occupied:'持仓占用',filled:'成交',rejected:'拒单',end:'期末未执行',issued:'已发单'};
const sources={golden:'仅金叉',extra:'仅补充',both:'两者同日',exit:'退出'};
const el=id=>document.getElementById(id);
const year=el('year'), strategy=el('strategy'), state=el('state'), query=el('query');
const day=el('day'), trigger=el('trigger'), side=el('side'), back=el('back');
const list=el('rows'), tabs=el('tabs').querySelectorAll('[data-tab]');
const dates=Array.from(document.querySelectorAll('svg[data-chart="nav"]')).flatMap(svg=>JSON.parse(svg.dataset.dates));
function fillDays(){
 const selected=day.value;
 day.replaceChildren(new Option('全部信号日',''));
 for (const d of dates) if(!year.value || d.startsWith(year.value)) day.add(new Option(d,d));
 day.value=selected.startsWith(year.value)?selected:'';
}
const money=x=>x===''?'—':Number(x).toFixed(2);
const pct=x=>x===''?'—':(Number(x)*100).toFixed(Number(x)&&Math.abs(Number(x))<.001?4:2)+'%';
let mode='accounts', page=0, matches=[], size=25;
function cells(r) {
 const common=[r[2]+' '+r[3],r[0],names[r[1]]];
 if(mode==='accounts')return [...common,labels[r[4]],pct(r[5]),r[15],r[16],pct(r[6]),pct(r[21]),pct(r[7]),
     r[8],money(r[9]),money(r[10]),r[11],...r.slice(17,21),r[12],r[13]||r[14]];
 if(mode==='signals')return [...common,labels[r[4]],r[5],r[6]==='BUY'?'买':'卖',sources[r[16]],pct(r[17]),
    r.slice(13,16).filter(Boolean).join(' · '),'',r[7],r[8],r[9],money(r[10]),money(r[11]),money(r[12])];
 return [...common,...r.slice(4,7),...r.slice(7,11).map(money),pct(r[11])];
}
function metrics(cell,r){
 const d=document.createElement('details'),title=document.createElement('summary');
 cell.className='readout';
 title.textContent=r[18]==='1'?'指标 · H '+pct(r[28]):'指标 · 窗口无效';
 const grid=document.createElement('div');
 grid.className='readout-grid';
 const values=r.slice(19,29);
 const keys=['T 收盘','前 20 日最高收盘','当日成交额','前 20 日均额','昨日成交额','T−4 收盘','T−3 收盘','T−2 收盘','T−1 收盘','上方成交占比 H'];
 keys.forEach((key,i)=>{
   const label=document.createElement('span'), amount=document.createElement('b');
   label.textContent=key;
   amount.textContent=!values[i]?'—':i===9?pct(values[i]):i>=2&&i<=4?money(values[i]):Number(values[i]).toFixed(4);
   grid.append(label,amount);
 });
 d.append(title,grid);
 cell.replaceChildren(d);
}
function render(){
 const start=page*size;
 list.querySelector('tbody').replaceChildren();
 for(const r of matches.slice(start,start+size)){
   const tr=list.querySelector('tbody').insertRow();
   for(const v of cells(r))tr.insertCell().textContent=v||'—';
   if(mode!=='closed')tr.cells[mode==='signals'?8:6].className='wrap';
   if(mode==='signals')metrics(tr.cells[9],r);
   if(mode==='accounts'){
     tr.lastChild.className='wrap';
     if(r[4]==='success'){
       const button=document.createElement('button');
       button.className='lookup-link';
       button.textContent=r[2];
       button.title='查看此账户的信号与执行';
       button.onclick=()=>openSignals({year:r[0],strategy:r[1],code:r[2]},button);
       tr.cells[0].replaceChildren(button,document.createTextNode(r[3]));
     }
   }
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
   &&(!state.value||(state.value==='issued'?r[4]!=='occupied':r[4]===state.value))
   &&(!q||r.join(' ').toLowerCase().includes(q))
   &&(mode!=='signals'||((!trigger.value||r[16]===trigger.value)&&(!day.value||r[5]===day.value)
   &&(!side.value||r[6]===side.value))));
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
 trigger.hidden=day.hidden=side.hidden=mode!=='signals';
 trigger.value=day.value=side.value='';
 if(mode==='signals')fillDays();
 for(const k of (mode==='accounts'?['success','skipped','failed']:['issued','occupied','filled','rejected','end']))state.add(new Option(labels[k],k));
 back.hidden=true;
 filter();
}
for(const tab of tabs)tab.onclick=()=>switchMode(tab.dataset.tab);
for(const field of [strategy,state,query,trigger,day,side])field.oninput=filter;
year.oninput=()=>{fillDays();filter()};
function openSignals(chosen, origin){
 const previous={year:year.value,strategy:strategy.value,query:query.value,state:state.value,page:page,
   left:list.scrollLeft,top:list.scrollTop};
 year.value=chosen.year;
 strategy.value=chosen.strategy||'';
 query.value=chosen.code||'';
 switchMode('signals');
 day.value=chosen.day||'';
 trigger.value=chosen.trigger||'';
 side.value=chosen.side||'';
 state.value=chosen.state||'';
 filter();
 back.hidden=false;
 back.textContent=chosen.code?'返回逐股账户 ↑':chosen.strategy?'返回买点统计 ↑':'返回净值图 ↑';
 back.onclick=()=>{
   if(chosen.code){
     year.value=previous.year;
     strategy.value=previous.strategy;
     query.value=previous.query;
     switchMode('accounts');
     state.value=previous.state;
     filter();
     page=previous.page;
     render();
     list.scrollTop=previous.top;
     list.scrollLeft=previous.left;
     el('detail').focus({preventScroll:true});
   }else{
     origin.focus({preventScroll:true});
     origin.scrollIntoView({block:'center'});
   }
 };
 el('detail').focus({preventScroll:true});
 el('detail').scrollIntoView({block:'start'});
}
document.addEventListener('select-signals',event=>{
 openSignals(event.detail,event.target.querySelector('svg[data-chart="nav"]'));
});
for(const entry of document.querySelectorAll('button[data-entry]')){
 entry.hidden=false;
 const k=entry.dataset.entry;
 entry.onclick=()=>openSignals({year:entry.dataset.year,strategy:entry.dataset.strategy,
    trigger:k==='occupied'?'':k,state:k==='occupied'?'occupied':'issued',side:'BUY'},entry);
}
el('prev').onclick=()=>{page--;render()};
el('next').onclick=()=>{page++;render()};
el('reset').onclick=()=>{year.value=strategy.value=query.value=state.value=day.value=trigger.value=side.value='';fillDays();filter()};
switchMode(mode);
el('lookup').hidden=false;
})();
</script></body></html>
"""
