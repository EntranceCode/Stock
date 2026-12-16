# 共享研究账户与 2024 年对照实验

`Stock` 维护数据接口、交易规则、账户、策略运行、风控与工作台。[astock-factor-lab](https://github.com/EntranceCode/astock-factor-lab) 维护因子配方、选股假设、实验设计与独立复核。实验仓安装指定提交构建的 `stock-hybrid-quant` 包。主仓不导入实验仓的 Python 模块，也无须运行 AlphaMaster。

## 数据和执行边界

| 环节 | 唯一维护位置 | 接口与限制 |
| --- | --- | --- |
| 价量因子和年度入选名单 | 实验仓 `eval/ic.py`、`eval/causal_research.py` | 收盘时已知的特征生成目标权重。空缺名额保留现金 |
| 行情和公司行动 | 主仓 `market_inputs.py`、`etf_data.py`、`dividends.py` | 校核原始分区、ETF 双源价格、公告及交易日。仅将冻结对照需要的字段放入快照 |
| 账户 | 主仓 `accounting.Account` | 两个入口共用整手定量、资金检查、成交入账、T+1 可卖量、应收及收盘估值。除息前持仓享有红利，支付日或之后首个交易日收盘才释放现金 |
| 正式规则与研究假设 | 主仓 `backtest.py` 和 `replay.py` | 前者要求已核验的交易元数据，按容量、滑点和风险配置下单。后者复现研究假设，费用按分取整，失败卖单重试，失败买单过期。两个适配器保留各自的订单政策 |
| 研究组合 | 主仓 `research.py` | 个股年度目标，ETF 每月首个交易日按过去 60 个交易日总回报排序，得分非正时留现金。月度轮动仅处理 ETF |
| 复核与查看 | 实验仓 `verify/compare_stock.py`、主仓工作台 | 独立复算现金、持仓、分红与净值。概览只展示与快照匹配、文件校验通过的研究归档 |

## 本地复现

使用 Python 3.11 或更新版本。以下 PowerShell 在主仓根目录运行。首次构建需要实验仓既有的原始分区、已审核个股归档、巨潮公告、ETF 证据和历史日历。示例目录对应本次验收，其他环境可替换。

```powershell
python -m pip install ".[research]"
$lab = "D:\vscode\A股量化系统设计"
$history = "$lab\data\history_2024\4c637b620e52"
$funds = "$lab\data\etf_2024\cfe09f08c82e"
$snapshot = python -m hybrid_quant.research build --root $lab --history "$history\history.json" --funds $funds --local-dates "$history\local_dates.json"
$run = python -m hybrid_quant.research replay --snapshot $snapshot
python "$lab\verify\compare_stock.py" --run $run --history "$history\history.json" --funds $funds
python -m hybrid_quant serve --port 8765
```

已有快照时，只需将 `$snapshot` 指向该文件并执行 `replay`。重放不读原始分区或实验仓代码。独立复核仍要读取原始行情及公告。省略 `--local-dates` 可以生成无逐日覆盖诊断的快照，此时可使用 `verify/audit_hybrid.py` 对账，完整历史比对要求覆盖表和原始输入一致。

- `data/research/<SHA-256>.json` 存储 `stock.research.2024.v1` 快照。重复构建校验同名文件，拒绝覆盖。校验同时比对已复核的交易输入摘要，改写行情并重新命名也会被拒绝。新年份或配方需要单独验收并发布新的实验契约。
- `reports/research/<运行编号>/` 存放 4 组账户流水、信号、敞口、覆盖诊断、参数和校验清单。快照及逐笔报告默认仅保留在本地。在[工作台概览](http://127.0.0.1:8765/#overview)查看最近一次通过校验的报告。
- 正式数据准入继续由 `python -m hybrid_quant check-data` 判定。研究快照的 `backtest_ready` 固定为 `false`，不会补写注册表，也不会打开正式回测或券商交易权限。

## 迁移验收

对照实验使用[原个股归档](https://github.com/EntranceCode/astock-factor-lab/tree/863e3545b39161d806c5c42d003d27c7e1cdd4c1/reports/causal/20261215T113203Z_a2635e0e)和[原四组报告](https://github.com/EntranceCode/astock-factor-lab/tree/863e3545b39161d806c5c42d003d27c7e1cdd4c1/reports/hybrid/20261215T120126Z_3d26f9c0)。2024 年 242 个交易日，初始资金每组 20,000 元，固定 10 只个股和 4 只 ETF。以下数字用于定位实现差异。

| 目标预算 | 成交笔数 | 期末净值（元） | 最大回撤 |
| --- | ---: | ---: | ---: |
| 个股 | 10 | 21,105.56 | 26.66% |
| ETF | 8 | 19,232.29 | 15.43% |
| 个股 50% + ETF 50% | 17 | 19,882.36 | 9.72% |
| 个股 50% + 现金 50% | 7 | 20,257.56 | 8.86% |

本次快照为 `45f14b456fe1275d6b7028c6058cc6a535d2349559e7c5985321d6f55ee95379`。33 个结果文件的 JSON 内容与归档一致，配置与清单单独核验。实验仓用原始开收盘价和公告重新核验 968 条日终账户记录、42 笔成交。个股因子另从原始行情重新计算，名单、成交、7 笔税前分红及日终净值均匹配。

固定样本、单年回顾、历史行业与退市覆盖不足、交易限制和费用假设、递延红利税未建模，均限制结论。混合组期末净值比同等个股预算加现金低 375.20 元。该样本无法证明 ETF 轮动改善组合，也无法确认长期回撤目标。

## 复用归档中的风控改进

从 2026-12-07 归档选用单标的仓位缓冲、每日应减仓数量统计和期末估值价格。主仓 `RiskConfig(cap_buffer=0.98)` 可将目标上限压至硬上限的 98%，实际违规仍按原硬上限检查。默认值为 1.0，保留主仓公开版行为。冻结的四组对照维持原始预算和订单政策。归档中的两年历史实验仍需其原始数据才能复跑。