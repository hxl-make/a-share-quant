# A股本地量化交易策略软件（aquant）

在个人电脑上本地运行的 A 股量化策略研究与回测软件。

## 当前研究策略与验证进度

**[E 模拟盘使用说明](docs/issue47_paper.md)** · [干跑日报样例](docs/reports/issue47_paper/2026-12-15.md) · [逐日结果](docs/reports/issue47_paper/summary.csv)

验收时运行 `python -m aquant.paper --dry-run 2026-12-01 2026-12-15`。正式模拟由调度方在收盘后运行 `python -m aquant.paper`，以 10 万元在本地记账，不接入实盘。两个账户分目录保存。

**反攻 E 名次预算（`c_weight`）已冻结，待 2027 年新数据检验。** 2023 年 1 月 3 日至 2026 年 11 月 30 日，10 万元连续账户期末 113,684.31 元，累计 +13.68%，最大回撤 −30.45%。2024 年单独样本外检验失败，利润依赖少数交易。现有结果不足以证明能稳定获利。

[当前策略与冻结规则](docs/current_strategy.md) · [17 轮研究总结](docs/research_summary.md) · [合并清单与复核步骤](docs/integration.md) · [四年三账户报表](docs/reports/issue41_years/index.html)

安装下方依赖后，在仓库根目录的 PowerShell 中运行 `$env:PYTHONPATH = (Resolve-Path 'src').Path`，再运行 `python -m aquant.current` 校验定版配置。持有 #41 本地数据的用户可运行 `python -m aquant.current --replay data/issue41`。单股 demo 仍用均线金叉 `ma_cross`，方便与早期结果对照。

<details>
<summary>各轮研究、方法与离线报表（从新到旧）</summary>

[双策略互补检验](docs/issue43_duo.md) · [事前登记](docs/issue43_plan.md) · [六组净值图及交易明细](docs/reports/issue43_duo/index.html)。2023 年初每组投入 10 万元，连续运行至 2026 年 11 月 30 日。仓库根目录可执行 `python tools/verify_issue43.py` 离线核对报表。

[2023–2026 三个 10 万元账户连续回测](docs/issue41_years.md) · [离线交互报表](docs/reports/issue41_years/index.html) · [时点名单和复核方法](docs/issue41_methods.md)。每户只投入一次，跨年滚动至 2026 年 11 月 30 日。可在仓库根目录运行 `python tools/verify_issue41.py` 独立核对报表。

[研究 #39 · 2024 年样本外检验](docs/issue39_oos.md) · [规则和时点池](docs/issue39_methods.md) · [离线 HTML 与 CSV](docs/reports/issue39_oos/)。冻结 E 名次预算在 2024 年未能超过 C 和 #21。

[研究 #37 · 反攻短退的三项改动](docs/issue37_refine.md) · [原版分析与预登记](docs/issue37_methods.md) · [离线报表与 CSV](docs/reports/issue37_refine/)。名次预算在两期样本内通过，收益依赖少数大赢家，仍需全新样本验证。

**#35 赢多输少试验**　[结论和复跑说明](docs/issue35_payoff.md) · [旧账本分析与事前登记](docs/issue35_methods.md) · [离线报表](docs/reports/issue35_payoff/index.html)。保留两种入场，仅调整持仓退出纪律。选择年份查看净值、回撤、未平仓贡献和盈亏分布。三个候选均未在两期同时超过 #21 的净收益。

**#33 反攻领先研究**　[两期归因及复核步骤](docs/issue33_reclaim.md) · [事前口径](docs/issue33_methods.md) · [离线交互报表](docs/reports/issue33_reclaim/index.html)。两期共 164 个独立账户，含每期 81 格敏感性网格和一组事后屏蔽最大四笔盈利的压力情形。原规则未通过两期检验，未据网格挑选新版。

**#31 短线强信号研究**　[试验结果与复跑说明](docs/issue31_strength.md) · [事前规则](docs/issue31_methods.md) · [离线报表](docs/reports/issue31_strength/index.html)。只买全池前五名的三个候选均未通过两期检验。下载后用浏览器打开 HTML，可按日查排名、订单、持仓及每笔实际成本。

**单账户短线轮动（#29）**　[研究结果与复跑方法](docs/issue29_rotation.md) · [交易成本与预登记](docs/issue29_methods.md) · [离线交互报告](docs/reports/issue29_rotation/index.html)。每组共用一个 100 万元账户，正常持有 1 至 3 个交易日。下载后打开 HTML，可按净值日期查持仓、按退出原因查逐笔盈亏。三组都未通过两期验证。

**胜率与平均净收益能否同时提高（#26）**　[结论、案例与复跑](docs/issue26_dual.md) · [盲区分析和事前登记](docs/issue26_methods.md) · [离线交互报表](docs/reports/issue26_dual/index.html)。三项候选均未通过两期检验，原策略保持不变。下载后打开 HTML，可查看逐股信号，并将胜率变化拆到实际买卖记录。

**公告类型与股价位置（#25）**　[结论与复跑方法](docs/issue25_announcements.md) · [博弈分析与事前登记](docs/issue25_methods.md) · [离线交互报告](docs/reports/issue25_announcements/index.html)。下载后打开 HTML，可按公告编号核对每笔交易、位置和触发原因。三项候选均未通过双对照检验。

**提高胜率的逐股实验（#23）**　[研究结论和复跑方法](docs/issue23_winrate.md) · [量化手法与预登记](docs/issue23_methods.md) · [本地交互报告](docs/reports/issue23_winrate/index.html)。用浏览器打开下载的 HTML，查看两组对照及三个候选的净值、逐股分布和每笔胜率变化来源。

**共享账户组合回测（#21）**　[研究说明及复跑命令](docs/issue21_portfolio.md) · [本地交互报告](docs/reports/issue21_portfolio/index.html) · [四组结果 CSV](docs/reports/issue21_portfolio/summary.csv)。下载后直接用浏览器打开 HTML，可查双策略净值、成交原因、未获名额的信号和每日持仓。原有单股与批量命令保持原口径。

[个股行为与均线策略实验](docs/issue19_behavior.md) · [两期指标](docs/reports/issue19_behavior/summary.csv) · [交互报告目录](docs/reports/issue19_behavior/)。下载报表目录后，打开 `index.html`，可按股票和日期核对突破、回本卖压代理、恐慌收复、持仓占用和执行结果。

[市场情绪与金叉实验](docs/issue17_sentiment.md) · [两期汇总](docs/reports/issue17_sentiment/summary.csv) · [交互报表目录](docs/reports/issue17_sentiment/)。下载完整报表目录，打开 `index.html`，按交易日查看市场情绪、金叉、拦截和实际成交。

[均线优化实验与复现步骤](docs/issue15_ma.md) · [两期指标表](docs/reports/issue15_ma/summary.csv) · [交互报告目录](docs/reports/issue15_ma/)。下载报告目录后，用浏览器打开 `index.html`，可以按股票查每次金叉通过或被拦截的原因。

[短线日线研究与复跑方法](docs/issue13_daily_patterns.md)　·　[2025 年曲线](docs/reports/issue13_daily_patterns/preview_2025.png)　·　[2026 年沪深 300 曲线](docs/reports/issue13_daily_patterns/preview_2026.png)　·　[逐股与信号报表](docs/reports/issue13_daily_patterns/)

Issue #13 新增首板次日跟随、N 字再封板和断板反弹三种研究策略。三者均未达到事前锁定的验证标准，默认策略保持 `ma_cross`。下载报表目录后可直接打开 `index.html`，用 `python tools/verify_issue13.py` 离线核对 8 份 CSV。

[低波动选股与均线基线对照（#11）](docs/reports/issue11_lowvol20/index.html)

</details>

- **零费用**：全部采用免费数据源（BaoStock 主源 + 腾讯不复权历史日线备用），不购买任何付费数据或服务。
- **本地优先**：原始日线、交易日历、公司行为与冻结快照全部存储在本地单个 DuckDB 文件中，断网可用同一快照精确复现回测。
- **A 股规则与防作弊**：纯 Python 确定性日线账本（`Decimal` 分厘对账），内置 T+1、开盘涨跌停封板判定 + 法定区间滑点截断、100 股一手买 / 零股尾数整笔卖出（不可拆分）、按成交日生效的费率表（2015-08-01 起核实，含 2022-04-29 沪深过户费减半、2023-08-28 印花税减半与最低 5 元佣金）、除权除息登记/到账分离与交易所参考价口径、以及严格无前视偏差的信号日对齐价格窗口。

> **当前版本：v0.2**（新增热股/科技股组合池拉取与批量回测闭环；沪深主板普通 A 股日线单股独立账本扫描；v0.1–v0.2 只做研究回测，不做自动实盘下单）。

---

## 一、零基础快速上手（Windows 64 位）

### 方式 A：双击一键运行（推荐新手）

1. 如果电脑尚未安装 Python：访问 [Python 官方下载页](https://www.python.org/downloads/windows/) 安装 **64 位 Python 3.12**（安装界面底部务必勾选 **"Add python.exe to PATH"**）。
2. 双击仓库根目录的 `run_demo.bat`。
3. 脚本会自动创建独立虚拟环境 `.venv`、安装锁定依赖并运行默认示例（浦发银行 `600000.SH`，`2023-11-01` ~ `2024-03-29`，MA5/MA20 均线交叉 + 8% 止损），完成后自动用浏览器打开离线 HTML 回测报告。

### 方式 B：命令行安装并运行

在仓库根目录打开 PowerShell / CMD：

```powershell
# 1. 创建并激活 64 位 Python 3.12 虚拟环境
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. 安装依赖及本地 aquant 包（国内网络可追加 -i https://pypi.tuna.tsinghua.edu.cn/simple）
pip install -r requirements.txt

# 3. 一条命令跑通默认示例（自动拉取 600000.SH 日线 -> 入库 DuckDB -> 回测 -> 输出离线 HTML 与 CSV）
python -m aquant demo
```

### 断网离线复现

首次跑通后，本地 `data/aquant.duckdb` 已冻结快照。断网后可直接复跑，成交、费用与净值逐笔一致：

```powershell
python -m aquant demo --offline
# 或指定具体快照 ID 精确复现：
python -m aquant demo --snapshot-id <snapshot_id>
```

---

## 二、常用命令

```powershell
# 拉取并冻结指定沪深主板股票的本地快照
python -m aquant fetch --symbol 600000.SH --start 2023-11-01 --end 2024-03-29

# 运行指定区间与策略的回测
python -m aquant backtest --symbol 600000.SH --start 2023-11-01 --end 2024-03-29 --strategy ma_cross

# v0.2：拉取并冻结股票池（同花顺日榜前100 / 东财人气前100 / 热门100+随机科技900 / 历史沪深300成分）
python -m aquant pool-fetch --source ths --limit 100 --output pools/ths_100.json
python -m aquant pool-fetch --source eastmoney --limit 100 --output pools/em_100.json
python -m aquant pool-fetch --source hot100_tech900 --hot-source ths --seed 20261211 --output pools/hot100_tech900.json
python -m aquant pool-fetch --source hs300 --as-of 2025-12-31 --output pools/hs300_20251231.json

# v0.2：盘前 20 日波动率选股（annual_lowvol20_ma_cross_v1，截止于 --start 前最后一个交易日）
python -m aquant --db data/aquant.duckdb select --pool pools/hs300_20251231.json --start 2026-01-01 --output-dir runs/hs300-2026-sel

# v0.2：执行批量串行回测（独立子进程隔离、断点续跑、汇总 HTML/CSV）
python -m aquant --db data/aquant.duckdb batch --pool pools/hot100_tech900.json --start 2025-01-01 --end 2025-12-31 --strategy ma_cross --run-dir runs/combo-2025
python -m aquant --db data/aquant.duckdb batch --pool pools/hs300_20251231.json --start 2026-01-01 --end 2026-11-30 --strategy ma_cross --run-dir runs/hs300-2026-base
python -m aquant --db data/aquant.duckdb batch --pool pools/hs300_20251231.json --start 2026-01-01 --end 2026-11-30 --strategy annual_lowvol20_ma_cross_v1 --selection-file runs/hs300-2026-sel/selection.json --run-dir runs/hs300-2026-lowvol20

# v0.2：对比 ma_cross 基线与 annual_lowvol20_ma_cross_v1 批量结果并校验入选股逐笔一致性（输出 HTML / CSV / Markdown / JSON）
python -m aquant compare-lowvol20 --baseline-run runs/hs300-2026-base --lowvol-run runs/hs300-2026-lowvol20 --selection runs/hs300-2026-sel/selection.json --output-dir reports/hs300-2026-cmp

# v0.2：中断或限流暂停后断点续跑（显式重试失败项可追加 --retry-failed）
python -m aquant batch --resume runs/combo-2025

# v0.2：已完成批次的离线真实重算验证（不读缓存成绩，按绑定快照逐只重算并比对逐字节一致）
python -m aquant batch --replay runs/combo-2025 --offline --output-dir reports/combo-replay

# 运行全部回归与批量恢复验收测试
pytest -v
```

生成的离线报告与 CSV 明细默认保存在 `reports/` 目录（单文件 HTML，零外链依赖，断网可直接打开）。

### Issue #11 两期验证

下载 [两期报表目录](docs/reports/issue11_lowvol20/) 后打开 `index.html`。每期包含独立 HTML、选股清单、逐股双策略对照和分组汇总。CSV 的收益、回撤和覆盖率使用小数，金额单位为元。每股独立本金 10 万元，未入选可交易组按基线记账，全池含现金口径按未入选账户收益为零记账。

总览和分报告均内嵌 SVG，断网可看。移动指针、轻触图形或用左右方向键读取数值，点击图例可单独隐藏和恢复曲线。下表链接可直接预览，原始数据保留未舍入值。

|期间|曲线预览|逐日组合净值|逐股净收益分布|
|---|---|---|---|
|2025 年成功子池|[两张图](docs/reports/issue11_lowvol20/preview_2025.png)|[243 个交易日](docs/reports/issue11_lowvol20/2025_portfolio_nav.csv)|[五组排序](docs/reports/issue11_lowvol20/2025_return_distribution.csv)|
|2026 年沪深 300，截至 11 月 30 日|[两张图](docs/reports/issue11_lowvol20/preview_2026_hs300.png)|[219 个交易日](docs/reports/issue11_lowvol20/2026_hs300_portfolio_nav.csv)|[五组排序](docs/reports/issue11_lowvol20/2026_hs300_return_distribution.csv)|

组合净值为当日组内账户总权益除以期初本金总额。期初等权，期间不再平衡。基线和低波动含现金组使用相同的可比池，第三条线展示未入选可交易组单独运行基线的结果。期末净值减 1 对应各组平均净收益。分布图另外展示入选组与超阈值子组。组内按净收益升序排列，同收益按代码排序。百分位为（名次减 1）除以（组内股数减 1），仅一只时取 50%。曲线在相邻样本间线性插值。

重新运行 `compare-lowvol20` 或 `deliver-lowvol20` 时，保留批次清单中记录的 DuckDB 和绑定快照。生成器离线重放并核对账本摘要、交易日和期末净值。快照缺失或校验不符会停止生成。查看已生成的 HTML 无需数据库。

在总览或 [2025 年分报告](docs/reports/issue11_lowvol20/2025_comparison_report.html) 里点“查原始 1,000 只及跳过、失败原因”，可按代码、名称、原因或状态检索，也可下载 [1,000 行原始扫描全表](docs/reports/issue11_lowvol20/2025_original_scan.csv)。原始扫描有 351 只成功、647 只跳过、2 只失败。跳过和失败的 649 只保留[原始记录](docs/reports/issue11_lowvol20/inputs/original_scan_2025_nonsuccess_649.csv)的排名与完整原因，复跑数据留空。只有成功的 351 只计入双策略比较，点击代码可跳到对应业绩。这些股票缺少原始池排名，故全表的 `pool_rank` 留空，`rerun_rank` 对应 351 行逐股对照表的复跑序号。

复跑时固定使用目录中 `inputs/` 的股票池与名单。2025 年的 351 只来自 [Issue #8](https://github.com/hxl-make/a-share-quant/issues/8) 成功表，原池取自 2026-12-11 的榜单，有前视和幸存者偏差。2026 年使用 2025-12-31 查询的沪深 300 成分。下例用同一个 DuckDB 保存每股快照。首次运行会取数，已有完整快照时可在两次 `batch` 后追加 `--offline`。批次完成后，`--replay` 将按绑定的快照重新计算并核对逐笔及每日净值摘要。

```powershell
$proof = 'docs/reports/issue11_lowvol20/inputs'
foreach ($year in 2025, 2026) {
    $start = "$year-01-01"
    $end = if ($year -eq 2025) { '2025-12-31' } else { '2026-11-30' }
    $pool = "$proof/$year-pool.json"
    $selection = "$proof/$year-selection.json"
    python -m aquant batch --pool $pool --start $start --end $end --strategy ma_cross --run-dir "runs/$year-base"
    python -m aquant batch --pool $pool --start $start --end $end --strategy annual_lowvol20_ma_cross_v1 --selection-file $selection --run-dir "runs/$year-low"
    python -m aquant batch --replay "runs/$year-base" --offline
    python -m aquant batch --replay "runs/$year-low" --offline
}
python -m aquant deliver-lowvol20 --base-2025 runs/2025-base --lowvol-2025 runs/2025-low --sel-2025 "$proof/2025-selection.json" --base-2026 runs/2026-base --lowvol-2026 runs/2026-low --sel-2026 "$proof/2026-selection.json" --original-scan-2025 "$proof/original_scan_2025_nonsuccess_649.csv" --output-dir reports/issue11
```

如需重新选股，按上文 `select` 命令使用相同母池和起始日期，比较按代码升序、每行 LF（含末行换行）的 SHA-256。新的抓取时间和行情快照会产生新的名单 ID。两组对照必须使用同一母池、同一参数、相同的逐股快照，并将低波动批次实际使用的名单传给比较命令。

原始跳过和失败记录来自 [Issue #11 提供的文件](https://github.com/hxl-make/a-share-quant/blob/f7dd161cf40b833e05db8226e050c080208f1800/data/original_scan_2025_nonsuccess_649.csv)。`--original-scan-2025` 会核对该文件的 SHA-256、成功股代码与分段以及合并后的计数。其他样本不传此参数。若另有原始完整批次的 `summary.csv`，可独立核对成功股各项业绩并导出非成功记录。

```powershell
python tools/verify_issue8_scan.py --summary runs/combo1000-2025/summary.csv --comparison docs/reports/issue11_lowvol20/2025_per_stock_comparison.csv --output reports/2025_original_exclusions.csv
```

---

## 三、如何新增/替换策略（只加 1 个文件，不动引擎也不改其他文件）

支持以下任一单文件扩展方式：

1. **方式 1（自动发现）**：在 `src/aquant/strategies/` 下新建 1 个 `.py` 文件（参考 `ma_cross.py`），继承 `Strategy` 并用 `@register_strategy` 装饰：
   - 实现 `on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]`。
   - 策略只能读取截至信号日 `T` 的 `view.aligned_closes` / `view.continuous_closes`（无前视偏差），不能访问网络或直接改写账本。
   - **无需修改 `__init__.py` 或引擎**，CLI 会在启动时自动发现该策略，直接运行 `python -m aquant backtest ... --strategy <策略名>` 即可。
2. **方式 2（独立单文件）**：在仓库任意目录新建 1 个策略 `.py` 文件，直接通过 `--strategy-file <文件路径>` 运行：
   ```powershell
   python -m aquant backtest --symbol 600000.SH --start 2023-11-01 --end 2024-03-29 --strategy-file my_strategy.py
   ```

---

## 四、目录结构

```text
a-share-quant/
├── README.md
├── requirements.txt             # 锁定依赖版本并安装本地 aquant 包（-e .）
├── pyproject.toml
├── run_demo.bat                 # Windows 一键启动脚本
├── docs/
│   ├── brief.md                 # 立项简报与硬性约束
│   ├── workflow.md              # 协作规范
│   └── reports/issue11_lowvol20/ # 两期 HTML 报表、逐股 CSV 与冻结名单
├── src/aquant/
│   ├── cli.py                   # CLI 入口（demo / fetch / backtest / pool-fetch / batch）
│   ├── config.py                # 按成交日生效的费率表与沪深主板白名单校验
│   ├── models.py                # Decimal 精确领域模型
│   ├── pools.py                 # 同花顺/东财 Top100、热门100+随机科技900 与历史沪深300 股票池拉取与校验
│   ├── runner.py                # 共用单股回测与生命周期/异常分类执行器
│   ├── selection.py             # 盘前 20 日低波动选股器（annual_lowvol20_ma_cross_v1）与基线对比验收
│   ├── batch.py                 # 串行子进程批量调度、排他锁、WAL恢复、断点续跑与离线复现
│   ├── data/
│   │   ├── schema.py            # DuckDB 表结构
│   │   ├── baostock_src.py      # BaoStock 主源适配器
│   │   ├── tencent_src.py       # 腾讯公开历史日线备用源（仅补原始价量）
│   │   ├── store.py             # 短时写锁原子入库 + read_only=True 快照读取
│   │   └── fetcher.py           # 采集与降级编排
│   ├── engine/
│   │   ├── base.py              # BacktestEngine 抽象接口
│   │   ├── rules.py             # 涨跌停边界、滑点截断、手数与零股、范围护栏
│   │   └── ledger.py            # 纯 Python 确定性日线撮合账本
│   ├── factors/
│   │   └── adjust.py            # 信号日对齐无前视连续价构造
│   ├── strategies/
│   │   ├── base.py              # 策略协议与注册表
│   │   ├── ma_cross.py          # v0.1 示例策略：MA5/MA20 交叉 + 8% 止损
│   │   └── annual_lowvol20_ma_cross.py # v0.2 盘前20日低波动选股 + ma_cross 策略
│   └── report/
│       ├── metrics.py           # 绩效指标（无成交/零波动返回 None -> 无可用值）
│       ├── html.py              # 单股离线 HTML 报告与 CSV 导出
│       ├── batch_html.py        # 批量汇总离线 HTML 与 UTF-8 CSV 报告
│       └── lowvol20_html.py     # annual_lowvol20_ma_cross_v1 对比与样本外验收 HTML / CSV 报表
└── tests/
    ├── test_tax_switch.py       # 验收 1：跨 2023-08-28 印花税切换逐分对账（29,968.60 元）
    ├── test_rules_and_div.py    # 验收 2：T+1、部分可卖、零股、停牌、封板滑点、浦发分红 321 元与范围护栏
    ├── test_no_lookahead.py     # 验收 3：逐日截断、未来扰动不变性、双拆股价格尺度一致性
    ├── test_store_and_report.py # 存储只读快照、离线复跑一致性、降级源与离线 HTML 验收
    ├── test_batch_and_pools.py  # v0.2 股票池、坏股隔离、3崩溃点恢复、超时WAL、排序与离线复现验收
    └── test_selection_and_lowvol20.py # v0.2 盘前低波动选股、HS300 池、一致断言与 HTML/CSV 交付报表测试
```

---

## 五、覆盖范围与边界声明

- **已覆盖**：
  - 沪深主板普通 A 股（`600/601/603/605.SH`、`000/001/002/003.SZ`）`2015-08-01` 及之后的单标的日线回测与批量单策略历史扫描（每只标的采用独立同额资金账本，结果不可直接相加称作组合收益）。
  - 免费股票池支持：同花顺日榜真实前 100（`ths`）、东财人气榜真实前 100（`eastmoney`）、以及 **1000 只组合池（`hot100_tech900` = 热门股 100 只 + 随机科技股 900 只）**。
- **科技股定义与固定种子抽样版本（`hot100_tech900`）**：
  - `tech_definition = sina-sw-hardtech-v1`：以新浪财经公开申万分类接口（`Market_Center.getHQNodeData` 与 `getHQNodeStockCount`）五个科技相关行业成分的沪深全板块并集作为本项目自定义的“申万硬科技代理”，包含申万一级 **电子（`sw_dz`）、计算机（`sw_jsj`）、通信（`sw_tx`）** 与申万二级 **军工电子Ⅱ（`sw2_650500`）、自动化设备（`sw2_640700`）**。该定义并非官方“科技股”认证，也不声称穷尽所有科技企业；若后续调整节点白名单须升级版本号。
  - `sampling_algorithm = py-random-sample-v1`（默认固定种子 `seed=20261211`）：先冻结热门 100（保留 `source_rank=1..100`），从科技母集中剔除与热门组重合的标的后按规范代码升序排列，再以固定种子无放回抽取 900 只（`source_rank=null`，另记 `sample_order=1..900`）。完整科技母集、计数校验与原始响应 SHA-256 哈希均冻结绑定进 `pool_id`。
  - 引擎不扩展创业板/科创板交易规则，随机组中的非主板标的在批量阶段显式记为 `skipped_scope` 并计入汇总分母，不补抽。
- **显式拦截与跳过**：创业板、科创板、北交所、ETF/指数、ST/风险警示交易日、新股上市前 5 个交易日、区间内未完整存续（核验后上市晚于首日或退市早于末日）、`2015-08-01` 之前的未核实历史费率区间、配股及除权参考价/关键权益日期缺失、以及仅含价量的降级快照，均不混入收益排名；其中范围/生命周期类在批量扫描中显式记为 `skipped` 并计入汇总分母。
- **前视偏差声明（v0.2 批量扫描）**：当前热榜/行业成分均在回测结束之后选定，用当前池回测历史区间存在事后选样与幸存者偏差，汇总报告仅作当前候选的历史特征比较，不代表历史当时可执行收益。
- **后续演进**：每日历史池快照积累（消除选池前视偏差）、创业板/科创板规则扩展、多策略参数扫描、滚动样本外回测与盘后增量更新。

## 免责

本项目仅作个人量化研究与学习工具，不构成任何投资建议。免费数据接口仅按其服务条款限频用于个人研究，真实行情数据保留在用户本机。A 股市场存在风险，历史回测表现不代表未来收益。
