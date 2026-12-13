"""#41 每组从 10 万元开始，跨年延续账户。仅用冻结 CSV 生成本地可打开的交互报告。"""

import csv
import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

NAMES = {"ma_cross": "均线金叉", "ma_anchor_break": "前高突破", "c_weight": "E 名次预算"}
PERIODS = {"2023": 242, "2024": 242, "2025": 243, "2026": 219}


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _groups(folder):
    records = _read(folder / "summary.csv")
    annual = _read(folder / "annual.csv")
    if (len(records) != len(NAMES) or {r["strategy"] for r in records} != NAMES.keys()
            or len(annual) != len(PERIODS) * len(NAMES)):
        raise ValueError("三组连续账户或年度切片数量不符。")
    data = dict(summary={r["strategy"]: r for r in records}, inputs=[])
    periods = {}
    equity = dict.fromkeys(NAMES, Decimal("100000"))
    symbols = set()
    scans = 0
    for year, days in PERIODS.items():
        inputs = _read(folder / "inputs" / f"{year}.csv")
        if (len(inputs) != 300 or len({r["code"] for r in inputs}) != 300
                or any(r["status"] not in {"success", "skipped", "failed"} for r in inputs)):
            raise ValueError(f"{year} 年成分计数或样本状态不符。")
        data["inputs"].extend(dict(year=year, **r) for r in inputs)
        accepted = {r["code"] for r in inputs if r["status"] == "success"}
        symbols.update(accepted)
        scans += len(accepted) * days
        periods[year] = {r["strategy"]: r for r in annual if r["year"] == year}
        if periods[year].keys() != NAMES.keys():
            raise ValueError(f"{year} 年账户不完整。")
        for name, row in periods[year].items():
            if (int(row["symbols"]) != len(accepted) or int(row["days"]) != days
                    or Decimal(row["initial_cash"]) != equity[name]
                    or Decimal(row["end_equity"]) - equity[name] != Decimal(row["net_pnl"])):
                raise ValueError(f"{year} 年样本数或跨年损益衔接不符。")
            equity[name] = Decimal(row["end_equity"])
    for name, row in data["summary"].items():
        if (row["year"] != "all" or int(row["symbols"]) != len(symbols) or int(row["scanned"]) != scans
                or int(row["days"]) != sum(PERIODS.values()) or Decimal(row["initial_cash"]) != 100000
                or Decimal(row["end_equity"]) != equity[name] or equity[name] - 100000 != Decimal(row["net_pnl"])
                or Decimal(row["closed_pnl"]) + Decimal(row["open_pnl"]) != Decimal(row["net_pnl"])):
            raise ValueError(f"{name} 的全期权益、样本或损益与年度切片不符。")
    return data, periods


def write_html(folder: Path):
    folder = Path(folder)
    data, periods = _groups(folder)
    legacy = _read(folder / "legacy.csv")
    if len(legacy) != 6 or {(r["year"], r["strategy"]) for r in legacy} != {
        (y, k) for y in ("2025", "2026") for k in NAMES
    }:
        raise ValueError("2025、2026 旧口径对照行数或策略不符。")
    # 订单只嵌入页面查询所需列，按成交日费率四舍五入到分后比较佣金下限。
    for kind in ("daily", "holdings", "orders", "dividends", "closed", "monthly", "leaders", "open", "distribution"):
        with (folder / f"{kind}.csv").open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            fields = next(reader)
            if fields[:2] != ["year", "strategy"]:
                raise ValueError(f"{kind} 表头不符合预期。")
            selected = list(range(len(fields)))
            if kind == "orders":
                selected = [i for i in selected if i <= fields.index("slippage")
                            or fields[i] in ("strength", "pool_rank", "pool_size", "up5", "exit_type",
                                             "held_at_signal", "target_weight", "entry_aligned", "peak_close", "low5", "close_t")]
                status, amount = fields.index("status"), fields.index("amount")
            header = [fields[i] for i in selected]
            if kind == "orders":
                header.append("min_extra")
            data[kind] = [header]
            for row in reader:
                if (row[0] not in ({"all"} if kind == "distribution" else PERIODS) or row[1] not in NAMES):
                    raise ValueError(f"{kind} 存在范围外的年份或账户。")
                values = [row[i] for i in selected]
                if kind == "orders":
                    extra = ""
                    if row[status] == "filled":
                        fee = (Decimal(row[amount]) * Decimal("0.0003")).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
                        extra = str(max(0, 5 - fee))
                    values.append(extra)
                data[kind].append(values)
    report = dict(group=data, periods=periods, legacy=legacy, names=NAMES)
    payload = json.dumps(report, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    path = folder / "index.html"
    path.write_text(_HTML.replace("__DATA__", payload), encoding="utf-8", newline="\n")
    return path


_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>2023–2026 · 10 万元跨年连续账户复核</title>
<style>
*{box-sizing:border-box}
:root{--ink:#152f45;--dim:#506879;--rule:#d9e3e8;--aqua:#006c65;--cloud:#eff5f7}
body{margin:0;background:#f1f5f7;color:var(--ink);font:14px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main{width:min(1360px,94%);margin:24px auto 40px}
h1,h2,p,h3{margin:0}h1{font-size:clamp(23px,3.5vw,32px);letter-spacing:-.4px}h2{font-size:18px}h3{font-size:14px}
small,.note,footer{color:var(--dim);font-size:13px}
.flex,header,.tabs,nav{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header,.spread{justify-content:space-between}
#stability{padding:8px 0;font-size:14px}
.stamp{font-size:12px;color:var(--aqua);letter-spacing:1.7px;font-weight:700}
.stamp:before{content:"";display:inline-block;background:var(--aqua);height:9px;width:9px;margin-right:8px}
button,input,select{font:inherit;border:1px solid #c7d6df;padding:6px 12px;border-radius:7px;background:white;color:inherit;max-width:100%}
button,select{cursor:pointer}button:disabled{opacity:.45;cursor:default}
button:hover:not(:disabled){border-color:var(--aqua);color:var(--aqua)}
button[aria-pressed=true],button[aria-pressed=true]:hover{color:white;background:var(--ink);border-color:var(--ink)}
:focus-visible{outline:3px solid #258bd2;outline-offset:2px}
.banner{margin:16px 0 14px;background:#12364c;color:white;padding:16px 22px;border-radius:12px}
.banner strong{font-size:19px;color:#b8f3e2}.banner p{font-size:13px;color:#deedf3}
#coverage{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
#coverage button{font-weight:600;padding:5px 10px;background:var(--cloud)}
#failures{list-style:none;padding:0;overflow-wrap:anywhere}
#failures li{border-left:3px solid #bc5708;margin:5px 0;padding-left:10px}
#focus strong{font-size:16px}
.hero{display:grid;grid-template-columns:minmax(0,1.52fr) minmax(455px,1fr);gap:14px}
article,section{background:#fff;border:1px solid var(--rule);padding:17px 20px;border-radius:12px;min-width:0}
section{margin-top:14px}
#chart{width:100%;height:267px;cursor:crosshair;display:block;touch-action:pan-y}
#chart text{font:12px "Segoe UI",sans-serif;fill:#50687a}
#chart polyline{stroke-linecap:round;stroke-linejoin:round;fill:none;stroke-width:2.2}
#legend{display:flex;justify-content:space-between;gap:4px;flex-wrap:wrap;margin:8px 0}
#legend button{font-size:12px;border:0;padding:2px 5px;background:#fff;text-align:left;font-weight:600}
#legend button span{display:block;font-size:15px;font-weight:650}
#legend button.off{text-decoration:line-through;opacity:.55}
.code:before{content:"";display:inline-block;vertical-align:middle;width:15px;border-top:3px solid;margin-right:6px}
#asof{padding:4px 7px;font-weight:600}
#inspect{background:#e4f5f2;border:none;color:#005d56}
.scroll{overflow:auto;margin:12px 0}
table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:13px}
th,td{padding:8px 9px;border-bottom:1px solid #e7edef;text-align:right}
th{font-weight:600;background:var(--cloud);color:#415971}
td:first-child,th:first-child{text-align:left}tbody tr:hover{background:#f4f9fb}tr:last-child td{border-bottom:0}
#checks th,#checks td{padding:6px 5px}
#checks td:nth-child(2),#metrics td:nth-child(2),#costs td:nth-child(4){font-weight:650}
section:not(#records) tr>*:first-child{position:sticky;left:0;background:white;z-index:1}
section:not(#records) tr>th:first-child{background:var(--cloud)}
#flow button,#byExit button,#tails button,#bridge button,#payoff button{font-weight:600;padding:3px 8px;color:var(--aqua)}
#payoff td:nth-child(5),#bridge td:nth-child(6),#tails td:nth-child(3){font-weight:650}
#drawdownAlert{padding:9px 14px;border-left:3px solid var(--aqua);background:#e1f4f1;margin:14px 0}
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
.banner #totals{width:100%}#legend button{font-size:11px}th,td{padding:6px 7px}.note{font-size:12px}}
#switcher{padding:9px 0;position:sticky;top:0;z-index:4;background:#f1f5f7}
#sampleType{margin:0 2px 7px;display:block}
#switcher button{font-weight:600}
#switcher .tabs{gap:6px}
#switcher a{font-size:13px}
#verdict{font-size:13px;color:#c6e8f4}
#totals{display:grid;grid-template-columns:repeat(3,1fr);width:min(650px,100%);gap:10px}
#totals div{border-left:1px solid #476379;padding-left:16px}
#totals strong{display:block;font-size:22px;line-height:1.25;color:#fff}
#totals .peak{color:#94f6d8}
#totals span{font-size:13px;color:#e3f3fe}
#annual,#aggregate,#outcome,#legacy,#coverageTable{font-variant-numeric:tabular-nums}
#annual td,#annual th{padding:5px}
#annual button,#outcome button,#coverageTable button,#legacy button{padding:2px 8px;font-size:13px;font-weight:600}
#annual .selected td:first-child button{background:#173850;color:#fff;border-color:#173850}
#annual .selected td{border-bottom:1px solid #476379}
#aggregate td:nth-child(3),#outcome td:nth-child(3),#legacy td:nth-child(6){font-weight:700}
#outcome tr.tier>*{border-top:2px solid #c9d8df}
#outcome tbody tr:hover td{background-color:#edf6f8}
#insights p{background:var(--cloud)}
#insights .note{font-size:13px}
#comparison .scroll,#combined .scroll{margin-bottom:7px}
#comparison h2,#combined h2{font-size:19px}
#chartCard,#records,section{scroll-margin-top:70px}
.panel-year{font-weight:700;color:#00645d}
#leaderboard .note{margin-top:7px}
#leaderboard .scroll{margin:6px 0}
#records h2{display:flex;align-items:center;gap:10px}
#annual td:first-child,#annual th:first-child{position:sticky;left:0;background:#fff}
#annual th:first-child{background:var(--cloud)}
#annual .code:before{width:11px}
#chartCard h2{font-size:18px}
#drawdownAlert{margin-bottom:0}
#aggregate td,#outcome td,#coverageTable td,#legacy td{padding:6px 9px}
#switcher .tabs button[aria-pressed=true]{background:#12364c}
@media(max-width:950px){#totals div:first-child{padding-left:0;border-left:0}#totals{margin-top:4px}}
@media(max-width:640px){#switcher .tabs{gap:4px}#switcher button{padding:5px 8px;font-size:13px}
#totals{gap:4px}#totals div{padding-left:8px}#totals strong{font-size:17px}#totals span{font-size:12px}
#switcher span,#switcher a{display:none}#switcher{justify-content:center}
#chartCard,#records,section{scroll-margin-top:55px}#annual .code:before{display:none}}
#returns button{border:0;font-size:12px;padding:6px 8px;font-weight:600}#returns td{padding:3px 4px}
#returns button:hover{box-shadow:inset 0 0 0 1px var(--aqua)}
#friction button,#rollover button,#segments button{font-weight:600;padding:2px 8px;color:var(--aqua)}
#base{margin-top:7px}#concentration{margin:8px 0;padding:8px 12px;border-left:3px solid #bd6a18;background:#fffaee}#segments tr.tier>*{border-top:2px solid #c9d8df}
#segments th,#segments td{padding:5px 7px}
@media(max-width:640px){#switcher .tabs{flex-wrap:nowrap;gap:3px}#switcher button{font-size:12px;padding:5px 6px}}
</style>
</head>
<body>
<main>
<div id="heading">
<header>
 <div><div class="stamp">A 股策略研究　/　实验 41　·　2023–2026</div>
 <h1>10 万元跨年回测 · 三策略对比</h1>
 <p class="note">2023-01-03 至 2026-11-30　·　946 个交易日　·　每组只投入一次，跨年续持</p></div>
 <div class="tabs"><a href="#combined">全期表现</a><a href="#friction">小资金约束</a><a href="#comparison">分年表现</a><a href="#prior">旧口径</a><a href="#sample">样本覆盖</a><a href="#records">逐笔复核</a></div>
</header>
<div class="banner flex spread">
 <div><strong>全期累计净收益</strong><p id="verdict">含持仓市值与应收股息，已扣费用及滑点</p></div>
 <div id="totals"></div>
</div>
</div>
<div id="switcher" class="flex spread">
 <div class="tabs" role="group" aria-label="切换净值与年度明细">
  <button data-year="all">全期</button><button data-year="2023">2023</button><button data-year="2024">2024</button>
  <button data-year="2025">2025</button><button data-year="2026">2026 · 1–11 月</button>
  <span class="note" id="shortPeriod"></span>
 </div>
 <div class="tabs"><a href="#chartCard">净值图</a><a href="#rollover">跨年处理</a><a href="#costs">成本拆解</a><a href="#records">交易明细</a></div>
</div>
<div id="overview">
<div class="hero">
 <article id="chartCard">
  <div class="flex spread"><h2><span class="panel-year"></span>　组合净值</h2><small id="period"></small></div>
  <div id="legend"></div>
  <svg id="chart" role="slider" aria-label="按交易日查看组合净值" aria-valuemin="0" tabindex="0"></svg>
  <div class="flex spread"><select id="asof" aria-label="选择交易日"></select><small>点击图例显隐，点击曲线锁定日期</small><button id="leadersOnDay">当日前五 →</button><button id="inspect">当日持仓 →</button></div>
  <p id="base" class="note"></p>
 </article>
 <article id="leaderboard">
  <div class="flex spread"><h2>各年净收益</h2><small id="pool"></small></div>
  <div class="scroll"><table id="annual"></table></div>
  <div class="flex spread"><h3><span class="panel-year"></span>　风险与交易</h3><small>按平仓笔数计算胜率</small></div>
  <div class="scroll"><table id="checks"></table></div>
 </article>
</div>
<div id="drawdownAlert" role="status"></div>
</div>
<section id="combined">
 <div class="flex spread"><h2>全期表现 · 10 万元连续账户</h2><a href="summary.csv" download>全期汇总 CSV</a></div>
 <div class="scroll"><table id="aggregate"></table></div>
 <p class="note">三组各自从空仓开始，只在首日投入 10 万元。全期收益率按期末权益除以 10 万元再减一，等于各年净值增长倍数连乘后减一。回撤从连续账户的历史最高权益计算，跨年保留前高。2026 年只统计至 11 月末，未折算全年。</p>
 <div id="insights" class="steps"></div>
 <p id="stability"></p><p id="concentration"></p>
 <p class="note">稳定性分项比较盈利年数、最差年度净收益、全期最大回撤与四段收益的总体标准差。爆发力看最佳年度。四段长短不同，属于同一账户的连续历史。</p>
</section>
<section id="friction">
 <div class="flex spread"><h2>10 万元账户的整手限制和最低佣金</h2><a href="trades.csv" download>逐笔成交 CSV</a></div>
 <div class="scroll"><table id="minimum"></table></div>
 <p id="impact"></p>
 <p class="note">买入至少 100 股。预算不足一手，或可用现金无法覆盖一手含费支出，均计为不足一手。满仓挤出另计。佣金按成交金额的 0.03% 四舍五入到分，低于 5 元按 5 元收取。补差已计入佣金，按每笔实际收取与比例计费之差求和。可点击笔数复核。</p>
</section>
<section id="rollover">
 <div class="flex spread"><h2>跨年时，哪些持仓延续了下来？</h2><a href="holdings.csv" download>每日持仓 CSV</a></div>
 <div class="scroll"><table id="carry"></table></div>
 <p class="note">年末按下一年可用池区分留池和离池。跨年买单按年末信号统计，包含下一交易日未成交的订单。调出持仓于年末收盘排卖，下一交易日开盘尝试成交。原退出信号优先，卖出受阻则保留信号重试。调出数量与按调仓原因成交的笔数可能不同。点击年末持仓数查看当日清单。</p>
 <p class="note">保留现金、持仓、持有日数、成本和应收股息。留池股票的跨年订单照常执行，离池股票最后一天不再排新买单。新调入股票以此前 20 个交易日预热，最早在入池首日收盘发信号。年内使用固定名单。</p>
</section>
<section id="comparison">
 <div class="flex spread"><h2>年度表现 · 连续账户的四段历史</h2><a href="annual.csv" download>分年汇总 CSV</a></div>
 <p class="note">年初权益承接上年末，年度净收益为当年权益变动除以年初权益。年内回撤单独从年初权益起算。点击年份查看曲线，粗体为同年最高净收益。星号表示只计 1–11 月。</p>
 <div class="scroll"><table id="outcome"></table></div>
 <div class="scroll"><table id="segments"></table></div>
 <p class="note">胜率、盈亏比和平均持有日按卖出年份统计，跨年平仓计入整笔盈亏及完整持有期。换手为单边倍数，空仓占比按收盘无持股的交易日计算。金额单位均为元。各年期末未平仓继续计价。</p>
</section>
<section id="prior">
 <div class="flex spread"><h2>旧口径对照，仅供追溯</h2><a href="legacy.csv" download>旧口径 CSV</a></div>
 <div class="scroll"><table id="legacy"></table></div>
 <p class="note">旧表来自 #21 和 #37，各年以 100 万元重新空仓启动，未预热。这里保留原数供追溯。2025 年由事后选定的 351 只换为 2024 年末时点池。2026 年沿用 2025 年末名单，按公告补齐云南白药、华电新能、海天味业的派息，合格数从 242 增至 245。起始资金、跨年仓位、预热和样本变化同时影响收益，无法把差异单独归因于某一项。旧账户未纳入连续账本。</p>
</section>
<section id="sample">
 <div class="flex spread"><h2>成分、预热与样本性质</h2><small>上年末静态名单，年内不换样</small></div>
 <div class="scroll"><table id="coverageTable"></table></div>
 <p class="note">2023 年使用重建名单。BaoStock 查询 2022 年末只返回 8 月 1 日旧表，按中证指数调样公告（页面 14497）修正 12 月 12 日生效的调样（调出、调入各 15 只），重建结果与两只沪深 300 ETF 年报的指数投资股票清单一致。基金持仓只用来交叉检查，重建结果仍有资料差异风险。其余年份取自 BaoStock 的上年末成分。仅主板股票进入资格核查，点击表中计数可查缺项原因。</p>
 <p class="note" id="quality"></p><ul id="failures" class="note"></ul>
 <p class="note">成分表与日线行情分别核验。取数受限时使用历史存档和其他免费来源，资料完整性、停牌标记及公司行为覆盖会影响可比范围。具体来源和异常处理参见随附说明及逐只样本清单。</p>
 <p class="note">2023 年为本轮全新样本，2024 年未参与策略设计，但已在 #39 观察过前高突破和名次预算。2024 年补齐三只股票的分红资料后，合格股由 247 增至 250。2025、2026 年均曾用于策略研究，变更池或增加预热不能消除同样本过拟合风险。</p>
</section>
<section id="decision">
 <div class="flex spread"><h2>三套冻结规则</h2><small>不调整策略参数，年度换池只处理资格变化</small></div>
 <div class="steps">
  <p><b>均线金叉</b><br>MA5 上穿 MA20 发买单。最多持有 10 只，每只预算 10%，按成交额优先。收盘触及 8% 止损或出现死叉时发卖单。</p>
  <p><b>前高突破</b><br>沿用均线金叉，另加收盘突破此前 20 日最高收盘且成交额高于此前 20 日均额的买点。持仓上限、预算及退出与金叉相同。</p>
  <p><b>E 名次预算</b><br>涨幅前五中选昨日跌至少 3%、今收高于前天收盘且成交额高于昨日的反攻股。最多 5 只，按全池原名次分配 24%、22%、20%、18%、16%。</p>
 </div>
 <p class="note">均线金叉更依赖交叉后趋势持续，震荡时容易反复交易。前高突破需要放量创新高后继续上涨，假突破会带来额外换手。E 依赖急跌后放量收复失地并继续上涨。E 从买入日收盘起，收盘未高于可比买价，或严格低于此前五日最低可比收盘，即发清仓单。</p>
</section>
<section id="effects">
 <div class="flex spread"><h2>E 各名次的成交与盈亏</h2><small>以下汇总均取全期，点击数字进入明细</small></div>
 <div class="steps" id="focus"></div>
 <div class="scroll"><table id="weights"></table></div>
 <p class="note">首仓成交额不含费用，按全期累计。净利按实际平仓归属，未平部分在下表另列。金额为元。各档受现金、整手限制和再投资影响。点击平仓笔数查看明细。</p>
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
 <p class="note">先排全池，再判断形态和持仓。已持有、条件不符、拒单或满仓都不递补第六名。点击表内数字查看明细。</p>
 <div class="scroll"><table id="flow"></table></div>
 <p class="note">形态通过数包含已持有的股票。若年末即将离池，即使通过且未持有，也不再排新买单。排队数包含期末新单。全池强度相同时先取当日成交额大的股票，再按代码升序排列。<a href="leaders.csv" download>前五判定 CSV</a></p>
</section>
<section id="metrics">
 <div class="flex spread"><h2>持仓节奏与交易结果</h2><a href="summary.csv" download>汇总 CSV</a></div>
 <div class="scroll"><table id="pace"></table></div>
 <div class="scroll"><table id="risk"></table></div>
 <div class="scroll"><table id="idle"></table></div>
 <p class="note">空仓指当日收盘无持股。分母为全期 946 个交易日，不含预热。另列至少一只股票满足 21 日有效窗口的交易日，三个账户使用相同的有效日。</p>
 <p class="note">持有日数按实际卖出与买入之间经过的交易日计算，隔日卖出计 1 日。停牌、跌停或股份尚未解锁都可能延长持有。换手倍数按买卖成交总额的一半除以日均收盘权益。单笔极值按金额和收益率分别统计。</p>
</section>
<section id="costs">
 <div class="flex spread"><h2>组合毛收益与成本</h2><small>全期成交路径固定　·　单位为元</small></div>
 <div class="scroll"><table id="cost"></table></div>
 <div class="scroll"><table id="fee"></table></div>
 <p class="note">毛损益按实际净损益加回全部显性费用和成交滑点计算，包含未平仓买入已付成本。费用为佣金、过户费和印花税之和，总成本还含滑点。毛损益非正时占毛利的比例不适用，用横线表示。冻结账本按成交日计算佣金（0.03%，每笔至少 5 元）、过户费（双向 0.001%）和卖方印花税（2023 年 8 月 28 日前为 0.1%，此后为 0.05%）。</p>
</section>
<section id="exits">
 <div class="flex spread"><h2>发出卖单后，实际赚了多少</h2><a href="closed.csv" download>平仓 CSV</a></div>
 <p class="note">点击分类中的数字查看对应平仓。每格为盈利笔数 / 平仓笔数，下方是这类交易合计净损益（元）。退出类型只表示收盘时发单的原因，下一次开盘可能跳空，卖单也可能被拒。</p>
 <div class="scroll"><table id="byExit"></table></div>
 <p id="delays" class="note"></p>
</section>
<section id="months">
 <div class="flex spread"><h2>月度净收益</h2><a href="monthly.csv" download>月度收益与买入只数 CSV</a></div>
 <p class="note">点击任一月份的收益率，查看当月账户。颜色越深表示收益率绝对值越高。最后一年尚无 12 月数据。</p>
 <div class="scroll"><table id="returns"></table></div>
</section>
<section id="audit">
 <div class="flex spread"><h2>全期订单核对</h2><small id="samples"></small></div>
 <div class="scroll"><table id="auditTable"></table></div>
 <p class="note">扫描量按各年实际纳入股票数乘当年交易日数加总，含已持仓股票。买入差额为买入信号减成交、满仓挤出、拒单和末日新单。首仓差额为买成减平仓笔数和期末持仓数。卖出拒单按尝试次数统计，待卖占用名额直到归零。</p>
</section>
<section id="records">
 <div class="flex spread"><h2><span id="detail-period"></span>　逐笔与逐日复核</h2><a href="orders.csv" download>全部订单及指标 CSV</a></div>
 <p id="hint" class="note"></p>
 <nav aria-label="数据表"></nav>
 <div class="flex" id="tools">
  <select id="detail-year" aria-label="明细年份"><option value="all">全期</option></select>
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
 <b>样本边界</b>　2023 至 2026 年股票池和样本性质各异，最后一年缺少 12 月。名单按期初冻结，不能代表年中调入调出后的指数。按全期退市与数据完整性筛选会引入事后选择偏差，缺失股票也可能改变前五名排序。日线无法还原竞价排队、盘口深度和实际冲击成本。四个历史期间不足以证明未来能稳定获利。
 <details><summary>买入、退出及执行细节</summary>
 <p>前高组在五日均线上穿二十日均线时买入，也允许收盘突破此前 20 日最高收盘且成交额高于此前 20 日均额时买入，按成交额降序排队。反攻组先按全池当日涨幅取前五，再要求昨日跌至少 3%、今日收盘严格高过前天且成交额比昨天大。涨幅相同先取成交额大者，再按代码升序。</p>
 <p>前高补充买点及反攻组需要连续 21 个交易日有效窗口，含今日。E 依次检查收盘不高于可比首仓价、严格低于此前五日最低可比收盘，后者允许用到买入前的价格。可比买价按已知因子对齐，含滑点，不含费用。</p>
 <p>各策略仅首次开仓前注入 10 万元。收盘发单，次日开盘先卖再买，买入按 100 股整手，T+1 可卖。双边各 1 tick 不利滑点并受价格边界约束。买单只尝试一次，卖出受阻沿用原信号重试。期末不强平。收盘触发退出不保证下一次开盘的成交价格。</p>
 <p>预算约束成交本金，总支出不得超过现金。订单、持仓和当日有效池以实际可用数据为准。</p>
 </details>
</footer>
<noscript>启用浏览器 JavaScript 后可查看交互图表，或查看同目录中的 CSV。</noscript>
</main>
<script>
'use strict';
const {group,periods,legacy,names}=__DATA__;
const $=id=>document.getElementById(id),keys=Object.keys(names),years=Object.keys(periods);
const colors=['#24699b','#b45413','#7044b4'];
const num=(v,n=2)=>Number(v).toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n});
const count=v=>num(v,0),pct=v=>num(v*100)+'%',signed=v=>(v>0?'+':'')+num(v);
const fmt=(f,v)=>(v===''||v===undefined)?'—':f(v);
const label=k=>'<b class="code" style="color:'+colors[keys.indexOf(k)]+'">'+names[k]+'</b>';
const ranked=['c_weight'];
const summaries=group.summary,totals=Object.values(summaries);
for(const k of ['daily','orders','holdings','dividends','closed','monthly','leaders','open','distribution']){
  const [fields,...rows]=group[k];
  group[k]=rows.map(r=>Object.fromEntries(fields.map((s,i)=>[s,r[i]])));
}
const cross=r=>r.entry_date.slice(0,4)!==r.exit_date.slice(0,4);
const periodsLabel=y=>y==='all'?'全期':y+' 年'+(y==='2026'?' 1–11 月':'');
const matchesYear=(r,yr)=>yr==='all'||r.year===yr;
const warm={2023:'2022-12-05',2024:'2023-12-04',2025:'2024-12-04',2026:'2025-12-04'};
const source={2023:'2022-12-12 重建',2024:'2023-12-25',2025:'2024-12-30',2026:'2025-12-29'};
const scope={2023:'全新样本',2024:'未参与设计，已观察',2025:'曾用于设计，已换池',2026:'曾用于设计，非全年'};
let year;
const cents=value=>Math.round(Number(value)*100);
const rate=v=>(v>0?'+':'')+pct(v);
const bands={lt_m10:'低于 −10%',m10_m5:'[−10%, −5%)',m5_m3:'[−5%, −3%)',m3_zero:'[−3%, 0)',flat:'持平',
  zero_3:'(0, 3%)',p3_5:'[3%, 5%)',p5_10:'[5%, 10%)',ge10:'不低于 10%'};
const reasons={stop:'止损',dead:'死叉',scratch:'未高于首仓价',floor:'跌破五日低点',rebalance:'换池卖出'};
function exitReason(r){
  if(r.exit_type)return r.exit_type;
  const text=r.exit_reason||r.reason||'';
  if(text.includes('止损'))return 'stop';
  if(text.includes('下穿'))return 'dead';
  return '';
}
function table(id,columns,rows){
  $(id).innerHTML='<thead><tr>'+columns.map(c=>'<th>'+c+'</th>').join('')+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
}
function tr(values,cls=''){
  return '<tr class="'+cls+'">'+values.map(c=>'<td>'+c+'</td>').join('')+'</tr>';
}
function tint(x,emphasis){
  const fill=+x>0?'0,143,117':+x<0?'189,75,21':'97,126,144';
  return '<span style="border-radius:4px;padding:3px 6px;font-weight:'+(emphasis?'700':'400')+
    ';background:rgba('+fill+','+Math.min(.28,.04+Math.abs(+x)*.55)+')">'+rate(x)+'</span>';
}
function jumpYear(y){
  return '<button data-jump="'+y+'">'+y+(y==='2026'?' *':'')+'</button>';
}
const titles=arr=>arr.map(k=>names[k]).join('、');
const best=(rows,f,fn=Math.max)=>{
  const value=fn(...rows.map(f));
  return [titles(rows.filter(r=>f(r)===value).map(r=>r.strategy)),value];
};
function audit(k,tab,filter,value,y='all'){
  return '<button data-account="'+k+'" data-sheet="'+tab+'" data-category="'+filter+'" data-range="'+y+'">'+count(value)+'</button>';
}
function drawOverview(){
  const [lead,peak]=best(totals,r=>+r.net_return);
  $('totals').innerHTML=keys.map(k=>{
    const r=summaries[k];
    return '<div><span>'+names[k]+'</span><strong class="'+(+r.net_return===peak?'peak':'')+'">'+
      rate(r.net_return)+'</strong><span>期末 '+num(r.end_equity)+' 元</span></div>';
  }).join('');
  const rows=[],annual=[],cohorts=[],segments=[],carry=[];
  const sample=(y,status)=>group.inputs.filter(r=>r.year===y&&r.status===status);
  for(const y of years){
    $('detail-year').add(new Option(periodsLabel(y),y));
    const s=periods[y],top=Math.max(...keys.map(k=>+s[k].net_return));
    annual.push(tr([jumpYear(y),...keys.map(k=>tint(s[k].net_return,+s[k].net_return===top))]));
    const days=group.daily.filter(r=>r.year===y&&r.strategy===keys[0]);
    const last=days.at(-1).date;
    const next=new Set(sample(String(+y+1),'success').map(r=>r.code));
    keys.forEach((k,i)=>{
      const r=s[k];
      rows.push(tr([jumpYear(y),label(k),tint(r.net_return,+r.net_return===top),pct(r.max_drawdown),
        fmt(pct,r.win_rate),fmt(num,r.payoff),fmt(num,r.avg_hold),num(r.turnover),num(r.costs),pct(r.empty_ratio),
        num(r.initial_cash),signed(r.net_pnl),num(r.end_equity)],i?'':'tier'));
      segments.push(tr([jumpYear(y),label(k),count(r.trades),audit(k,'rejected','lot',r.lot_rejections,y),
        audit(k,'trades','minimum',r.min_commissions,y),num(r.min_extra),count(r.closed),
        audit(k,'closed','cross',r.cross_year,y),audit(k,'trades','rebalance',r.forced_sells,y)],i?'':'tier'));
      if(y===years.at(-1))return;
      const end=group.daily.find(d=>d.strategy===k&&d.date===last);
      const held=group.holdings.filter(d=>d.strategy===k&&d.date===last);
      const kept=held.filter(d=>next.has(d.symbol)).length;
      const queued=group.orders.filter(d=>d.strategy===k&&d.signal_date===last&&d.side==='BUY').length;
      carry.push(tr([last,label(k),num(end.equity),num(end.cash),num(end.market_value),num(end.receivable),
        '<button data-positions="'+last+'" data-key="'+k+'">'+held.length+'</button>',kept,held.length-kept,queued]));
    });
    const inspect=status=>audit('all','inputs',status,sample(y,status).length,y);
    cohorts.push(tr([y+(y==='2026'?' *':''),scope[y],'<a href="inputs/hs300_'+y+'.csv" download>'+source[y]+'</a>',
      warm[y],days[0].date+' 至 '+last,s.ma_cross.days,
      '<a href="inputs/'+y+'.csv" download>300</a>',...['success','skipped','failed'].map(inspect)]));
  }
  table('annual',['年度',...keys.map(label)],annual);
  table('carry',['年末','策略','权益','现金','持仓市值','应收','持仓数','留池','离池','跨年买单'],carry);
  table('outcome',['年度','策略','净收益','年内回撤','胜率','盈亏比','平均持有日','换手倍数','费用＋滑点','空仓占比','年初权益','净损益','年末权益'],rows);
  table('segments',['年度','策略','成交','不足一手','佣金补差笔数','补差（元）','平仓','跨年平仓','换池卖出'],segments);
  table('coverageTable',['年度','样本性质','成分表日期','预热起始','统计交易日区间','天数','成分','纳入','跳过','失败'],cohorts);
  const skipped=group.inputs.filter(r=>r.status!=='success');
  const excluded=skipped.filter(r=>r.board!=='MAINBOARD').length;
  $('quality').textContent='四年合计 '+count(group.inputs.length)+' 条年度成分记录，其中 '+count(excluded)+' 条超出主板范围。';
  for(const r of skipped.filter(r=>r.board==='MAINBOARD')){
    const li=document.createElement('li');
    li.textContent=r.year+' 年　'+r.code+' '+r.name+'　'+dict.status[r.status]+'　'+r.reason;
    $('failures').append(li);
  }
  drawTable('aggregate',[['期末权益','end_equity'],['净收益','net_return',rate],['最大回撤','max_drawdown',pct],
    ['净损益','net_pnl',signed],['胜率','win_rate',pct],['盈亏比','payoff'],['平均持有日','avg_hold'],
    ['换手倍数','turnover'],['费用＋滑点','costs'],['空仓占比','empty_ratio',pct]]);
  drawTable('minimum',[['买成','buys',count],['买入拒单','rejected_buys',count],
    ['其中不足一手',r=>audit(r.strategy,'rejected','lot',r.lot_rejections)],['买卖合计','trades',count],
    ['佣金补差笔数',r=>audit(r.strategy,'trades','minimum',r.min_commissions)],
    ['占成交',r=>pct(r.min_commissions/r.trades)],['补差（元）','min_extra'],['补差占本金',r=>pct(r.min_extra/r.initial_cash)],
    ['跨年平仓',r=>audit(r.strategy,'closed','cross',r.cross_year)],
    ['换池卖出',r=>audit(r.strategy,'trades','rebalance',r.forced_sells)]]);
  const [high,amount]=best(totals,r=>+r.min_extra);
  $('impact').textContent=high+'累计佣金补差最多，合计 '+num(amount)+' 元，占初始资金的 '+pct(amount/100000)+'。';
  const stats=keys.map(k=>{
    const returns=years.map(y=>+periods[y][k].net_return);
    const mean=returns.reduce((a,b)=>a+b)/4;
    return {strategy:k,wins:returns.filter(v=>v>0).length,low:Math.min(...returns),
      high:Math.max(...returns),dd:+summaries[k].max_drawdown,
      stdev:Math.sqrt(returns.reduce((s,v)=>s+(v-mean)**2,0)/4)};
  });
  const [wins,n]=best(stats,r=>r.wins),[stable,low]=best(stats,r=>r.low);
  const [burst,highest]=best(stats,r=>r.high),[tight,stdev]=best(stats,r=>r.stdev,Math.min);
  const [shallow,dd]=best(stats,r=>r.dd);
  const when=years.filter(y=>keys.some(k=>+periods[y][k].net_return===highest)).join('、');
  const blocks=[['盈利年数最多',wins+'　'+n+' / 4'],['最差年度收益最高',stable+'　'+rate(low)],
    ['单年最高收益',burst+'　'+rate(highest)+'（'+when+'）']];
  $('insights').innerHTML=blocks.map(([title,value])=>'<p><b>'+title+'</b><br><strong>'+value+'</strong></p>').join('');
  $('stability').textContent=shallow+'全期最大回撤最小（'+pct(dd)+'），'+tight+'年度收益离散度最低（'+pct(stdev)+'）。';
  $('stability').textContent+=' 各策略年度收益离散度为'+stats.map(r=>names[r.strategy]+' '+pct(r.stdev)).join('、')+'。';
  const e=summaries.c_weight,last=periods['2026'].c_weight;
  $('concentration').textContent='全期净收益以'+lead+'居首（'+rate(peak)+'）。截至 2025 年末，E 累计损益为 '+
    signed(last.initial_cash-e.initial_cash)+' 元，2026 年前 11 个月净损益为 '+signed(last.net_pnl)+
    ' 元。全期盈利最大的五笔平仓合计 '+num(e.top5_pnl)+' 元，从原账本扣除这五笔后净损益为 '+
    signed(e.net_pnl-e.top5_pnl)+' 元。该计算没有重新分配仓位。';
  table('legacy',['年度','策略','来源','旧池 → 新池','旧净收益','连续账户年收益','旧回撤','年内回撤','旧胜率','新胜率'],
    ['2025','2026'].flatMap(y=>keys.map(k=>{
      const a=legacy.find(r=>r.year===y&&r.strategy===k),b=periods[y][k];
      return tr([jumpYear(y),label(k),a.source==='#21'?'#21':'#37',a.symbols+' → '+b.symbols,
        rate(a.net_return),rate(b.net_return),pct(a.max_drawdown),pct(b.max_drawdown),fmt(pct,a.win_rate),fmt(pct,b.win_rate)]);
    })));
  document.querySelectorAll('[data-jump]').forEach(b=>b.onclick=()=>{
    loadReport(b.dataset.jump);
    if(b.closest('table').id!=='annual')$('chartCard').scrollIntoView();
  });
  document.querySelectorAll('[data-account]').forEach(b=>b.onclick=()=>{
    const d=b.dataset;lookup(d.account,d.sheet,d.category,d.range);
  });
  document.querySelectorAll('[data-positions]').forEach(b=>b.onclick=()=>{
    const d=b.dataset;lookup(d.key,'holdings','',d.positions.slice(0,4),{key:'date',prefix:d.positions});
  });
}
function describe(s){
  const [leaders,peak]=best(Object.values(s),r=>+r.net_return);
  const [namesDD,draw]=best(Object.values(s),r=>+r.max_drawdown);
  $('drawdownAlert').textContent=periodsLabel(year)+'　'+leaders+'的净收益最高（'+rate(peak)+'），'+namesDD+'的最大回撤最小'+
     '（'+pct(draw)+'）。E 空仓占比为 '+pct(s.c_weight.empty_ratio)+'。';
  $('shortPeriod').textContent=(scope[year]||'946 个交易日')+'　·　切换曲线与明细';
  $('base').textContent=year==='all'?'净值按各账户权益除以初始 10 万元计算，竖线标记年度交界。':
     '年度曲线按各自年初权益归一，持仓与现金延续。逐日账户中的净值和回撤始终取全期口径。';
  document.querySelectorAll('.panel-year').forEach(a=>a.textContent=periodsLabel(year));
  document.querySelectorAll('[data-year]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.year===year));
  document.querySelectorAll('#annual [data-jump]').forEach(b=>b.closest('tr').classList.toggle('selected',b.dataset.jump===year));
}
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
let series,lines,index,universe,pinned=false;
function drawTable(id,cols,summary=summaries){
  const head=cols.map(([s])=>'<th>'+s+'</th>').join('');
  const rows=keys.map(k=>{
    const row=summary[k];
    const cells=cols.map(([,f,format=num])=>'<td>'+(typeof f==='function'?f(row):fmt(format,row[f]))+'</td>');
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'</tr>';
  });
  $(id).innerHTML='<thead><tr><th>策略</th>'+head+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
}
function lookup(k,key,kind='',yr='all',constraint=null){
  $('detail-year').value=yr;
  $('strategy').value=k;$('search').value='';openTab(key);
  $('kind').value=kind;specific=constraint;filter();$('records').scrollIntoView();
}
function drawExits(){
  const head='<thead><tr><th>策略</th>'+Object.values(reasons).map(r=>'<th>'+r+'</th>').join('')+
    '<th>卖出延迟</th></tr></thead>';
  const rows=keys.map(k=>{
    const closed=group.closed.filter(r=>r.strategy===k);
    const cells=Object.keys(reasons).map(key=>{
      const matches=closed.filter(r=>exitReason(r)===key);
      if(!matches.length)return '<td>—</td>';
      const wins=matches.filter(r=>+r.net_pnl>0).length;
      const cents=matches.reduce((s,r)=>s+Math.round(+r.net_pnl*100),0);
      return '<td><button data-key="'+k+'" data-reason="'+key+'">'+wins+' / '+matches.length+
         '</button><br>'+signed(cents/100)+'</td>';
    });
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'<td>'+closed.filter(r=>+r.delay_days>0).length+'</td></tr>';
  });
  $('byExit').innerHTML=head+'<tbody>'+rows.join('')+'</tbody>';
  $('delays').textContent='卖出延迟为首次信号发出后的下一个交易日未能完成的平仓笔数。均线金叉与前高突破的止损、死叉按平仓明细卖出理由归类，E 沿用账本退出编码。';
  $('byExit').querySelectorAll('button').forEach(b=>b.onclick=()=>lookup(b.dataset.key,'closed',b.dataset.reason));
}
function drawSelection(){
  const filters={all:'前五记录',qualified:'形态通过',held:'通过且已持有',leaving:'年末离池',queued:'首仓排队',filled:'首仓买成',
    squeezed:'挤出',rejected:'拒单',end:'末日新单'};
  const header=Object.values(filters).map(t=>'<th>'+t+'</th>').join('');
  const rows=ranked.map(k=>{
    const leaders=group.leaders.filter(r=>r.strategy===k);
    const passed=leaders.filter(r=>r.qualified==='1');
    const summary=group.summary[k];
    const counts=[leaders.length,passed.length,passed.filter(r=>r.held==='1').length,
      passed.filter(r=>r.held==='0'&&r.queued==='0').length,leaders.filter(r=>r.queued==='1').length,summary.buys,summary.squeezed,
      summary.rejected_buys,summary.end_buys];
    const cells=Object.keys(filters).map((f,i)=>'<td><button data-select="'+f+'" data-key="'+k+
      '" aria-label="'+names[k]+' '+filters[f]+' '+counts[i]+'">'+count(counts[i])+'</button></td>');
    return '<tr><td>'+label(k)+'</td>'+cells.join('')+'</tr>';
  });
  $('flow').innerHTML='<thead><tr><th>反攻组</th>'+header+'</tr></thead><tbody>'+rows.join('')+'</tbody>';
  $('flow').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    const choice=b.dataset.select;$('detail-year').value='all';
    $('strategy').value=b.dataset.key;$('search').value='';
    const table=({filled:'trades',squeezed:'squeezed',rejected:'rejected',end:'end'})[choice];
    openTab(table||'leaders');
    $('kind').value=table?(table==='squeezed'?'':'BUY'):(choice==='all'?'':choice);
    filter();$('records').scrollIntoView();
  });
}
function drawChanges(){
  const jump=(kind,text)=>'<button data-filter="'+kind+'">'+text+'</button>';
  const subtotal=(rows,f)=>rows.reduce((n,r)=>n+cents(r[f]),0)/100;
  const target=group.summary.c_weight;
  const weight=group.orders.filter(r=>r.strategy==='c_weight'&&r.status==='filled'&&r.side==='BUY');
  const closed=group.closed.filter(r=>r.strategy==='c_weight');
  $('focus').innerHTML=[
    '<b>首仓成交额</b><br><strong>'+num(target.buy_amount)+' 元</strong>　'+target.buys+' 笔',
    '<b>已平净利</b><br><strong>'+signed(target.closed_pnl)+' 元</strong>　'+target.closed+' 笔',
    '<b>期末未平损益</b><br><strong>'+signed(target.open_pnl)+' 元</strong>　'+target.end_positions+' 只'
  ].map(s=>'<p>'+s+'</p>').join('');
  const rows=[1,2,3,4,5].map(rank=>{
    const trades=weight.filter(r=>+r.pool_rank===rank);
    const exits=closed.filter(r=>+r.pool_rank===rank);
    const wins=exits.filter(r=>+r.net_pnl>0);
    const losses=exits.filter(r=>+r.net_pnl<0);
    return tr(['第 '+rank+' 名',pct([.24,.22,.20,.18,.16][rank-1]),count(trades.length),num(subtotal(trades,'amount')),
      jump('rank'+rank,wins.length+' / '+exits.length),exits.length?pct(wins.length/exits.length):'—',
      signed(subtotal(wins,'net_pnl')),signed(subtotal(losses,'net_pnl')),signed(subtotal(exits,'net_pnl'))]);
  });
  table('weights',['原始名次','首仓预算','买成','首仓成交额','盈利 / 平仓','胜率','盈利合计','亏损合计','已平净利'],rows);
  $('weights').querySelectorAll('button').forEach(b=>b.onclick=()=>lookup('c_weight','closed',b.dataset.filter));
}
function drawCalendar(){
  const months=Array.from({length:12},(_,i)=>i+1);
  table('returns',['年度 · 策略',...months.map(m=>m+' 月')],years.flatMap(yr=>keys.map(k=>{
    const byMonth=group.monthly.filter(r=>r.strategy===k&&r.year===yr);
    return tr([yr+'　'+label(k),...months.map(m=>{
      const month=byMonth.find(r=>Number(r.month.slice(-2))===m);
      if(!month)return '—';
      const value=+month.net_return;
      const fill=value>0?'0,143,117':value<0?'189,75,21':'97,126,144';
      return '<button data-month="'+month.month+'" data-key="'+k+'" style="background:rgba('+fill+','+
        Math.min(.35,.04+Math.abs(value)*1.4)+')" title="净损益 '+signed(month.net_pnl)+' 元，买入 '+month.unique_buys+' 只">'+
        rate(value)+'</button>';
    })]);
  })));
  $('returns').querySelectorAll('button').forEach(b=>b.onclick=()=>{
    const m=b.dataset.month;lookup(b.dataset.key,'daily','',m.slice(0,4),{key:'date',prefix:m});
  });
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
function loadReport(y){
  year=y;
  const selected=y==='all'?summaries:periods[y];
  describe(selected);
  series=keys.map(k=>group.daily.filter(r=>r.strategy===k&&matchesYear(r,y)).map(r=>({
      date:r.date,nav:+r.equity/selected[k].initial_cash
  })));
  const days=series[0];
  $('period').textContent=days[0].date+' — '+days.at(-1).date+'　·　'+days.length+' 个交易日';
  $('pool').textContent=(y==='all'?'全期去重 ':'纳入 ')+selected.ma_cross.symbols+' 只';
  $('asof').replaceChildren(...days.map(d=>new Option(d.date,d.date)));
  drawTable('checks',[['净收益','net_return',rate],['最大回撤','max_drawdown',pct],['胜率','win_rate',pct],['盈亏比','payoff']],selected);
  index=days.length-1;pinned=false;
  hidden.clear();$('legend').querySelectorAll('button').forEach(b=>b.classList.remove('off'));
  $('detail-year').value=y;
  draw();reset();
}
function drawDetails(){
  universe=new Map(group.inputs.map(r=>[r.year+r.code,r.name]));
  drawExits();drawSelection();drawPayoff();drawChanges();drawCalendar();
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
  $('samples').textContent='累计扫描 '+count(summaries.ma_cross.scanned)+' 个股票日 / 策略';
  drawTable('auditTable',[['扫描天数','scan_days',count],['扫描量','scanned',count],['买入信号','buy_signals',count],
    ['买成','buys',count],
    ['挤出','squeezed',count],['买拒单','rejected_buys',count],['末日买','end_buys',count],
    ['买入差额',r=>count(r.buy_signals-r.buys-r.squeezed-r.rejected_buys-r.end_buys)],['卖成','sells',count],
    ['卖拒单','rejected_sells',count],['末日卖','end_sells',count],['首仓差额',r=>count(r.buys-r.closed-r.end_positions)]]);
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
    const boundary=!i||days[i-1].date.slice(0,4)!==d.date.slice(0,4);
    if(year==='all'&&boundary&&i)body+='<line x1="'+x(i)+'" x2="'+x(i)+'" y1="12" y2="'+bottom+'" stroke="#9cadbf" stroke-dasharray="3 3"/>';
    if((year==='all'?boundary:!i||days[i-1].date.slice(5,7)!==d.date.slice(5,7))&&x(i)-previous>44){
      const text=year==='all'?d.date.slice(0,4):Number(d.date.slice(5,7))+'月';
      body+='<text x="'+x(i)+'" y="'+(h-7)+'" text-anchor="middle">'+text+'</text>';
      previous=x(i);
    }
  });
  body+='<line id="guide" y1="12" y2="'+bottom+'" stroke="#89a2b0" stroke-dasharray="4 3"/>';
  series.forEach((rows,j)=>{
    const points=rows.map((r,i)=>x(i)+','+y(r.nav)).join(' ');
    body+=`<polyline style="display:${hidden.has(keys[j])?'none':'inline'}" stroke-dasharray="${['4 3','7 3',''][j]}" points="${points}" stroke="${colors[j]}"/>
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
  year:'年度',min_extra:'最低佣金补差',
  target_weight:'本金预算',board:'板块',bars:'日线条数',actions:'公司行为数',st_days:'ST 日数',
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
  code:'代码',name:'名称',status:'样本状态',commission:'佣金',transfer_fee:'过户费',
  stamp_tax:'印花税',bonus_ratio:'送转比例',share_listing_date:'新增股份上市日'
};
const cols='strategy signal_date trade_date symbol side rank trigger target_weight strength pool_rank pool_size up5';
const tabs={
  open:['期末未平','strategy symbol entry_date hold_days shares entry_cost_total dividend_income market_value net_pnl'],
  closed:['平仓配对','strategy symbol entry_date exit_date hold_days net_pnl net_return top5_rank band exit_type entry_aligned exit_close peak_close low5 strength pool_rank pool_size up5 gross_rate cost_rate fees slippage exit_reason entry_reason entry_price exit_price quantity entry_signal entry_rank exit_signal delay_days entry_quantity entry_cost_total exit_proceeds_net dividend_income'],
  leaders:['全池前五','date strategy symbol pool_rank pool_size strength qualified held queued up5 close_t c1 c2 c5 high20 signal_amount avg_amount prev_amount'],
  monthly:['月度轮动','strategy month unique_buys buys sells turnover fees slippage net_pnl net_return end_equity'],
  trades:['逐笔成交',cols+' quantity raw_open fill_price slippage total_fee commission min_extra net_pnl net_return exit_type entry_aligned close_t peak_close low5 held_at_signal reason amount cash_after position_after signal_amount transfer_fee stamp_tax','filled'],
  squeezed:['满仓挤出',cols+' signal_amount reason detail','squeezed'],
  rejected:['执行拒单',cols+' detail reason signal_amount close_t entry_aligned peak_close low5 held_at_signal','rejected'],
  end:['末日新信号','strategy signal_date symbol side rank trigger target_weight strength pool_rank pool_size up5 reason signal_amount close_t entry_aligned peak_close low5 held_at_signal','end'],
  holdings:['每日持仓','date strategy symbol entry_date hold_days shares sellable close market_value entry_aligned peak_close low5 prior1 prior2 prior3 prior4 prior5 suspended is_st'],
  daily:['每日账户','date strategy nav equity cash market_value receivable drawdown positions pool_size usage buys sells squeezed entitled paid'],
  dividends:['股息送转','strategy symbol record_date ex_date pay_date settled_date shares_entitled cash_div_per_share gross_cash_amount bonus_shares bonus_ratio share_listing_date'],
  inputs:['样本清单','year code name board status reason bars actions suspended st_days']
};
const moneyFields='min_extra avg_amount prev_amount entry_price exit_price entry_cost_total exit_proceeds_net dividend_income raw_open slippage fees turnover end_equity signal_amount fill_price amount total_fee cash_after net_pnl market_value cash receivable equity paid entitled gross_cash_amount commission transfer_fee stamp_tax'.split(' ');
const rates=['target_weight','net_return','drawdown','usage','gross_rate','cost_rate','strength'];
const flag={True:'是',False:'否',1:'是',0:'否'};
const dict={strategy:names,band:bands,exit_type:reasons,side:{BUY:'买',SELL:'卖'},trigger:{...names,golden:'金叉',extra:'突破',both:'重合',exit:'退出'},
 board:{MAINBOARD:'主板',CHINEXT:'创业板',STAR:'科创板',OTHER:'其他'},status:{success:'纳入',skipped:'跳过',failed:'失败'},suspended:flag,is_st:flag,qualified:flag,held:flag,queued:flag};
function cell(k,v,r){
  if(v===''||v===undefined) return '—';
  if(k==='symbol') return v+' '+(r.name||universe.get(r.year+v)||'');
  if(tab==='inputs'&&k==='suspended')return v;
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
      td.textContent=cell(k,k==='exit_type'?exitReason(r):r[k],r);
      if(['reason','detail','entry_reason','exit_reason'].includes(k)) td.className='long';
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
  const title=periodsLabel($('detail-year').value);
  $('detail-period').textContent=title;
  $('count').textContent=title+'　·　共 '+count(visible.length)+' 条';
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
  const heading=k=>{
    if(tab==='inputs'&&k==='reason')return '处理原因';
    if(tab==='inputs'&&k==='year')return '样本年';
    if(tab==='inputs'&&k==='suspended')return '停牌日数';
    if(k==='net_pnl'&&tab==='open')return '未平净利';
    if(k==='net_pnl'&&tab==='monthly')return '月度净损益';
    return labels[k];
  };
  $('columns').innerHTML='<tr>'+columns.map(k=>'<th>'+heading(k)+'</th>').join('')+'</tr>';
  $('strategy').disabled=tab==='inputs';
  visible=group[status?'orders':tab].filter(r=>{
    if(!matchesYear(r,$('detail-year').value)||status&&r.status!==status)return false;
    if(specific&&!r[specific.key].startsWith(specific.prefix))return false;
    const kind=$('kind').value;
    if(kind==='cross'&&!cross(r))return false;
    if(kind==='lot'&&(r.side!=='BUY'||!r.detail.startsWith('INSUFFICIENT_CASH')))return false;
    if(kind==='minimum'&&!(+r.min_extra>0))return false;
    if(kind==='leaving'&&(r.qualified!=='1'||r.held!=='0'||r.queued!=='0'))return false;
    if(kind==='held'&&(r.held!=='1'||r.qualified!=='1'))return false;
    if(['qualified','queued'].includes(kind)&&r[kind]!=='1')return false;
    if(kind==='unqualified'&&r.qualified!=='0')return false;
    if(kind==='overnight'&&+r.hold_days!==1)return false;
    if(kind==='overdue'&&+r.hold_days<=3)return false;
    if(['BUY','SELL'].includes(kind)&&kind!==r.side)return false;
    if(tab==='inputs'&&kind&&kind!==r.status)return false;
    if(kind.startsWith('rank')&&r.pool_rank!==kind.slice(4))return false;
    if(kind==='win'&&+r.net_pnl<=0)return false;
    if(kind==='loss'&&+r.net_pnl>=0)return false;
    if(kind==='top5'&&!+r.top5_rank)return false;
    if(kind in reasons&&kind!==exitReason(r))return false;
    if(kind in bands&&kind!==r.band)return false;
    if(r.strategy&&key!=='all'&&key!==r.strategy) return false;
    return !query||columns.some(k=>String(dict[k]||k==='symbol'?cell(k,r[k],r):r[k]??'').toLowerCase().includes(query));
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
  const kinds=tab==='closed'?{cross:'跨年平仓',win:'盈利',loss:'亏损',top5:'前五盈利',overnight:'隔日卖出',overdue:'超过 3 日',
     rank1:'全池第 1 名',rank2:'全池第 2 名',rank3:'全池第 3 名',rank4:'全池第 4 名',rank5:'全池第 5 名',...reasons,...bands}
    :tab==='leaders'?{qualified:'形态通过',unqualified:'形态不符',held:'通过且已持有',leaving:'年末离池',queued:'已排队'}
    :tab==='inputs'?dict.status
    :tab==='trades'?{BUY:'买入',SELL:'卖出',minimum:'触发最低佣金',rebalance:'换池卖出'}
    :tab==='rejected'?{BUY:'买入',SELL:'卖出',lot:'预算或现金不足一手',rebalance:'换池卖出'}
    :tab==='end'?{BUY:'买入',SELL:'卖出'}:{};
  $('hint').textContent=tab==='leaders'
    ?'仅列 E 的首仓筛选。先看有效池排名，再判断形态和持仓。'
    :tab==='inputs'?'按所选期间的期初沪深 300 清单逐只展示。日线、公司行为、停牌及 ST 日数均含预热期，未采集的股票各项计数为零。'
    :tab==='closed'?'年份按卖出日归属。盈利排名按全期净利润金额排序。退出信号的价格均对齐至发出卖单时的可比尺度。原账本未记录的项目留空。'
    :tab==='open'?'仅列 2026 年 11 月 30 日未平持仓。未平净利为期末市值加归属股息减含买费入场成本，未计未来卖出成本。'
    :tab==='daily'?'组合每日收盘现金、持仓与权益。持仓市值和应收股息均计入权益。'
    :tab==='monthly'?'每月收益以该月起始权益为分母。含在途股息和未平市值。'
    :tab==='dividends'?'按登记日持股列出公司行为。除权、派息与实际到账可能在不同交易日。'
    :'按执行日归年，无执行日时按信号日归年。入场涨幅和全池名次只用于反攻组首仓。峰值从首仓日算起，五日低点不含当日。';
  $('kind').hidden=!Object.keys(kinds).length;
  $('kind').replaceChildren(new Option('全部分类',''),...Object.entries(kinds).map(([k,v])=>new Option(v,k)));
  document.querySelectorAll('[data-table]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.table===tab));
  const yr=$('detail-year').value;
  const file=tab==='inputs'?(yr==='all'?'':'inputs/'+yr):['rejected','end'].includes(tab)?'orders':tab;
  $('download').hidden=!file;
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
$('detail-year').onchange=()=>openTab(tab);
$('reset').onclick=reset;
$('specific').onclick=()=>{specific=null;filter()};
$('search').oninput=$('strategy').onchange=$('kind').onchange=filter;
$('prev').onclick=()=>{page--;render()};
$('next').onclick=()=>{page++;render()};
function showDay(key){
  const d=series[0][index].date;
  lookup('all',key,'',year,{key:'date',prefix:d});
}
$('inspect').onclick=()=>showDay('holdings');
$('leadersOnDay').onclick=()=>showDay('leaders');
document.querySelectorAll('[data-year]').forEach(b=>b.onclick=()=>loadReport(b.dataset.year));
drawOverview();
drawDetails();
loadReport('all');
</script>
</body>
</html>
"""
