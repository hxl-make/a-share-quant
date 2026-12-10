# A股本地量化交易策略软件（aquant）

在个人电脑上本地运行的 A 股量化策略研究与回测软件。

- **零费用**：全部采用免费数据源（BaoStock 主源 + 腾讯不复权历史日线备用），不购买任何付费数据或服务。
- **本地优先**：原始日线、交易日历、公司行为与冻结快照全部存储在本地单个 DuckDB 文件中，断网可用同一快照精确复现回测。
- **A 股规则与防作弊**：纯 Python 确定性日线账本（`Decimal` 分厘对账），内置 T+1、开盘涨跌停封板判定 + 法定区间滑点截断、100 股一手买 / 零股尾数整笔卖出（不可拆分）、按成交日生效的费率表（2015-08-01 起核实，含 2022-04-29 沪深过户费减半、2023-08-28 印花税减半与最低 5 元佣金）、除权除息登记/到账分离与交易所参考价口径、以及严格无前视偏差的信号日对齐价格窗口。

> **当前版本：v0.1**（沪深主板普通 A 股单标的日线回测闭环；v0.1–v0.2 只做研究回测，不做自动实盘下单）。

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

# 运行三组核心回归与对账验收测试
pytest -v
```

生成的离线报告与 CSV 明细默认保存在 `reports/` 目录（单文件 HTML，零外链依赖，断网可直接打开）。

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
│   └── workflow.md              # 协作规范
├── src/aquant/
│   ├── cli.py                   # CLI 入口（demo / fetch / backtest）
│   ├── config.py                # 按成交日生效的费率表与沪深主板白名单校验
│   ├── models.py                # Decimal 精确领域模型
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
│   │   └── ma_cross.py          # v0.1 示例策略：MA5/MA20 交叉 + 8% 止损
│   └── report/
│       ├── metrics.py           # 绩效指标（无成交/零波动返回 None -> 无可用值）
│       └── html.py              # 单文件离线 HTML 报告与 CSV 导出
└── tests/
    ├── test_tax_switch.py       # 验收 1：跨 2023-08-28 印花税切换逐分对账（29,968.60 元）
    ├── test_rules_and_div.py    # 验收 2：T+1、部分可卖、零股、停牌、封板滑点、浦发分红 321 元与范围护栏
    ├── test_no_lookahead.py     # 验收 3：逐日截断、未来扰动不变性、双拆股价格尺度一致性
    └── test_store_and_report.py # 存储只读快照、离线复跑一致性、降级源与离线 HTML 验收
```

---

## 五、v0.1 覆盖范围与边界声明

- **已覆盖**：沪深主板普通 A 股（`600/601/603/605.SH`、`000/001/002/003.SZ`）`2015-08-01` 及之后的单标的日线回测（沪深过户费自 `2015-08-01` 起统一按成交金额 `0.002%` 双向收取、`2022-04-29` 起减半至 `0.001%`；印花税自 `2023-08-28` 起卖方由 `0.1%` 减半至 `0.05%`）。
- **显式拦截**：创业板、科创板、北交所、ETF/指数、ST/风险警示交易日、新股上市前 5 个交易日、`2015-08-01` 之前的未核实历史费率区间、配股及除权参考价/关键权益日期缺失、以及仅含价量的降级快照，均会明确报错并中止正式回测。
- **规划至 v0.2**：多标的历史股票池（含退市股重建）、RSI 策略、参数扫描、滚动样本外回测、盘后增量定时任务与历史板块规则变迁表。

## 免责

本项目仅作个人量化研究与学习工具，不构成任何投资建议。免费数据接口仅按其服务条款限频用于个人研究，真实行情数据保留在用户本机。A 股市场存在风险，历史回测表现不代表未来收益。
