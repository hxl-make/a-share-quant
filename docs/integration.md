# 17 个研究 PR 的整合与复核

以 [06f3b66](https://github.com/hxl-make/a-share-quant/commit/06f3b66eb9b1e9cb59a8068a80f3882e5be64965) 为起点，按任务 [#45](https://github.com/hxl-make/a-share-quant/issues/45) 的顺序逐个保留原分支提交和合并记录。当前研究配置见[冻结说明](current_strategy.md)，每轮的取舍见[研究总结](research_summary.md)。

## 合并清单

同一文件在多个分支出现时只在第一次计数。17 个 PR 共带入 **366 份**不同的原始材料，其中 331 份在报表目录，28 篇研究说明，7 份连续回测来源资料。15 个路径被多个分支引用，对应文件内容完全相同。[逐文件清单](issue45_manifest.csv)列出来源 PR、原始 Git 对象和 SHA-256。没有因合并冲突放弃某一轮研究，也没有只保留截图的轮次。

|原 PR|分支末次提交|整合分支的合并提交|报表目录|首次计入文件数|
|---|---|---|---|---:|
|[#12](https://github.com/hxl-make/a-share-quant/pull/12)|[81063e1e](https://github.com/hxl-make/a-share-quant/commit/81063e1e49be9c9c28344e80edf99aa5220bb723)|[50aa48dd](https://github.com/hxl-make/a-share-quant/commit/50aa48dd2caa16344bca45224e65d8177d6f01da)|[issue11_lowvol20](reports/issue11_lowvol20/)|21|
|[#14](https://github.com/hxl-make/a-share-quant/pull/14)|[a414c670](https://github.com/hxl-make/a-share-quant/commit/a414c6702d337b5916af9ee7dfd4b55d09c4f259)|[a91d6796](https://github.com/hxl-make/a-share-quant/commit/a91d67969bf8275f314463649ca021bcd98edbb7)|[issue13_daily_patterns](reports/issue13_daily_patterns/)|14|
|[#16](https://github.com/hxl-make/a-share-quant/pull/16)|[6391cde6](https://github.com/hxl-make/a-share-quant/commit/6391cde6d5617b557bd7f8bb081bfe322cccc155)|[9a545d8b](https://github.com/hxl-make/a-share-quant/commit/9a545d8b003ae17a10402181361180218c7e4ffd)|[issue15_ma](reports/issue15_ma/)|14|
|[#18](https://github.com/hxl-make/a-share-quant/pull/18)|[74411e45](https://github.com/hxl-make/a-share-quant/commit/74411e45e23dedb144eda2e9e6c85abf6468fd9d)|[99a05079](https://github.com/hxl-make/a-share-quant/commit/99a05079d729a0004a2cc674887cf437a3f9e4ad)|[issue17_sentiment](reports/issue17_sentiment/)|18|
|[#20](https://github.com/hxl-make/a-share-quant/pull/20)|[212b0ed5](https://github.com/hxl-make/a-share-quant/commit/212b0ed50cb569b5d120a17b63e5cbc9811f60f9)|[8b7c0d1a](https://github.com/hxl-make/a-share-quant/commit/8b7c0d1ad037c9c5f1c8131b73f8bb7a9fc352a9)|[issue19_behavior](reports/issue19_behavior/)|15|
|[#22](https://github.com/hxl-make/a-share-quant/pull/22)|[03190c5e](https://github.com/hxl-make/a-share-quant/commit/03190c5e1b7370083bd668dba9063f74488efc73)|[72135ae5](https://github.com/hxl-make/a-share-quant/commit/72135ae51f35dd4bee5aaef922bc8b66757e92d4)|[issue21_portfolio](reports/issue21_portfolio/)|16|
|[#24](https://github.com/hxl-make/a-share-quant/pull/24)|[91a11bb9](https://github.com/hxl-make/a-share-quant/commit/91a11bb9a92d446c108aeb8a2a648c34d5539bbc)|[c76c293f](https://github.com/hxl-make/a-share-quant/commit/c76c293f06506c3d1f8b877a18ea4d1536aef8bf)|[issue23_winrate](reports/issue23_winrate/)|21|
|[#27](https://github.com/hxl-make/a-share-quant/pull/27)|[d6e8ecc2](https://github.com/hxl-make/a-share-quant/commit/d6e8ecc2484d1bbbd373acec29432b51bf60dc88)|[d4456657](https://github.com/hxl-make/a-share-quant/commit/d4456657b5669e7eb9b5a34ada0544859296a0ca)|[issue25_announcements](reports/issue25_announcements/)|24|
|[#28](https://github.com/hxl-make/a-share-quant/pull/28)|[a2b060fb](https://github.com/hxl-make/a-share-quant/commit/a2b060fbbccdf5df4088c3820e7db00ec3ad70ed)|[9c85ea16](https://github.com/hxl-make/a-share-quant/commit/9c85ea167b4269c6d42c4705c9ad046fd8f7845c)|[issue26_dual](reports/issue26_dual/)|21|
|[#30](https://github.com/hxl-make/a-share-quant/pull/30)|[7be94ae7](https://github.com/hxl-make/a-share-quant/commit/7be94ae7a23cf48918e5cdf3d9c0f76046a3cfd2)|[b57db880](https://github.com/hxl-make/a-share-quant/commit/b57db88051874c7cbd1473e1b9e689150aa7c79e)|[issue29_rotation](reports/issue29_rotation/)|21|
|[#32](https://github.com/hxl-make/a-share-quant/pull/32)|[1063f088](https://github.com/hxl-make/a-share-quant/commit/1063f088e3ce9482e5c99b205face30ebc45987a)|[f2ab5882](https://github.com/hxl-make/a-share-quant/commit/f2ab58829c24493e89af30e948128187d4e9c07b)|[issue31_strength](reports/issue31_strength/)|21|
|[#34](https://github.com/hxl-make/a-share-quant/pull/34)|[04d7f471](https://github.com/hxl-make/a-share-quant/commit/04d7f4719b5f9241cc3b39e97a0911e4657751fe)|[e3711686](https://github.com/hxl-make/a-share-quant/commit/e3711686dc803beae8867780de8e0253ae2b70c2)|[issue33_reclaim](reports/issue33_reclaim/)|33|
|[#36](https://github.com/hxl-make/a-share-quant/pull/36)|[53fbe712](https://github.com/hxl-make/a-share-quant/commit/53fbe712db246223e99ff5085d5fa1e20a4d10ed)|[1e98e34b](https://github.com/hxl-make/a-share-quant/commit/1e98e34b2ba750064be6b7380a7c9e2ba9072bb7)|[issue35_payoff](reports/issue35_payoff/)|23|
|[#38](https://github.com/hxl-make/a-share-quant/pull/38)|[b1584bb4](https://github.com/hxl-make/a-share-quant/commit/b1584bb4f1b30fbb5b1917a432522c46b923a4cc)|[cbabfc12](https://github.com/hxl-make/a-share-quant/commit/cbabfc12f60e1f7b1a1b4fcd5611da4b6c6bd10c)|[issue37_refine](reports/issue37_refine/)|22|
|[#40](https://github.com/hxl-make/a-share-quant/pull/40)|[16932901](https://github.com/hxl-make/a-share-quant/commit/169329015586ffb828c2dcc003975e736c5de1d7)|[d21f61d3](https://github.com/hxl-make/a-share-quant/commit/d21f61d39518bdae1318b3a0baf77fca58e4fd48)|[issue39_oos](reports/issue39_oos/)|20|
|[#42](https://github.com/hxl-make/a-share-quant/pull/42)|[a97022dc](https://github.com/hxl-make/a-share-quant/commit/a97022dc3812d7f57a928b7a4159ea79f1cac6bc)|[323cc294](https://github.com/hxl-make/a-share-quant/commit/323cc2943619c17fa84a27f6d142afffb71aafc1)|[issue41_years](reports/issue41_years/)|33|
|[#44](https://github.com/hxl-make/a-share-quant/pull/44)|[acac1108](https://github.com/hxl-make/a-share-quant/commit/acac110867e540817afb1dfab6571befd4018c1b)|[1862e20d](https://github.com/hxl-make/a-share-quant/commit/1862e20d733dec997b7e104538b263801204c027)|[issue43_duo](reports/issue43_duo/)|29|

## 冲突和兼容处理

- README 保留低波动验收步骤，并集中收录各轮研究入口。`.gitattributes` 合并各轮换行设置，文本按 LF 检出，截图保留原字节。
- 组合账本、反攻信号、退出和连续账户采用后期实现。#37 留下的 11 份源码摘要全部沿用，#39 和 #41 的原始校验仍执行。#11 的完整日历与会话复用放入独立适配器，低波动名单由 CLI、批处理及共用单股回测入口核验。
- #21、#29、#31 和 #35 按各自报表列输出，恢复早期命令行入口。#33 的网格可取前七名，持有天数参数与后期本金参数同位置，单独放在 [`_issue33`](../src/aquant/_issue33/) 中，防止两种含义混用。#41 和 #43 共同使用后期的连续账户逻辑。
- 定版选择 `c_weight`。均线金叉继续服务于单股 demo 和基线对照。策略自动发现测试只在临时目录写插件，避免并行回放误加载测试文件。

## 从仓库根目录复核

使用 Python 3.12，依赖按 [README](../README.md) 安装。下面的校验使用仓库材料，无须重新下载行情。

```powershell
$env:PYTHONPATH = (Resolve-Path 'src').Path
$env:PYTHONUTF8 = '1'
python -m pytest -q --basetemp="../test-$(New-Guid)"
python -m aquant.current
python tools/verify_issue45.py
foreach ($n in 13,15,17,19,21,23,25,26,29,31,33,35,37,39,41,43) {
    python "tools/verify_issue$n.py"
    if ($LASTEXITCODE -ne 0) { throw "核对失败 #$n" }
}
```

### 从本地冻结行情重算

下列命令另需对应的本地数据。快照和原始行情不纳入 Git。demo 使用已有的浦发银行快照。#37 使用 2025 和 2026 两个数据库，#39 使用独立的 2024 年快照，#41 和 #43 共用连续账户样本。各自的输入口径和路径见上表及相应[研究说明](research_summary.md)。内存紧张时，可给后两项加 `--workers 1`。

```powershell
python -m aquant --db data/aquant.duckdb demo --offline
python -m aquant.refine_study
python -m aquant.oos_study
python -m aquant.current --replay data/issue41
python -m aquant.years_study
python -m aquant.duo_study
```

### 本次验收记录

- 全量 pytest 通过 509 项。#13 至 #43 的 16 个独立核对脚本全部通过。#11 从留存的双策略批次及原扫描排除记录重新出表，14 份输出与原提交逐字节相同。未用原始 1,000 股完整批次重新取数。
- 离线 demo 覆盖 101 个交易日、5 笔成交，期末 100,299.67 元。#31 和 #35 用两年本地行情回放，26 份 CSV 和 HTML 统一换行和编码标记后与原报表相同。#33 两年共 164 个账户，28 份输出逐字节一致。
- #37、#39、#41、#43 从各自冻结输入重算，分别有 18、16、24、26 份输出与原文件逐字节相同。未重新生成静态截图。#39 仍判定 E 未通过 2024 年独立样本外验证。#41 的 E 946 个交易日权益核对一致，期末 113,684.31 元。#43 三种组合均未达到收益和回撤的双重标准。

以上验证覆盖历史复现与文件完整性。2027 年检验尚未进行，历史结果不能证明未来表现。
