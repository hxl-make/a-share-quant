"""市场情绪和均线策略的两期验证。曲线、差值和可检索明细全部内嵌。"""

from jinja2 import Environment

from aquant.report.sentiment_charts import PHASE_COLORS, render_charts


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


def _coverage(market):
    return dict(low=min(r["rows"] / r["listed"] for r in market),
                missing=sum(r["missing"] for r in market),
                eligible=min(r["eligible"] for r in market),
                peak=max(r["eligible"] for r in market),
                observed=min((r["observed"] for r in market if r["observed"]), default=0),
                most=max(r["observed"] for r in market))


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
            "reason reject_code reject_detail phase breadth premium loss_ratio weight"),
        "closed": _records(periods, "closed",
            "year strategy code name entry_date exit_date quantity entry_cost_total exit_proceeds_net "
            "dividend_income net_pnl net_return"),
    }
    return env.from_string(_PAGE).render(
        periods=periods, names=names, passed=passed, tables=tables,
        comparisons=list(_comparisons(periods)), phases=PHASE_COLORS,
        coverage=[_coverage(p.market) for p in periods],
        charts=[render_charts(p.nav, p.distribution, p.market) for p in periods],
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>市场情绪与均线金叉 · 两期回测</title>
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
.phase-key{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:8px}
.phase-trades{margin-top:14px}
.phase-trades p{margin-top:10px}
.phase-trades .scroll{max-height:470px}
.phase-trades th{position:sticky;top:0;z-index:1}
.phase-trades th:first-child{z-index:2}
.phase-trades tr.phase-start td{border-top:2px solid #c5d5de}
.phase-trades button{cursor:pointer;background:none;border:none;color:#145777;padding:0;font:inherit;text-decoration:underline;text-underline-offset:3px}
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
 <small>本地回测　 /　 ISSUE 17　 /　 事前登记 v1</small>
 <h1>用市场情绪判断金叉，能否改善均线策略？</h1>
 {% if passed %}
 <p><strong>通过两期全部门槛的候选为 {{ passed|join("、") }}。</strong>各组只改变一条买入规则，未叠加其他条件。</p>
 {% else %}
 <p><strong>三种候选均未通过两期验证，保留均线基线。</strong>只调整是否开仓或首次买入预算，卖出规则、初始本金和费率保持一致。</p>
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
 <p>用沪深市场的涨跌分布和昨日涨停股的今日表现衡量情绪。同一期内，四组使用相同的股票和交易日。</p>
 <nav><a href="#decision">两期裁决</a><a href="#y2025">2025 年成功子池</a><a href="#y2026">2026 年沪深 300</a><a href="#detail">逐股与拦截检索</a><a href="#rules">阶段定义与来源</a><a href="summary.csv">下载汇总 CSV</a></nav>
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
 {% set cv=coverage[loop.index0] %}
 <p class="note pc-hint"><strong>沪深市场覆盖</strong>　每日上市股票的原始日线最低覆盖率 {{ '{:.4%}'.format(cv.low) }}，全期缺失 {{ cv.missing }} 条股票日线。每天可比 {{ cv.eligible }}–{{ cv.peak }} 只。昨板组有可比样本时为 {{ cv.observed }}–{{ cv.most }} 只。</p>
 <p class="note">每个色带对应当日收盘后的市场阶段。B 只在涨跌股中计算，P 和 L 只看昨日收盘涨停、今日仍可比的股票。无观测时沿用基线。部分阶段天数有限，且同一天的不同股票共享同一情绪观测。同一阶段内的多笔成交不能都看作独立的市场验证。</p>
 <p class="note">组合净值为当天合计权益除以期初总本金。曲线可能重合，点击策略图例可逐条隐藏或恢复。底色只标记当日情绪，信号最早于下一交易日执行，不能把当日盈亏归因于当日阶段。</p>
 <nav><a href="{{ p.year }}_nav.csv">每日净值</a><a href="{{ p.year }}_distribution.csv">逐股排序</a><a href="market.csv">两期逐日情绪</a><a href="phase_summary.csv">分阶段统计</a><a href="#rules">阶段定义</a></nav>
 <h3>买卖信号与执行</h3>
 <div class="scroll" tabindex="0"><table><thead><tr><th>策略</th><th>拦截次数</th><th>发买单股数</th><th>买入信号</th><th>卖出信号</th><th>买入成交</th><th>卖出成交</th><th>拒单次数</th><th>涨停拒买</th><th>跌停拒卖</th><th>零成交账户</th><th>期末持仓账户</th></tr></thead>
 <tbody>{% for r in p.summary %}<tr><td>{{ names[r.strategy] }}</td>
 {% for k in ['blocked_count','triggered_accounts','buy_signals','sell_signals','buy_count','sell_count','rejection_count','limit_up_rejects','limit_down_rejects','zero_trades','final_positions'] %}<td>{{ r[k] }}</td>{% endfor %}</tr>{% endfor %}
 </tbody></table></div>
 <p class="note">拦截发生在发单前，不计入买入信号或拒单。拒单含停牌、开盘封板、资金不足等。卖单可能重试多次。期末尚无下一交易日的信号单列为“期末未执行”，不计拒单。持仓按期末账本估值，不强平。</p>
 {% if p.phase_summary %}
 <details class="phase-trades">
  <summary>按买入信号日的情绪阶段比较成交与已平仓损益</summary>
  <p>同一阶段下各策略共用同一批市场日期，交易日数不能跨策略相加。买入信号数等于买入成交、拒单和期末未执行之和，拦截另计。下表不含期末持仓的浮动盈亏，不能直接与全池净收益比较。</p>
  <div class="scroll" tabindex="0"><table>
  <thead><tr><th>阶段</th><th>交易日</th><th>策略</th><th>拦截</th><th>买入信号</th><th>买入成交</th><th>买入拒单</th><th>期末未执行</th><th>盈利 / 平仓</th><th>已平仓净损益（元）</th><th>记录</th></tr></thead>
  <tbody>
  {% for phase, color in phases.items() %}
  {% for r in p.phase_summary if r.phase == phase %}
  <tr{% if loop.first %} class="phase-start"{% endif %}><td><i class="phase-key" style="background:{{ color }}"></i>{{ phase }}</td>
  <td>{{ r.days }}</td><td>{{ names[r.strategy] }}</td><td>{{ r.blocked_count }}</td><td>{{ r.buy_signals }}</td>
  <td>{{ r.buy_count }}</td><td>{{ r.buy_rejected }}</td><td>{{ r.buy_end }}</td>
  <td>{{ r.closed_trade_wins }} / {{ r.closed_trade_count }}</td><td>{{ '{:,.2f}'.format(r.net_pnl) }}</td>
  <td>{% if r.buy_signals or r.blocked_count %}<button type="button" data-entry="{{ phase }}" data-strategy="{{ r.strategy }}" data-year="{{ p.year }}" hidden>查买点</button>{% else %}—{% endif %}</td></tr>
  {% endfor %}
  {% endfor %}
  </tbody></table></div>
 </details>
 {% endif %}
</section>
{% endfor %}
<section id="detail" tabindex="-1">
 <h2>逐股结果与交易记录</h2>
 <nav><a href="accounts.csv">逐股账户 CSV</a><a href="signals.csv">信号、拦截与执行 CSV</a><a href="closed_trades.csv">平仓明细 CSV</a></nav>
 <p class="note">“信号与执行”可按信号日、阶段和策略查当时的依据。预算是首次买入上限占信号日权益的比例，实际成交还受最小手数、费用和开盘状态影响。卖出重试仍显示原信号日的阶段。CSV 的收益、比值、预算占比和百分位以小数记录，金额单位为元。</p>
 <noscript>逐股检索需要浏览器启用 JavaScript。也可直接打开上方 CSV。</noscript>
 <div id="lookup" class="controls" hidden>
  <div class="filters" id="tabs"><button data-tab="accounts">逐股账户</button><button data-tab="signals">信号与执行</button><button data-tab="closed">平仓明细</button><button id="back" hidden>返回净值图 ↑</button></div>
  <div class="filters">
   <select id="year" aria-label="年份"><option value="">两期</option><option>2025</option><option>2026</option></select>
   <select id="strategy" aria-label="策略"><option value="">全部策略</option>{% for k,v in names.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
   <select id="state" aria-label="状态"></select>
   <select id="side" aria-label="方向" hidden><option value="">全部方向</option><option value="BUY">买入</option><option value="SELL">卖出</option></select>
   <select id="phase" aria-label="信号日阶段" hidden><option value="">全部阶段</option>{% for key in phases %}<option>{{ key }}</option>{% endfor %}</select>
   <select id="day" aria-label="信号日" hidden><option value="">全部信号日</option></select>
   <input id="query" aria-label="查找记录" type="search" placeholder="代码、名称、日期或原因">
   <button id="reset">清除筛选</button>
  </div>
  <div class="scroll" id="rows" tabindex="0"><table><thead></thead><tbody></tbody></table></div>
  <div class="pager"><output aria-live="polite"></output><button id="prev">上一页</button><button id="next">下一页</button></div>
 </div>
</section>
<section id="rules">
 <h2>如何判定当日情绪与买入预算</h2>
 <p><a href="https://github.com/hxl-make/a-share-quant/issues/17#issuecomment-7656221124">公开材料与数据调查</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/17#issuecomment-7656234172">回测前登记的规则与判据</a> ·
 <a href="https://github.com/hxl-make/a-share-quant/issues/11">两期样本与基线</a></p>
 <h3>沪深市场观测</h3>
 <p>每个交易日收盘后，使用 <a href="https://www.baostock.com/">BaoStock</a> 沪深股票日线重建当日市场。范围包括主板、创业板和科创板，未覆盖北交所。退市股票在退出前仍按当天资格判断。停牌、ST、上市首五个交易日、无效价格及超过普通涨跌幅的异常记录排除。单日原始行情覆盖率不足 99% 时暂停核验。</p>
 <p>用未复权收盘和当日参考昨收比较涨跌。主板按 ±10%、科创板和创业板按 ±20% 估计收盘封板，边界价格四舍五入至分。连板仅计连续可比交易日的收盘涨停。日线无法识别所有交易限制例外，也无法重建封板先后或判断资金身份。</p>
 <p><b>B 上涨占比</b> 等于上涨家数除以上涨和下跌家数之和，平盘另列。<b>P 昨板平均溢价</b> 取昨天收盘涨停、今天仍可比的股票，计算今天收盘除以参考昨收再减一，各股收益先四舍五入至小数点后 12 位，再取等权平均。<b>L 昨板下跌占比</b> 取同组中下跌家数占比。三项均在信号日收盘时确定，无法证明昨晚能以涨停价买入。</p>
 <h3>按顺序命中第一个条件即确定当日阶段</h3>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>阶段</th><th>判断条件</th><th>亏损扩散停做</th><th>情绪调仓</th></tr></thead>
 <tbody>
 {% for phase, condition, gate, size in [
    ('无观测', '上涨与下跌家数合计为零，或昨日涨停股今日无可比样本', '50%', '50%'),
    ('冰点', 'B ≤ 25% 且 P ≤ 0', '拦截', '25%'),
    ('高潮', 'B ≥ 75% 且 P > 0', '50%', '50%'),
    ('修复', '上一交易日 P ≤ 0 且今日 P > 0，上一日 P 缺失时不判修复', '50%', '75%'),
    ('发酵', 'B > 50% 且 P > 0', '50%', '75%'),
    ('退潮', 'B ≤ 50% 且 P ≤ 0', '拦截', '25%'),
    ('分歧', '其余有观测日', '50%', '50%')] %}
 <tr><td><i class="phase-key" style="background:{{ phases[phase] }}"></i>{{ phase }}</td><td>{{ condition }}</td><td>{{ gate }}</td><td>{{ size }}</td></tr>
 {% endfor %}
 </tbody></table></div>
 <p><b>普涨中避分歧</b> 直接检查 B &gt; 50% 且 L &gt; 50%，同时满足即拦截，其他情况仍以 50% 买入。这条规则考察昨日强势股中下跌的家数，与表中的“分歧”阶段含义不同。</p>
 <p>三个候选分别与基线比较，不叠加。上表的百分数仅改变首次买入预算。情绪调仓在修复和发酵期将预算提高到 75%，可能同时放大收益和损失。交易次数和持仓规模的变化也会影响回撤，不能单凭回撤较低推断择时更好。</p>
 <h3>账本与验证范围</h3>
 <p>两期各自从年初空仓开始，均线、昨板、连板不跨年预热。使用截至信号日的可比收盘价计算简单均线。空仓时，前一日 MA5 ≤ MA20 且当日 MA5 &gt; MA20 即出现金叉。基线预算为当日权益的 50%。被拦截的金叉当日失效，不补单。持仓后不按阶段改变仓位，死叉或收盘价 ≤ 可比入场价的 92% 即发清仓指令。</p>
 <p>下一交易日开盘尝试，买入只试一次，卖出失败跨日重试，期末按账本估值不强平。统一使用 T+1、100 股一手、成交日费率和双向 1 tick 不利滑点。停牌拒单，涨停开盘拒买，跌停开盘拒卖。每只股票独立记账，资金不能跨股调拨。</p>
 <p>2025 年股票池有前视与幸存者偏差。2026 年区间的基线等结果已知，且两期样本构成不同。历史数据还可能经过修订。情绪阶段是基于群体涨跌的可计算假设，无法直接观察交易者动机，也不能推断下一期表现。</p>
</section>
<footer>日线研究 · 每股独立 100,000 元 · 不涉及实盘。查看图表与检索无需联网，来源链接需要网络。</footer>
</main>
<script>
(() => {
const tables={{ tables|tojson }}, names={{ names|tojson }};
const headers={
 accounts:['代码与名称','年份','策略','状态','净收益','拦截次数','首次拦截原因','最大回撤','平仓胜率','成交笔数','费用','期末权益','买入信号','首次买入信号日','首次触发或排除原因'],
 signals:['代码与名称','年份','策略','状态','信号日','方向','阶段','预算','触发、拦截或拒单原因','上涨占比 B','昨板溢价 P','昨板下跌占比 L','执行日','尝试序号','成交股数','原始开盘','成交价','费用'],
 closed:['代码与名称','年份','策略','买入日','卖出日','股数','买入成本','卖出净额','计入分红','净损益','净收益']
};
const labels={success:'成功',skipped:'跳过',failed:'失败',blocked:'拦截',filled:'成交',rejected:'拒单',end:'期末未执行'};
const el=id=>document.getElementById(id);
const year=el('year'), strategy=el('strategy'), state=el('state'), query=el('query');
const day=el('day'), phase=el('phase'), side=el('side'), back=el('back');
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
 if(mode==='accounts')return [...common,labels[r[4]],pct(r[5]),r[15],r[16],pct(r[6]),pct(r[7]),r[8],money(r[9]),money(r[10]),r[11],r[12],r[13]||r[14]];
 if(mode==='signals')return [...common,labels[r[4]],r[5],r[6]==='BUY'?'买':'卖',r[16],pct(r[20]),
   r.slice(13,16).filter(Boolean).join(' · '),pct(r[17]),pct(r[18]),pct(r[19]),
   r[7],r[8],r[9],money(r[10]),money(r[11]),money(r[12])];
 return [...common,...r.slice(4,7),...r.slice(7,11).map(money),pct(r[11])];
}
function render(){
 const start=page*size;
 list.querySelector('tbody').replaceChildren();
 for(const r of matches.slice(start,start+size)){
   const tr=list.querySelector('tbody').insertRow();
   for(const v of cells(r))tr.insertCell().textContent=v||'—';
   if(mode!=='closed')tr.cells[mode==='signals'?8:6].className='wrap';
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
   &&(!state.value||r[4]===state.value)&&(!q||r.join(' ').toLowerCase().includes(q))
   &&(mode!=='signals'||((!phase.value||r[16]===phase.value)&&(!day.value||r[5]===day.value)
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
 phase.hidden=day.hidden=side.hidden=mode!=='signals';
 phase.value=day.value=side.value='';
 if(mode==='signals')fillDays();
 for(const k of (mode==='accounts'?['success','skipped','failed']:['blocked','filled','rejected','end']))state.add(new Option(labels[k],k));
 filter();
}
for(const tab of tabs)tab.onclick=()=>switchMode(tab.dataset.tab);
for(const field of [strategy,state,query,phase,day,side])field.oninput=filter;
year.oninput=()=>{fillDays();filter()};
function openSignals(chosen, origin){
 year.value=chosen.year;
 strategy.value=chosen.strategy||'';
 query.value='';
 switchMode('signals');
 day.value=chosen.day||'';
 phase.value=chosen.phase;
 side.value=chosen.side||'';
 filter();
 back.hidden=false;
 back.textContent=chosen.strategy?'返回阶段统计 ↑':'返回净值图 ↑';
 back.onclick=()=>{origin.focus({preventScroll:true});origin.scrollIntoView({block:'center'})};
 el('detail').focus({preventScroll:true});
 el('detail').scrollIntoView({block:'start'});
}
document.addEventListener('select-signals',event=>{
 openSignals(event.detail, event.target.querySelector('svg[data-chart="nav"]'));
});
for(const entry of document.querySelectorAll('.phase-trades [data-entry]')){
 entry.hidden=false;
 entry.onclick=()=>openSignals({year:entry.dataset.year, strategy:entry.dataset.strategy,
    phase:entry.dataset.entry, side:'BUY'},entry);
}
el('prev').onclick=()=>{page--;render()};
el('next').onclick=()=>{page++;render()};
el('reset').onclick=()=>{year.value=strategy.value=query.value=state.value=day.value=phase.value=side.value='';fillDays();filter()};
switchMode(mode);
el('lookup').hidden=false;
})();
</script></body></html>
"""
