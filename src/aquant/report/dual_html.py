"""离线胜率与收益研究报告。静态展示裁决与曲线，明细可按股票、原因、配对类型查询。"""

from decimal import Decimal

from jinja2 import Environment

from aquant.report.dual_charts import render_charts


REF = "ma_anchor_break"
FIELDS = {
    "accounts": "code name status net_return delta_return win_rate closed_trade_wins closed_trade_count "
                "max_drawdown trade_count total_fees final_equity final_shares buy_signals blocked_count "
                "rebound_count stall_count occupied_count first_signal first_reason reason_detail",
    "signals": "code name signal_date side trigger status reason trade_date attempt quantity raw_open "
               "price fee weight reject_code reject_detail rule_action ma5 ma20 prev_ma5 prev_ma20 "
               "flat_ma5 flat_ma20 prev_amount avg_amount holding_days entry_aligned close_t c1 c2 c3 c4 c5 c20",
    "closed": "code name entry_date exit_date net_pnl net_return quantity entry_cost_total "
              "exit_proceeds_net dividend_income",
    "pairs": "code name category entry_date part ref_state cur_state ref_exit cur_exit ref_pnl cur_pnl "
             "delta_pnl ref_reason cur_reason",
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


def _decision(period, key):
    rows = {r["strategy"]: r for r in period.summary}
    a, b = rows[REF], rows[key]
    n, m = a["closed_trade_count"], b["closed_trade_count"]
    change = b["closed_trade_wins"] * n - a["closed_trade_wins"] * m
    if a["success"] != b["success"] or not a["success"]:
        raise ValueError("胜率比较的可比样本数量不符。")
    size = a["success"]
    change_in_equity = _decimal(b["end_equity"]) - _decimal(a["end_equity"])
    diff = [
        Decimal(change) / (n * m) if n and m else None,
        change_in_equity / (100000 * size),
        Decimal(b["profitable_count"] - a["profitable_count"]) / size,
    ]
    ok = [n > 0 and m > 0 and change > 0, change_in_equity > 0,
          b["profitable_count"] >= a["profitable_count"]]
    groups = [r for r in period.attribution if r["strategy"] == key]
    scale = max((abs(_decimal(r["contribution"])) for r in groups if r["contribution"] is not None), default=0)
    return dict(year=period.year, ref=a, current=b, delta=diff, ok=ok, score=sum(ok),
                rows=groups, scale=scale or 1, gap=change_in_equity)


def render_study(periods, names, passed) -> str:
    env = Environment(autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.policies["json.dumps_kwargs"] = {"ensure_ascii": False, "separators": (",", ":")}
    env.filters.update(pct=_pct, points=_points, money=_money, dec=_decimal)
    candidates = list(names)[2:]
    verdicts = {k: [_decision(period, k) for period in periods] for k in candidates}
    expected = [names[k] for k, two in verdicts.items() if all(r["score"] == 3 for r in two)]
    if sorted(passed) != sorted(expected):
        raise ValueError("报告裁决与事前登记的六项门槛不一致。")
    return env.from_string(_PAGE).render(
        periods=periods, names=names, passed=passed, verdicts=verdicts, candidates=candidates,
        records=_records(periods), charts=[render_charts(p.nav, p.distribution, names) for p in periods],
    )


_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>胜率与平均净收益 · 两期逐股研究</title>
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
.kpis span{font-size:13px}.kpi-grid{display:grid;grid-template-columns:auto 1fr 1fr;gap:3px 8px;margin-top:7px}
.kpi-grid span:not(:nth-child(3n+1)){text-align:right}
.kpi-grid .higher{color:#a5eeeb}.kpi-grid .lower{color:#ffd2b2}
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
.headline{background:#eef5f7;border-radius:9px;padding:11px 16px;font-size:13px;margin:13px 0 6px}
.headline strong{font-size:17px;margin-left:7px}
.meter{display:inline-block;width:125px;height:12px;position:relative;vertical-align:middle;
 background:linear-gradient(90deg,transparent 49.6%,#94a9b8 49.6% 50.4%,transparent 50.4%);margin-right:12px}
.meter i{position:absolute;top:2px;height:8px;border-radius:2px;background:var(--good)}
.meter i.left{background:var(--bad)}
.contrib{display:inline-block;min-width:62px}
tfoot td{background:var(--soft);font-weight:650}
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
[hidden]{display:none!important}
@media(max-width:820px){
 main{width:96%;margin:9px auto}section,header{padding:14px}
 .kpis{display:block;margin-top:12px}.kpis article{margin-top:8px;padding-top:6px}
 .kpis b{font-size:17px}
 th,td{padding:7px 10px}#rows td:first-child,#rows th:first-child{position:static}
 .filters{gap:7px}#rows td.long{min-width:205px}.meter{width:85px}
}
@media print{
 @page{size:A3 landscape}
 main{width:100%;margin:0}section,header{padding:10px}body,header{background:white;color:var(--ink)}
 header *,header small,.kpis b,.kpis span{color:var(--ink)}
 nav,.tools,.filters{display:none}.scroll{overflow:visible}th,td{padding:4px;font-size:10px}
 .attrib[hidden]{display:block!important}tr,.headline,.ma-charts{break-inside:avoid}
}
</style>
</head>
<body>
<main>
<header>
 <div class="flex"><small>量化研究　／　26　·　逐股独立账户</small>
 <b class="badge">{{ "通过两期验证　" ~ passed|join("、") if passed else "三组候选均未通过两期验证" }}</b></div>
 <h1>胜率和平均净收益，能否同时提高？</h1>
 <span>以前高突破为参照。每期胜率与平均净收益均须严格提高，盈利账户比例不得下降。按未舍入的笔数、金额和账户数判定。</span>
 <div class="kpis">
 {% for key, pair in verdicts.items() %}
  <article><strong>{{ names[key] }}</strong><b>{{ pair|sum(attribute='score') }} / 6</b>
  <div class="kpi-grid"><span>差值（百分点）</span><span>胜率</span><span>平均净收益</span>
  {% for c in pair %}<span>{{ c.year }} 年</span>{% for j in (0,1) %}<span class="{{ 'higher' if c.ok[j] else 'lower' }}">{{ c.delta[j]|points }}</span>{% endfor %}{% endfor %}</div></article>
 {% endfor %}
 </div>
</header>
<nav><a href="#decision">两期裁决</a><a href="#y2025">2025 年</a><a href="#attr2025">2025 归因</a>
<a href="#y2026">2026 年</a><a href="#attr2026">2026 归因</a>
<a href="#detail">逐笔核查</a><a href="#rules">规则与偏差</a><a href="summary.csv">汇总 CSV</a>
<a href="attribution.csv">归因 CSV</a></nav>
<section id="decision">
 <div class="flex"><h2>两期裁决</h2><small>三项差值均为相对前高突破的百分点变化　·　✓ 达标　× 未达标</small></div>
 <div class="scroll" tabindex="0"><table class="loose">
 <thead><tr><th>候选</th><th>年份</th><th>盈利笔数 / 平仓</th><th>每笔胜率</th><th>胜率差 &gt; 0</th><th>平均净收益差 &gt; 0</th><th>盈利户占比差 ≥ 0</th><th>当期结果</th></tr></thead>
 <tbody>
 {% for key,pair in verdicts.items() %}
 {% for c in pair %}
 <tr><td>{{ names[key] }}</td><td>{{ c.year }}</td><td>{{ c.current.closed_trade_wins }} / {{ c.current.closed_trade_count }}</td>
 <td><b>{{ c.current.win_rate|pct }}</b></td>
 {% for v in c.delta %}{% set ok=c.ok[loop.index0] %}
 <td class="{{ 'pass' if ok else 'fail' }}">{{ '✓' if ok else '×' }}　{{ v|points }}</td>
 {% endfor %}
 <td><span class="pill {{ 'pass' if c.score==3 else 'fail' }}">{{ c.score }} / 3</span></td></tr>
 {% endfor %}
 {% endfor %}
 </tbody></table></div>
 <p class="note">每笔胜率按盈利平仓数除以全部平仓数计算，含归属股息，扣除双边费用。零利润不算盈利，无平仓不通过。盈利户按期末权益超过 10 万元计数，未平仓按期末市值及应收估值。每户等额起步，持有现金的零成交账户也参与平均。</p>
</section>
{% for p in periods %}
{% set i=loop.index0 %}{% set s=p.summary[0] %}
<div id="y{{ p.year }}" class="period">
<h2>{{ p.year }} 年　{{ '原成功子池' if p.year == 2025 else '沪深 300 可比池' }}</h2>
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
 <h3>每笔赚多少，亏多少</h3>
 <div class="scroll payoff" tabindex="0"><table>
 <thead><tr><th>策略</th><th>平均每笔盈利（元）</th><th>平均每笔亏损（元）</th><th>盈亏比</th><th>利润因子</th><th>每笔平均损益（元）</th><th>平仓总损益（元）</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr class="{{ 'ref' if r.strategy=='ma_anchor_break' else '' }}"><td>{{ names[r.strategy] }}</td>
 {% for k in ('avg_win','avg_loss','payoff_ratio','profit_factor','pnl_per_close','closed_pnl') %}
 {% set value = r.get(k) %}
 <td>{% if value is none %}—{% elif k in ('payoff_ratio','profit_factor') %}{{ '{:.3f}'.format(value|dec) }}{% else %}{{ value|money }}{% endif %}</td>
 {% endfor %}</tr>
 {% endfor %}</tbody></table></div>
 <p class="note">盈亏比为平均盈利除以平均亏损的绝对值，利润因子为总盈利除以总亏损的绝对值。每笔平均损益按已实现净损益除以全部平仓笔数计算。胜率提高时，若其余亏损变大或单笔盈利缩小，净损益仍可能下降。期末未平仓浮盈亏不参与此表。</p>
 <h3>去掉增益最大的两只股票后，差额还剩多少？</h3>
 <p class="note">逐股比较候选与前高突破的期末权益，金额为元。点击股票代码可查看当年各策略的账户。扣除前两只用于检查增益集中度，正式裁决仍用全体账户。</p>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>候选</th><th>较好 / 持平 / 较差（户）</th><th>期末总差额</th><th>第一只</th><th>第二只</th><th>扣除两只后</th></tr></thead>
 <tbody>
 {% for key in candidates %}{% set c=verdicts[key][i] %}{% set r=c.current %}
 <tr><td>{{ names[key] }}</td><td>{{ r.improved }} / {{ r.unchanged }} / {{ r.worsened }}</td>
 <td>{{ c.gap|money }}</td>
 {% for code,delta in [(r.top1_code,r.top1_delta),(r.top2_code,r.top2_delta)] %}
 <td><button class="link" data-stock="{{ code }}" data-year="{{ p.year }}">{{ code }}</button>　{{ delta|money }}</td>
 {% endfor %}
 <td class="{{ 'pos' if r.delta_without_top2>0 else 'neg' if r.delta_without_top2<0 else '' }}"><b>{{ r.delta_without_top2|money }}</b></td></tr>
 {% endfor %}</tbody></table></div>
 <p class="note-box">{% if p.year == 2025 %}原池 1,000 只，成功 351 只、跳过 647 只、失败 2 只。本期只复跑成功账户。股票池取自 2026-12-11，存在前视和幸存者偏差。{% else %}按 2025 年末沪深 300 成分，54 只非主板和 1 只退市跳过，3 只因缺少公司行为明细失败。区间已经多次观察，时间外复核不能视为盲测。{% endif %}</p>
</section>
{{ charts[i]|safe }}
<section id="attr{{ p.year }}" class="attribution" data-year="{{ p.year }}">
 <div class="flex"><h2>胜率与收益的变化来自哪里</h2>
 <label>参照为前高突破　对比
 <select aria-label="{{ p.year }} 年归因候选">{% for key in candidates %}<option value="{{ key }}">{{ names[key] }}</option>{% endfor %}</select></label></div>
 {% for key in candidates %}
 {% set c=verdicts[key][i] %}{% set r=c.current %}
 <div class="attrib" data-key="{{ key }}">
  <div class="headline flex"><b>{{ names[key] }}</b>
   <span>胜率变化<strong>{{ c.delta[0]|points }}</strong> 个百分点</span>
   <span>平仓净损益差<strong>{{ r.delta_closed_pnl|money }}</strong></span>
   <span>剩余差额<strong>{{ r.delta_open_pnl|money }}</strong></span>
   <span>期末权益差<strong>{{ c.gap|money }}</strong> 元</span>
  </div>
  <div class="scroll" tabindex="0">
   <table><thead><tr><th>分类　·　点击查明细</th><th>配对行数</th><th>参照盈利 / 平仓</th><th>候选盈利 / 平仓</th><th>胜率贡献（百分点）</th><th>平仓净损益差（元）</th></tr></thead>
   <tbody>
   {% for g in c.rows %}
    {% set v=g.contribution %}{% set w=(50 * (v|dec|abs) / c.scale) if v else 0 %}
    <tr><td><button class="link" data-cat="{{ g.category }}">{{ g.category }}　↗</button></td>
     <td>{{ g.pairs }}</td><td>{{ g.ref_wins }} / {{ g.ref_closed }}</td><td>{{ g.cur_wins }} / {{ g.cur_closed }}</td>
     <td><span class="meter" aria-hidden="true"><i {% if v and v<0 %}class="left" style="right:50%;{% else %}style="left:50%;{% endif %}width:{{ w }}%"></i></span>
      <strong class="contrib {{ 'pos' if v and v>0 else 'neg' if v and v<0 else '' }}">{{ v|points }}</strong></td>
     <td class="{{ 'pos' if g.delta_pnl>0 else 'neg' if g.delta_pnl<0 else '' }}">{{ g.delta_pnl|money }}</td></tr>
   {% endfor %}
   </tbody>
   <tfoot><tr><td>合计</td><td>{{ c.rows|sum(attribute="pairs") }}</td>
   <td>{{ c.ref.closed_trade_wins }} / {{ c.ref.closed_trade_count }}</td><td>{{ r.closed_trade_wins }} / {{ r.closed_trade_count }}</td>
   <td>{{ c.delta[0]|points }}</td><td>{{ r.delta_closed_pnl|money }}</td></tr></tfoot>
   </table>
  </div>
 </div>
 {% endfor %}
 <p class="note">按股票和实际买入日配对，分批卖出时按退出日期排序后逐笔对齐。至少一方平仓才纳入。“仅参照亏”表示候选当天没买，“候选未平·参照亏”表示候选买了但期末仍持有，不能断定已避开亏损。剩余差额为期末总权益差减去全部平仓损益差。</p>
 <p class="note">每类胜率贡献 =（盈利笔数差 − 前高突破整体胜率 × 平仓笔数差）÷ 候选总平仓数。各项差值均用候选减参照。各类贡献相加为总胜率差，表内显示值有舍入。条长按当组最大绝对贡献缩放。</p>
</section>
<section>
 <div class="flex"><h2>样本与交易核对</h2><small>每组 {{ s.pool_total }} 只 = {{ s.success }} 成功 + {{ s.skipped }} 跳过 + {{ s.failed }} 失败　·　待处理 {{ s.pending }}　运行中 {{ s.running }}</small></div>
 <div class="scroll"><table><thead><tr><th>策略</th><th>零成交户</th><th>买入信号</th><th>买成</th><th>卖出信号</th><th>卖成</th><th>拒单尝试</th><th>持仓占用</th><th>拦截</th><th>回踩买单</th><th>首周退出信号</th><th>期末持仓户</th></tr></thead>
 <tbody>{% for r in p.summary %}
 <tr><td>{{ names[r.strategy] }}</td>
 {% for k in ('zero_trades','buy_signals','buy_count','sell_signals','sell_count','rejection_count','occupied_count','blocked_count','rebound_count','stall_count','final_positions') %}
 <td>{{ r[k] }}</td>
 {% endfor %}</tr>
 {% endfor %}</tbody></table></div>
 <p class="note">拦截与参照发出买点时的持仓占用仅作记录，不进入订单数。回踩买单和首周退出信号已包含在买卖信号中。末日未到执行日的意图保留在明细。卖单受阻可多次尝试，拒单次数不等同于被拒的信号数。</p>
 <details><summary>按入场原因检查成交、拒单与平仓胜率</summary>
 <div class="scroll" tabindex="0"><table>
 <thead><tr><th>策略</th><th>买点</th><th>买单</th><th>成交</th><th>拒单</th><th>期末待执行</th><th>盈利 / 平仓</th><th>胜率</th><th>平仓净额（元）</th></tr></thead>
 <tbody>
 {% for t in p.trigger_summary if t.buy_signals or t.blocked_count or t.occupied_count %}
 <tr><td>{{ names[t.strategy] }}</td>
 <td>{{ {'golden':'仅金叉','extra':'仅突破','both':'同日重合','rebound':'趋势回踩'}[t.trigger] }}</td>
 <td>{{ t.buy_signals }}</td><td>{{ t.buy_count }}</td><td>{{ t.buy_rejected }}</td><td>{{ t.buy_end }}</td>
 <td>{{ t.closed_trade_wins }} / {{ t.closed_trade_count }}</td>
 <td>{{ (t.closed_trade_wins / t.closed_trade_count)|pct if t.closed_trade_count else '—' }}</td>
 <td>{{ t.net_pnl|money }}</td></tr>
 {% endfor %}</tbody></table></div></details>
</section>
</div>
{% endfor %}
<section id="detail">
 <div class="flex"><h2>逐笔核查</h2><a id="download" download href="accounts.csv">accounts.csv</a></div>
 <p class="note">点击代码可查同股的全部信号。在“信号与执行”中可单独筛选拦截、新增买点和退出。价格与均线按信号日对齐，悬停可查未舍入值。下载整表以元、股计，比例在网页中显示为百分数。</p>
 <noscript>检索需要浏览器启用 JavaScript。当前仍可查看两期裁决、图表、全部分类归因及原始 CSV。</noscript>
 <div class="filters">
 <select id="kind" aria-label="明细表"><option value="accounts">逐股账户</option><option value="signals">信号与执行</option><option value="closed">平仓交易</option><option value="pairs">逐笔配对</option></select>
 <select id="year" aria-label="年份"><option value="">两期</option>{% for p in periods %}<option>{{ p.year }}</option>{% endfor %}</select>
 <select id="strategy" aria-label="策略"><option value="">全部策略</option>{% for k,v in names.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
 <select id="status" aria-label="状态或配对类型"></select>
 <select id="action" aria-label="规则动作" hidden><option value="">全部动作</option><option value="roll_block">金叉拦截</option><option value="rebound">趋势回踩</option><option value="stall">首周弱势</option></select>
 <input id="search" type="search" placeholder="日期、股票代码、名称、原因" aria-label="筛选明细">
 <button id="reset">重置</button>
 </div>
 <div class="scroll" id="rows" tabindex="0"><table><thead><tr id="columns"></tr></thead><tbody></tbody></table></div>
 <div class="tools"><output id="count"></output><div class="wrap"><button id="prev">上一页</button><span id="page"></span><button id="next">下一页</button></div></div>
</section>
<section id="rules">
 <div class="flex"><h2>规则与偏差</h2><a href="https://github.com/hxl-make/a-share-quant/issues/26#issuecomment-7659192660">原始预登记</a></div>
 <ul>
 <li><b>均线基线与前高突破</b>　空仓时买 MA5 上穿 MA20。前高突破增加今收高于此前 20 日最高可比收盘且当日金额高于前 20 日均额的买点，重合只买一次。突破须最近 21 日无停牌和 ST 且价量额及因子有效。原退出为 8% 硬止损优先，其次是新死叉。以下三项分别独立应用于前高突破。</li>
 <li><b>金叉增量</b>　仅检查单独触发的金叉。将今日收盘替为同一价格尺度的昨收，若重算后 MA5 仍严格高于 MA20，就取消当日买点。相等时放行，不拦截突破与重合信号。</li>
 <li><b>趋势回踩</b>　空仓、无原买点且满足突破所用的 21 日有效窗口。昨日与今日均为 MA5 高于 MA20，昨收在昨日 MA20 和 MA5 之间（含边界），昨日成交额低于截至昨日的 20 日均额，今收高于今日 MA5 才新增买点。</li>
 <li><b>首周弱势</b>　实际买入日算第 1 日，停牌计日。仅在第 5 个交易日收盘检查，若这五天的最高可比收盘仍未高于实际入场价，且无原退出或待卖出意图，则发清仓信号。次日才尝试成交。</li>
 <li><b>统一账本</b>　每期独立起算，不跨期预热。每股 10 万元，首次预算为信号日权益的 50%，不加仓。收盘决策，下一交易日开盘尝试，买入只试一次。沿用停牌与开盘涨跌停拒单、T+1、整手买入、双向 1 tick 不利滑点、成交日费用及分红送转。期末估值不强平。</li>
 <li><b>谨慎解读</b>　每户资金独立，等权净值反映期初等额投入后不再平衡的账户总体表现。胜率可能因少做交易、改变持有期或留下未平仓交易而变化。配对用于解释样本差异，无法证明因果。两期股票池不同，既往研究已多次观察这些行情，不能据此推断实盘收益。</li>
 </ul>
</section>
</main>
<script>
const data={{ records|tojson }}, names={{ names|tojson }};
const $=id=>document.getElementById(id);
const fields={
 code:'股票代码',name:'名称',status:'状态',net_return:'净收益率',delta_return:'相对突破收益差',win_rate:'胜率',closed_trade_wins:'盈利笔数',
 closed_trade_count:'平仓笔数',max_drawdown:'最大回撤',trade_count:'成交笔数',total_fees:'费用合计',final_equity:'期末权益',
 final_shares:'期末持股',buy_signals:'买入信号',blocked_count:'拦截',rebound_count:'回踩买单',stall_count:'首周退出信号',occupied_count:'持仓占用',
 first_signal:'首次买入信号',first_reason:'首个原因',reason_detail:'资格说明',signal_date:'信号或观察日',side:'方向',trigger:'来源',
 rule_action:'规则动作',ma5:'MA5',ma20:'MA20',prev_ma5:'昨日 MA5',prev_ma20:'昨日 MA20',
 flat_ma5:'假设收平 MA5',flat_ma20:'假设收平 MA20',prev_amount:'昨日成交额',avg_amount:'前 20 日均额',
 close_t:'可比今收',c1:'可比昨收',c2:'2 日前收盘',c3:'3 日前收盘',c4:'4 日前收盘',c5:'5 日前收盘',c20:'20 日前收盘',
 holding_days:'持仓交易日',entry_aligned:'可比入场价',reason:'触发原因',trade_date:'执行日',attempt:'尝试序号',quantity:'股数',raw_open:'开盘价',price:'成交价',fee:'费用',weight:'仓位预算',
 reject_code:'拒单代码',reject_detail:'拒单说明',entry_date:'买入日',exit_date:'卖出日',net_pnl:'净损益',
 entry_cost_total:'入场成本',exit_proceeds_net:'卖出净额',dividend_income:'股息',category:'配对类型',part:'分笔序号',
 ref_state:'参照结果',cur_state:'候选结果',ref_exit:'参照卖出日',cur_exit:'候选卖出日',ref_pnl:'参照损益',cur_pnl:'候选损益',
 delta_pnl:'平仓损益差',ref_reason:'参照原因',cur_reason:'候选原因'
};
const terms={success:'成功',failed:'失败',skipped:'跳过',filled:'成交',rejected:'拒单',end:'末日新信号',
 blocked:'拦截',occupied:'持仓占用',roll_block:'金叉拦截',rebound:'趋势回踩',stall:'首周弱势',BUY:'买入',SELL:'卖出',golden:'仅金叉',extra:'仅突破',both:'同日重合',exit:'退出',
 win:'盈利',loss:'亏损',flat:'持平',open:'买后未平',absent:'当日未买',partial:'另一侧多出平仓'};
const kind=$('kind'),year=$('year'),strategy=$('strategy'),status=$('status'),search=$('search');
const action=$('action');
const pagesize=20, flags=['status','category'], rates=['net_return','delta_return','win_rate','max_drawdown','weight'];
const money=['total_fees','final_equity','raw_open','price','fee','net_pnl','entry_cost_total','exit_proceeds_net','dividend_income','ref_pnl','cur_pnl','delta_pnl'];
const prices=['ma5','ma20','prev_ma5','prev_ma20','flat_ma5','flat_ma20','close_t','c1','c2','c3','c4','c5','c20','entry_aligned'];
const long=k=>k.endsWith('reason')||k.endsWith('detail');
let page,visible;
function decode(k,v){
 if(k.endsWith('reason')&&v!=='')return data.reasons[v];
 return Object.hasOwn(terms,v)?terms[v]:v;
}
function printCell(k,v){
 if(v==='')return '—';
 if(rates.includes(k))return (+v*100).toFixed(+v&&Math.abs(+v)<.001?4:2)+'%';
 if(prices.includes(k))return (+v).toFixed(5);
 if(money.includes(k))return (+v).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4});
 return decode(k,v);
}
function inspect(key,yr='',strat='',flag='',q=''){
 kind.value=key;year.value=yr;strategy.value=strat;search.value=q;setup(flag);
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
   if(long(k))cell.className='long';
   if(prices.includes(k))cell.title=value;
   if(['net_pnl','delta_pnl','delta_return','net_return'].includes(k))cell.className=+value>0?'pos':+value<0?'neg':'';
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
 visible=rows.filter(r=>(!yr||r[0]===yr)&&(!key||r[1]===key)&&(!flag||r[id]===flag)
  &&(!action.value||r[columns.indexOf('rule_action')+2]===action.value)
  &&(!q||columns.some((k,i)=>decode(k,r[i+2]).toLowerCase().includes(q))));
 page=0;render();
}
function setup(flag=''){
 const kindName=kind.value,{columns,rows}=data[kindName],idx=columns.findIndex(k=>flags.includes(k));
 $('columns').replaceChildren();
 for(const label of ['股票代码','名称','年份',kindName==='pairs'?'候选':'策略',...columns.slice(2).map(k=>fields[k])]){
  const th=document.createElement('th');th.textContent=label;$('columns').append(th);
 }
 for(const op of strategy.options)op.disabled=kindName==='pairs'&&['ma_cross','ma_anchor_break'].includes(op.value);
 if(strategy.selectedOptions[0]?.disabled)strategy.value='';
 status.replaceChildren(new Option(kindName==='pairs'?'全部配对类型':'全部状态',''));
 status.hidden=idx<0;
 if(idx>=0)for(const x of new Set(rows.map(r=>r[idx+2])))status.add(new Option(terms[x]||x,x));
 status.value=flag;
 action.hidden=kindName!=='signals';action.value='';
 const file=(kindName==='closed'?'closed_trades':kindName)+'.csv';
 $('download').href=file;$('download').textContent=file;
 filter();
}
for(const el of document.querySelectorAll('.attribution')){
 const select=el.querySelector('select');
 const parts=el.querySelectorAll('.attrib');
 select.onchange=()=>parts.forEach(a=>a.hidden=a.dataset.key!==select.value);
 select.onchange();
 el.querySelectorAll('[data-cat]').forEach(b=>b.onclick=()=>inspect('pairs',el.dataset.year,select.value,b.dataset.cat));
}
for(const b of document.querySelectorAll('button[data-stock]')){
 b.onclick=()=>inspect('accounts',b.dataset.year,'','',b.dataset.stock);
}
document.addEventListener('select-signals',e=>inspect('signals',e.detail.year,'','',e.detail.day));
$('prev').onclick=()=>{page--;render()};
$('next').onclick=()=>{page++;render()};
$('reset').onclick=()=>{action.value=status.value=year.value=strategy.value=search.value='';filter()};
kind.onchange=()=>setup();
action.onchange=year.onchange=strategy.onchange=status.onchange=search.oninput=filter;
setup();
</script>
</body>
</html>
"""
