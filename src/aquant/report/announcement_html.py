"""逐股公告实验。内嵌审计、日线曲线及逐笔明细，断网即可查看。"""

from collections import Counter
from decimal import Decimal

from jinja2 import Environment

from aquant.report.announcement_charts import render_charts


POSITION = "position_date r20 range20 to_high profit_share"
FIELDS = {
    "accounts": "code name status net_return delta_return win_rate closed_trade_wins closed_trade_count "
                "max_drawdown trade_count total_fees final_equity final_shares buy_signals blocked_count "
                "occupied_count first_signal first_reason reason_detail",
    "signals": "code name signal_date anchor_date side status trade_date action notice_date category zone trigger reason "
               "position_date r20 range20 to_high profit_share title em_id cn_id "
               "attempt quantity raw_open price fee weight reject_code reject_detail",
    "closed": "code name entry_date exit_date net_pnl net_return quantity entry_cost_total "
              "exit_proceeds_net dividend_income",
    "events": f"code name notice_date category action zone anchor_date trade_date {POSITION} title em_id cn_id",
}


def _records(periods):
    # 可重复的长原因只内嵌一次，字段位置由表头指定。运行时分页，避免生成数十万个 DOM 单元格。
    reasons = {}
    result = {}
    for table, fields in FIELDS.items():
        columns = fields.split()
        rows = []
        for p in periods:
            for r in getattr(p, table):
                values = [str(p.year), r["strategy"]]
                for k in columns:
                    value = "" if r.get(k) is None else str(r[k])
                    if value and k.endswith("reason"):
                        value = reasons.setdefault(value, len(reasons))
                    values.append(value)
                rows.append(values)
        result[table] = {"columns": columns, "rows": rows}
    result["reasons"] = list(reasons)
    return result


def _decimal(value):
    return Decimal(str(value))


def _pct(value, signed=False):
    if value is None:
        return "—"
    x = _decimal(value)
    digits = 4 if 0 < abs(x) < Decimal("0.001") else 2
    return f"{x:+.{digits}%}" if signed and x else f"{x:.{digits}%}"


def _points(value):
    if value is None:
        return "—"
    x = _decimal(value) * 100
    if not x:
        return "0.00"
    return f"{x:+.3g}" if abs(x) < Decimal("0.01") else f"{x:+.3f}"


def _money(value):
    return f"{_decimal(value):+,.2f}" if value else "0.00"


def _compare(a, b):
    """候选减对照。按分、原始笔数和原始户数检查严格改善。"""
    n, m = a["closed_trade_count"], b["closed_trade_count"]
    change = b["closed_trade_wins"] * n - a["closed_trade_wins"] * m
    if a["success"] != b["success"] or not a["success"]:
        raise ValueError("两组可比样本数量不符。")
    size = a["success"]
    cash = _decimal(b["end_equity"]) - _decimal(a["end_equity"])
    changes = [
        Decimal(b["profitable_count"] - a["profitable_count"]) / size,
        Decimal(change) / (n * m) if n and m else None,
        cash / (100000 * size),
    ]
    return [(v, v is not None and v > 0) for v in changes]


def _decision(period, key):
    rows = {r["strategy"]: r for r in period.summary}
    current = rows[key]
    versus = [_compare(rows[ref], current) for ref in ("ma_cross", "ma_anchor_break")]
    events = [r for r in period.events if r["strategy"] == key]
    zones = Counter(r["zone"] for r in events)
    return dict(
        year=period.year, row=current, versus=versus,
        score=sum(ok for group in versus for _, ok in group),
        small=current["news_fills"] < 30 or current["news_stocks"] < 20,
        zones=sorted(zones.items()), notices=len(events), stocks=len({r["code"] for r in events}),
    )


def _review(period):
    rows = period.events
    dates = [r["trade_date"] for r in period.nav]
    for r in rows:
        notice = str(r["notice_date"])
        if not notice or notice == "None":
            raise ValueError("公告日期缺失。")
        if r.get("position_date") and str(r["position_date"]) >= notice:
            raise ValueError(f"{notice} 的股价位置混入了公告日及之后的价格。")
        if r.get("trade_date") and str(r["trade_date"]) <= notice:
            raise ValueError(f"{notice} 的开盘日期不能早于或等于公告日。")
    return dict(year=period.year, count=len(rows), stock_count=len({r["code"] for r in rows}),
                holidays=sum(str(r["notice_date"]) not in dates for r in rows),
                unknown=sum(r["zone"] == "不足" for r in rows),
                no_open=sum(not r.get("trade_date") for r in rows))


def render_study(periods, names, passed) -> str:
    env = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "separators": (",", ":")}
    env.filters.update(pct=_pct, points=_points, money=_money, dec=_decimal)
    candidates = list(names)[2:]
    verdicts = {k: [_decision(p, k) for p in periods] for k in candidates}
    expected = [names[k] for k, two in verdicts.items() if all(r["score"] == 6 for r in two)]
    if sorted(passed) != sorted(expected):
        raise ValueError("报告裁决与两期双对照门槛不一致。")
    return env.from_string(_PAGE).render(
        periods=periods, names=names, passed=passed, verdicts=verdicts, candidates=candidates,
        reviews=[_review(p) for p in periods], records=_records(periods), charts=[render_charts(p.nav, p.distribution, names) for p in periods],
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>公告与股价位置 · 两期逐股对照</title>
<style>
:root{--ink:#142f46;--dim:#526b7b;--line:#dbe4e9;--good:#00705f;--bad:#a33a24;--soft:#eef4f7;--gold:#a9531b}
*{box-sizing:border-box}
body{margin:0;background:#f2f6f7;color:var(--ink);font:14px/1.58 "Segoe UI","Microsoft YaHei",sans-serif;
 font-variant-numeric:tabular-nums}
main{width:min(1340px,95%);margin:24px auto 60px}
section,header{min-width:0;padding:21px 25px;background:white;border:1px solid var(--line);border-radius:14px}
header{background:#132f47;color:white;border:0;padding:24px 27px}
header span,header small{color:#bcd5dc}header small{letter-spacing:.13em}
h1,h2,h3,p{margin:0}h1{font-size:clamp(23px,3vw,31px);letter-spacing:.01em}h2{font-size:20px}h3{font-size:16px}
strong,b{font-weight:650}
p{margin:7px 0}
a,.link{color:#11577c;text-underline-offset:3px;text-decoration:underline}
small,.note{font-size:13px;color:var(--dim)}
.flex,.wrap,nav,.filters,.tools{display:flex;gap:10px 16px;flex-wrap:wrap;align-items:center}
.flex,.tools{justify-content:space-between}
nav{padding:14px 4px}
.badge{color:#a7f6e8;font-size:16px;font-weight:650}
.kpis{display:grid;grid-template-columns:repeat(3, minmax(0,1fr));gap:25px;margin-top:18px}
.kpis article{border-top:1px solid #41617a;padding-top:10px}
.kpis b{font-size:21px;margin-left:10px;color:#a5eeeb}
.kpis span{font-size:13px}
.pass,.pos{color:var(--good)}.fail,.neg{color:var(--bad)}
.pill{display:inline-block;background:#e7f6f1;border-radius:6px;padding:2px 7px;font-weight:650}
.pill.fail{background:#fbede8}
.scroll{overflow:auto;border:1px solid var(--line);border-radius:9px;margin:13px 0}
table{width:100%;border-spacing:0;white-space:nowrap;text-align:right;font-size:13px}
th,td{padding:8px 13px;vertical-align:middle;border-bottom:1px solid #e5edf2}
th{color:#405c70;background:var(--soft);font-weight:600}
td{background:white}
tr:last-child td{border-bottom:0}
td:first-child,th:first-child{position:sticky;left:0;text-align:left;font-weight:600}
tr:hover td{background:#f5f9fa}
tr.ref td{background:#fff7ec;color:#87481b}
.period{margin-top:24px}
.period>h2{margin:0 0 10px 3px}
.period section+section,#detail,#rules{margin-top:16px}
section h3{margin-top:15px}
.note-box{padding:9px 14px;background:#fff6e6;border-left:3px solid #c78030;color:#76451d;font-size:13px}
.loose td{padding-top:10px;padding-bottom:10px}
button,input,select{font:inherit;border-radius:7px;padding:6px 10px;border:1px solid #c6d6de;background:white;color:var(--ink);max-width:100%}
button,select{cursor:pointer}button:hover,select:hover{background:#eaf4f5}
button:disabled{opacity:.55;cursor:default}
button.link{border:0;padding:0;background:transparent;text-align:left;font-weight:600}
button.link:hover{color:var(--good)}
:focus-visible{outline:2px solid #38799c;outline-offset:2px}
details{margin-top:10px}summary{cursor:pointer;color:#1b577b}
.filters{margin:12px 0;gap:8px}
#search{flex:1 1 210px;min-width:120px}
#rows{max-height:69vh}
#rows td{vertical-align:top}
#rows td.long{white-space:normal;text-align:left;min-width:240px;max-width:396px;overflow-wrap:anywhere}
#rows th{position:sticky;top:0;z-index:1}#rows th:first-child{z-index:2}
#rows .link{display:block}#rows .empty{text-align:center;padding:30px;color:var(--dim)}
#rules li{margin-bottom:7px}#rules ul{padding-left:1.5em;margin-bottom:0}
.zone{display:inline-block;margin:2px 9px 2px 0;color:#1b5274;font-size:13px}
.news td:nth-child(4){text-align:left;white-space:normal;min-width:128px}
.sep{border-left:1px solid var(--line)}
.matrix th{text-align:center}.matrix tr:first-child th:first-child{text-align:left}
.matrix tr:nth-child(2) th:first-child{position:static}
.matrix tbody td:not(:first-child){text-align:center}
.matrix td:first-child{z-index:1}.matrix td{padding:8px 10px}
.matrix .year{text-align:center}
.matrix tr:nth-child(even) td{border-bottom:2px solid #cddce4}
.matrix tr:last-child td{border-bottom:none}
.filters label{font-size:13px;color:#34536b}
#newsOnly{accent-color:#176657;vertical-align:middle}
#rows{max-height:570px}#rows td.long{min-width:250px}
#checks{margin-top:16px}
[hidden]{display:none!important}
@media(max-width:820px){
 main{width:96%;margin:9px auto}section,header{padding:14px}
 .kpis{display:block;margin-top:12px}.kpis article{margin-top:8px;padding-top:6px}
 .kpis .wrap{display:inline-flex;margin-left:10px;gap:3px}.kpis b{font-size:17px}
 th,td{padding:7px 10px}#rows td:first-child,#rows th:first-child{position:static}
 .filters{gap:7px}#rows td.long{min-width:205px}
}
@media print{
 @page{size:A3 landscape}
 main{width:100%;margin:0}section,header{padding:10px}body,header{background:white;color:var(--ink)}
 header *,header small,.kpis b,.kpis span{color:var(--ink)}
 nav,.tools,.filters{display:none}.scroll{overflow:visible}th,td{padding:4px;font-size:10px}
 tr,.ma-charts{break-inside:avoid}
}
</style>
</head>
<body>
<main>
<header>
 <div class="flex"><small>量化研究　／　25　·　公告日期与股价位置</small>
 <b class="badge">{{ "通过两期验证　" ~ passed|join("、") if passed else "没有候选通过两期验证" }}</b></div>
 <h1>同一类公告，在不同价位交易会怎样？</h1>
 <span>每年分别与均线基线、前高突破比较。盈利户比例、每笔胜率和平均净收益都要严格提高，持平也不通过。</span>
 <div class="kpis">
 {% for key, pair in verdicts.items() %}
  <article><strong>{{ names[key] }}</strong><b>{{ pair|sum(attribute='score') }} / 12</b>
  <div class="wrap"><span>消息成交</span><span>{% for c in pair %}{{ c.year }} 年 {{ c.row.news_fills }} 笔{% if not loop.last %}　·　{% endif %}{% endfor %}</span></div></article>
 {% endfor %}
 </div>
</header>
<nav><a href="#decision">双对照裁决</a><a href="#y2025">2025 年</a><a href="#y2026">2026 年</a>
<a href="#detail">逐笔核查</a><a href="#checks">公告审核</a><a href="#rules">规则与偏差</a>
<a href="summary.csv">汇总 CSV</a><a href="events.csv">公告明细 CSV</a></nav>
<section id="decision">
 <div class="flex"><h2>两期裁决</h2><small>候选减去对应对照，单位为百分点　·　✓ 通过　× 未通过</small></div>
 <div class="scroll" tabindex="0"><table class="matrix">
 <thead><tr><th rowspan="2">候选</th><th rowspan="2">年份</th>
 {% for ref in ('ma_cross','ma_anchor_break') %}<th class="sep" colspan="3">相对{{ names[ref] }}</th>{% endfor %}
 <th class="sep" rowspan="2">当期通过</th></tr><tr>
 {% for ref in ('ma_cross','ma_anchor_break') %}
 <th class="sep">盈利户比例</th><th>每笔胜率</th><th>平均净收益</th>
 {% endfor %}</tr></thead>
 <tbody>
 {% for key,pair in verdicts.items() %}
 {% for c in pair %}
 <tr><td>{{ names[key] }}</td><td class="year">{{ c.year }}</td>
 {% for group in c.versus %}{% for v,ok in group %}
 <td class="{{ 'sep ' if loop.first }}{{ 'pass' if ok else 'fail' }}">{{ '✓' if ok else '×' }}　{{ v|points }}</td>
 {% endfor %}{% endfor %}
 <td class="sep"><span class="pill {{ 'pass' if c.score==6 else 'fail' }}">{{ c.score }} / 6</span></td></tr>
 {% endfor %}{% endfor %}
 </tbody></table></div>
 <p class="note">按未舍入权益、户数和盈利笔数交叉乘积裁决。每笔胜率按盈利平仓数除以全部平仓数计算，含归属股息并扣除双边费用。零利润不算盈利，无平仓不通过。盈利户按期末权益超过 10 万元计数，含持仓市值及应收。未成交账户也计入均值。</p>
 <p class="note-box">消息成交少于 30 笔，或改变交易意图的股票少于 20 只，标记为样本不足。即使某期差值为正，仍可能由个别股票推动。公开日线无法证明发布者的真实动机。</p>
</section>
{% for p in periods %}
{% set i=loop.index0 %}{% set s=p.summary[0] %}
<div id="y{{ p.year }}" class="period">
<h2>{{ p.year }} 年　{{ '原成功子池' if p.year == 2025 else '沪深 300 可比池' }}</h2>
<section class="news" data-year="{{ p.year }}">
 <div class="flex"><h2>公告如何影响交易</h2><small>点击策略或位置可查看当期公告，点击消息成交数可核查订单。</small></div>
 <div class="scroll"><table>
 <thead><tr><th>候选</th><th>公告记录</th><th>公告覆盖股数</th><th>位置分布</th><th>改变意图次数</th><th>受影响股数</th><th>消息成交</th><th>样本量</th></tr></thead>
 <tbody>{% for key in candidates %}{% set c=verdicts[key][i] %}{% set r=c.row %}
 <tr><td><button class="link" data-events="{{ key }}">{{ names[key] }} ↗</button></td>
 <td>{{ c.notices }}</td><td>{{ c.stocks }}</td>
 <td>{% for z,n in c.zones %}<button class="link zone" data-events="{{ key }}" data-zone="{{ z }}">{{ z or '未分类' }} {{ n }}</button>{% endfor %}</td>
 <td>{{ r.news_signals }}</td><td>{{ r.news_stocks }}</td>
 <td><button class="link" data-fills="{{ key }}">{{ r.news_fills }} ↗</button></td>
 <td><span class="pill {{ 'fail' if c.small else 'pass' }}">{{ '样本不足' if c.small else '达到数量门槛' }}</span></td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">受影响股数按消息新增买卖或拦截买入的股票去重。公告记录包含未改变意图的事件。同一开盘前的多条公告可能只对应一笔订单。消息成交仅计消息改变意图后实际成交的买卖。拦截与拒单各自单列。</p>
</section>
<section>
 <div class="flex"><h2>按消息发生时的价位核对账户</h2><a href="impact.csv">分组明细 CSV</a></div>
 <div class="scroll"><table>
 <thead><tr><th>策略</th><th>改变交易的价位</th><th>改变意图次数</th><th>受影响账户</th><th>期末更好</th><th>更差</th><th>持平</th><th>期末权益差额合计（元）</th></tr></thead>
 <tbody>{% for g in p.impact %}
 <tr><td>{{ names[g.strategy] }}</td><td>{{ g.zone }}</td><td>{{ g.decisions }}</td><td>{{ g.stocks }}</td>
 <td>{{ g.better }}</td><td>{{ g.worse }}</td><td>{{ g.same }}</td><td>{{ g.equity_delta|money }}</td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note">与同股前高突破账户比较，含后续买卖及期末仓位。每户只计一次。两种价位均改变过意图的单列，未干预账户差额均为零。此表解释历史差异，无法证明披露方动机。</p>
</section>
<section>
 <div class="flex"><h2>收益与风险</h2><small>{{ p.nav[0].trade_date }} 至 {{ p.nav[-1].trade_date }}　·　{{ p.nav|length }} 个交易日　·　每组 {{ s.success }} 只</small></div>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>策略</th><th>平仓胜率</th><th>盈利 / 平仓</th><th>平均净收益</th><th>盈利户比例</th><th>盈利户</th><th>收益中位数</th><th>回撤中位数</th><th>成交笔数</th><th>总费用（元）</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr class="{{ 'ref' if r.strategy=='ma_anchor_break' else '' }}"><td>{{ names[r.strategy] }}</td>
 <td><b>{{ r.win_rate|pct }}</b></td><td>{{ r.closed_trade_wins }} / {{ r.closed_trade_count }}</td>
 <td>{{ r.mean_net_return|pct(true) }}</td><td>{{ r.profitable_ratio|pct }}</td><td>{{ r.profitable_count }} / {{ r.success }}</td>
 <td>{{ r.median_net_return|pct(true) }}</td><td>{{ r.median_max_drawdown|pct }}</td><td>{{ r.trade_count }}</td>
 <td>{{ "{:,.2f}".format(r.total_fees|dec) }}</td></tr>{% endfor %}</tbody>
 </table></div>
 <details><summary>查看盈利与亏损分布</summary>
 <div class="scroll payoff" tabindex="0"><table>
 <thead><tr><th>策略</th><th>平均每笔盈利（元）</th><th>平均每笔亏损（元）</th><th>盈亏比</th><th>利润因子</th><th>每笔平均损益（元）</th><th>平仓总损益（元）</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr class="{{ 'ref' if r.strategy=='ma_anchor_break' else '' }}"><td>{{ names[r.strategy] }}</td>
 {% for k in ('avg_win','avg_loss','payoff_ratio','profit_factor','pnl_per_close','closed_pnl') %}
 {% set value = r.get(k) %}
 <td>{% if value is none %}—{% elif k in ('payoff_ratio','profit_factor') %}{{ '{:.3f}'.format(value|dec) }}{% else %}{{ value|money }}{% endif %}</td>
 {% endfor %}</tr>
 {% endfor %}</tbody></table></div>
 <p class="note">盈亏比为平均盈利除以平均亏损的绝对值，利润因子为总盈利除以总亏损的绝对值。每笔平均损益按已实现净损益除以全部平仓笔数计算。未平仓浮盈亏不参与此表。</p></details>
 <p class="note-box">{% if p.year == 2025 %}原池 1,000 只，成功 351 只、跳过 647 只、失败 2 只。本期只复跑成功账户。股票池取自 2026-12-11，存在前视和幸存者偏差。{% else %}按 2025 年末沪深 300 成分，54 只非主板和 1 只退市跳过，3 只因缺少公司行为明细失败。区间已经多次观察，时间外复核不能视为盲测。{% endif %}</p>
</section>
{{ charts[i]|safe }}
<section>
 <div class="flex"><h2>样本与交易核对</h2><small>每组 {{ s.pool_total }} 只 = {{ s.success }} 成功 + {{ s.skipped }} 跳过 + {{ s.failed }} 失败　·　待处理 {{ s.pending }}　运行中 {{ s.running }}</small></div>
 <div class="scroll"><table><thead><tr><th>策略</th><th>零成交户</th><th>买入信号</th><th>买成</th><th>卖出信号</th><th>卖成</th><th>拒单尝试</th><th>持仓占用</th><th>拦截</th><th>期末持仓户</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr><td>{{ names[r.strategy] }}</td>
 {% for k in ('zero_trades','buy_signals','buy_count','sell_signals','sell_count','rejection_count','occupied_count','blocked_count','final_positions') %}
 <td>{{ r[k] }}</td>
 {% endfor %}</tr>
 {% endfor %}</tbody></table></div>
 <p class="note">拦截与参照发出买点时的持仓占用均为观察记录，不进入订单数。未到执行日的末日意图单列。卖单受阻可多次尝试，拒单次数不等同于被拒的信号数。</p>
</section>
</div>
{% endfor %}
<section id="detail">
 <div class="flex"><h2>逐笔核查</h2><a id="download" download href="accounts.csv">accounts.csv</a></div>
 <p class="note">点击代码可查同股的全部信号。可按日期、代码、名称、公告标题与编号搜索。无公告依据的普通量价交易单独标明。下载链接对应整张原始表，单位为元、股，比例在网页中换算为百分数。</p>
 <noscript>检索需要浏览器启用 JavaScript。当前仍可查看两期裁决、图表、公告计数及原始 CSV。</noscript>
 <div class="filters">
 <select id="kind" aria-label="明细表"><option value="accounts">逐股账户</option><option value="signals">信号与执行</option><option value="closed">平仓交易</option><option value="events">公告与位置</option></select>
 <select id="year" aria-label="年份"><option value="">两期</option>{% for p in periods %}<option>{{ p.year }}</option>{% endfor %}</select>
 <select id="strategy" aria-label="策略"><option value="">全部策略</option>{% for k,v in names.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
 <select id="status" aria-label="状态或位置"></select>
 <select id="action" aria-label="消息处理方式"></select>
 <label id="hasNews"><input id="newsOnly" type="checkbox">仅看有公告依据的信号</label>
 <input id="search" type="search" placeholder="日期、代码、名称、公告标题、编号" aria-label="筛选明细">
 <button id="reset">重置</button>
 </div>
 <div class="scroll" id="rows" tabindex="0"><table><thead><tr id="columns"></tr></thead><tbody></tbody></table></div>
 <div class="tools"><output id="count"></output><div class="wrap"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div></div>
</section>
<section id="checks">
 <div class="flex"><h2>公告日期与分类核查</h2><div class="wrap">
 <a href="inputs/notices.csv">双源公告清单</a><a href="inputs/audit.csv">数据核查表</a>
 <a href="https://github.com/hxl-make/a-share-quant/issues/25#issuecomment-7658935003">核查证据</a></div></div>
 <p>核查 542 条候选公告标题，纳入 539 条。只检验业绩明示向好、减持计划和首次回购。其他公告未纳入本次实验。</p>
 <div class="scroll"><table><thead><tr><th>年份</th><th>纳入公告</th><th>涉及股票</th><th>非交易日公告</th><th>位置不足</th><th>区间内无下次开盘</th></tr></thead>
 <tbody>{% for r in reviews %}<tr><td>{{ r.year }}</td><td>{{ r.count }}</td><td>{{ r.stock_count }}</td><td>{{ r.holidays }}</td><td>{{ r.unknown }}</td><td>{{ r.no_open }}</td></tr>{% endfor %}</tbody></table></div>
 <p>公告日期为自然日 T，股价位置只看严格早于 T 的最近交易日及其之前数据。最早在严格晚于 T 的第一个交易日开盘尝试交易。周末或节假日的公告不得提前到休市前买卖。</p>
 <p>“对应收盘”是执行日前的最近交易日收盘。周末公告的位置日和对应收盘可能都是周五，但公告只在周末才纳入决策。停牌、涨跌停和区间结束都可能使信号无法成交。</p>
 <p class="note">东财和巨潮编号可在“公告与位置”逐条查看。日期约定无法确定首次公开的分钟与当时所有文字版本。按公告日衡量的前期涨幅也可能包含提前公开后的市场反应。</p>
</section>
<section id="rules">
 <div class="flex"><h2>规则与偏差</h2><a href="https://github.com/hxl-make/a-share-quant/issues/25#issuecomment-7658947216">原始预登记</a></div>
 <ul>
 <li><b>均线基线与前高突破</b>　空仓时买 MA5 上穿 MA20。前高突破增加今收高于此前 20 日最高可比收盘且当日金额高于前 20 日均额的买点，重合只买一次。突破须最近 21 日无停牌和 ST 且价量额及因子有效。原退出为 8% 硬止损优先，其次是新死叉。</li>
 <li><b>价格位置</b>　20 日涨跌幅为负且区间位置不超过 1/3 记低位。涨跌幅为正且位置不低于 2/3 记高位。历史成交金额占比只衡量成交价与当前价格的关系，不能推断股东真实成本。</li>
 <li><b>业绩分位</b>　仅看明确预增、预盈或扭亏的公告。低位允许新增买入，高位持仓则卖出、空仓则拦截买入。没有写明方向的普通业绩预告不能当成利好。</li>
 <li><b>高位减持</b>　股东减持计划或预披露出现在高位时，持仓则卖出、空仓则拦截买入。计划不能等同已经卖出。</li>
 <li><b>低位回购</b>　明确首次回购且处于低位时允许新增买入。回购意向或笼统的进展标题不能证明本次实际出资。</li>
 <li><b>优先级</b>　三组分别在前高突破上增加一条规则，不叠加。原退出信号优先，卖单受阻保留原意图，已有仓位不重复买。位置不足、零振幅或数据无效时不启用消息条件。</li>
 <li><b>统一账本</b>　每期独立起算，不跨期预热。每股 10 万元，每次新开仓预算为信号日权益的 50%，不加仓。买入只试一次，退出受阻跨日重试。沿用停牌与开盘涨跌停拒单、T+1、整手买入、双向 1 tick 不利滑点、成交日费用及分红送转。期末估值不强平。</li>
 <li><b>谨慎解读</b>　每户资金独立，等权净值反映期初等额投入后不再平衡的账户总体表现。同一股票可以反复出现，公告数不等于独立样本数。两期股票池不同，既往研究已多次观察这些行情，不能据此推断实盘收益。</li>
 </ul>
</section>
</main>
<script>
const data={{ records|tojson }}, names={{ names|tojson }};
const $=id=>document.getElementById(id);
const fields={
 code:'股票代码',name:'名称',status:'状态',net_return:'净收益率',delta_return:'相对突破收益差',win_rate:'胜率',closed_trade_wins:'盈利笔数',
 closed_trade_count:'平仓笔数',max_drawdown:'最大回撤',trade_count:'成交笔数',total_fees:'费用合计',final_equity:'期末权益',
 final_shares:'期末持股',buy_signals:'买入信号',blocked_count:'拦截',occupied_count:'持仓占用',
 first_signal:'首次买入信号',first_reason:'首个原因',reason_detail:'资格说明',signal_date:'信号或观察日',side:'方向',trigger:'来源',
 reason:'触发原因',trade_date:'执行日',attempt:'尝试序号',quantity:'股数',raw_open:'开盘价',price:'成交价',fee:'费用',weight:'仓位预算',
 reject_code:'拒单代码',reject_detail:'拒单说明',entry_date:'买入日',exit_date:'卖出日',net_pnl:'净损益',
 entry_cost_total:'入场成本',exit_proceeds_net:'卖出净额',dividend_income:'股息',category:'公告类别',
 action:'处理',notice_date:'公告日期',title:'公告标题',em_id:'东财公告编号',cn_id:'巨潮公告编号',position_date:'位置日',
 r20:'20 日涨跌幅',range20:'区间位置',to_high:'距前高',profit_share:'价下成交占比',zone:'价位',anchor_date:'对应收盘'
};
const terms={success:'成功',failed:'失败',skipped:'跳过',filled:'成交',rejected:'拒单',end:'末日新信号',
 blocked:'拦截',occupied:'持仓占用',BUY:'买入',SELL:'卖出',golden:'仅金叉',extra:'仅突破',both:'同日重合',exit:'退出',news:'公告'};
const kind=$('kind'),year=$('year'),strategy=$('strategy'),status=$('status'),search=$('search');
const action=$('action'),only=$('newsOnly');
const pagesize=20, flags=['status','zone'], rates=['net_return','delta_return','win_rate','max_drawdown','weight','r20','range20','to_high','profit_share'];
const money=['total_fees','final_equity','raw_open','price','fee','net_pnl','entry_cost_total','exit_proceeds_net','dividend_income'];
const long=k=>k.endsWith('reason')||k.endsWith('detail')||['title','em_id','cn_id'].includes(k);
let page,visible;
function decode(k,v){
 if(k.endsWith('reason')&&v!=='')return data.reasons[v];
 return Object.hasOwn(terms,v)?terms[v]:v;
}
function printCell(k,v){
 if(v==='')return k==='notice_date'?'无关联公告':'—';
 if(rates.includes(k))return (+v*100).toFixed(+v&&Math.abs(+v)<.001?4:2)+'%';
 if(money.includes(k))return (+v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4});
 return decode(k,v);
}
function inspect(key,yr='',strat='',flag='',q='',mode=''){
 kind.value=key;year.value=yr;strategy.value=strat;search.value=q;setup(flag,mode);
 $('detail').scrollIntoView();
}
function render(){
 const body=document.querySelector('#rows tbody'), cols=data[kind.value].columns;
 body.replaceChildren();
 for(const [yr,key,...v] of visible.slice(page*pagesize,(page+1)*pagesize)){
  const row=body.insertRow(),td=row.insertCell(),link=document.createElement('button');
  link.className='link';link.textContent=v[0];link.onclick=()=>inspect('signals',yr,'','',v[0]);td.append(link);
  row.insertCell().textContent=v[1];row.insertCell().textContent=yr;row.insertCell().textContent=names[key];
  for(let i=2;i<cols.length;i++){
   const k=cols[i],value=v[i],cell=row.insertCell();
   cell.textContent=printCell(k,value);
   if(k==='em_id'&&kind.value==='signals'&&value){
    const trace=document.createElement('button');
    trace.className='link';trace.textContent=String(value);trace.title='查看原公告与指标';
    trace.onclick=()=>inspect('events',yr,key,'',String(value).match(/AN\d+/)?.[0]||v[0]);
    cell.replaceChildren(trace);
   }
   if(long(k))cell.className='long';
   if(['net_pnl','delta_return','net_return','r20'].includes(k))cell.className=+value>0?'pos':+value<0?'neg':'';
  }
 }
 if(!visible.length){
  const td=body.insertRow().insertCell();td.textContent='没有符合条件的记录';td.className='empty';td.colSpan=cols.length+2;
 }
 $('rows').scrollTo(0,0);
 const pages=Math.ceil(visible.length/pagesize);
 $('count').textContent='共 '+visible.length.toLocaleString('zh-CN')+' 条';
 $('page').textContent=(pages?page+1:0)+' / '+pages;
 $('prev').disabled=!page;$('next').disabled=page+1>=pages;
}
function filter(){
 const {columns,rows}=data[kind.value],id=columns.findIndex(k=>flags.includes(k))+2;
 const q=search.value.trim().toLowerCase(),yr=year.value,key=strategy.value,flag=status.value;
 const actionIdx=columns.indexOf('action')+2,newsIdx=columns.indexOf('notice_date')+2;
 const triggerIdx=columns.indexOf('trigger')+2;
 visible=rows.filter(r=>(!yr||r[0]===yr)&&(!key||r[1]===key)&&(!flag||r[id]===flag)
  &&(!only.checked||r[newsIdx]!=='')
  &&(!action.value||(action.value==='_changed'?r[triggerIdx]==='news':r[actionIdx]===action.value))
  &&(!q||columns.some((k,i)=>decode(k,r[i+2]).toLowerCase().includes(q))));
 page=0;render();
}
function setup(flag='',mode=''){
 const kindName=kind.value,{columns,rows}=data[kindName],idx=columns.findIndex(k=>flags.includes(k));
 $('columns').replaceChildren();
 for(const label of ['股票代码','名称','年份',kindName==='events'?'候选':'策略',...columns.slice(2).map(k=>fields[k])]){
  const th=document.createElement('th');th.textContent=label;$('columns').append(th);
 }
 for(const op of strategy.options)op.disabled=kindName==='events'&&['ma_cross','ma_anchor_break'].includes(op.value);
 if(strategy.selectedOptions[0]?.disabled)strategy.value='';
 status.replaceChildren(new Option(kindName==='events'?'全部位置':'全部状态',''));
 status.hidden=idx<0;
 if(idx>=0)for(const x of new Set(rows.map(r=>r[idx+2])))status.add(new Option(terms[x]||x,x));
 status.value=flag;
 $('hasNews').hidden=kindName!=='signals';only.checked=false;
 const a=columns.indexOf('action');
 action.replaceChildren(new Option('全部处理方式',''));
 action.hidden=a<0;
 if(kindName==='signals')action.add(new Option('公告直接触发','_changed'));
 if(a>=0)for(const x of new Set(rows.map(r=>r[a+2])))if(x)action.add(new Option(x,x));
 action.value=mode;
 const file=(kindName==='closed'?'closed_trades':kindName)+'.csv';
 $('download').href=file;$('download').textContent=file;
 filter();
}
for(const card of document.querySelectorAll('.news')){
 for(const b of card.querySelectorAll('[data-events]')){
  b.onclick=()=>inspect('events',card.dataset.year,b.dataset.events,b.dataset.zone||'');
 }
 for(const b of card.querySelectorAll('[data-fills]')){
  b.onclick=()=>inspect('signals',card.dataset.year,b.dataset.fills,'filled','','_changed');
 }
}
document.addEventListener('select-signals',e=>inspect('signals',e.detail.year,'','',e.detail.day));
$('prev').onclick=()=>{page--;render()};
$('next').onclick=()=>{page++;render()};
$('reset').onclick=()=>{only.checked=false;action.value=status.value=year.value=strategy.value=search.value='';filter()};
kind.onchange=()=>setup();
action.onchange=only.onchange=year.onchange=strategy.onchange=status.onchange=search.oninput=filter;
setup();
</script>
</body>
</html>
"""
