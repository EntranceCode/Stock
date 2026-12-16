# 因子实验仓与 Stock 的分工

本仓维护 `eval/ic.py` 的因子定义、`eval/causal_research.py` 的时点特征和选股假设，以及 `verify/` 的独立复核。账户、现金分红、ETF 面板、轮动、四组对照和年度七组对照由 [Stock 0.4.0](https://github.com/EntranceCode/Stock/tree/9de135fc0e0cea756e1e1de794a870777b1c9f99) 维护。旧脚本保留命令行入口，调用同一 Python 包。原始行情、账户密钥、个人持仓与本机快照均不上传。

## 环境与升级

`python -m pip install -r requirements.txt` 安装锁定提交的核心包及实验环境。该命令需要 Git。新环境使用 Python 3.13。离线开发时，已装好其他依赖的环境可运行 `python -m pip install --no-deps ../Stock`，应先确认本地 Stock 与锁定提交一致。每次升级核心包，先跑两仓测试，再用原始数据复核，最后更新依赖版本。禁止从任意相邻目录自动装载未经确认的代码。

## 从同一个快照复现

在 Stock 项目目录按[共享账户与快照说明](https://github.com/EntranceCode/Stock/blob/9de135fc0e0cea756e1e1de794a870777b1c9f99/docs/shared-research.md)构建快照。在本仓根目录使用下列 PowerShell 命令。

```powershell
$snapshot = "../Stock/data/research/45f14b456fe1275d6b7028c6058cc6a535d2349559e7c5985321d6f55ee95379.json"
$history = "data/history_2024/4c637b620e52/history.json"
$funds = "data/etf_2024/cfe09f08c82e"
$result = python eval/run_hybrid.py --snapshot $snapshot
if ($LASTEXITCODE -ne 0) { throw "回放失败" }
$run = $result[0]
python verify/compare_stock.py --run $run --history $history --funds $funds
python -B -m unittest discover -s verify -p 'test_*.py'
```

旧的 `--history`、`--funds`、`--local-dates` 参数仍可从本地证据构建快照。新实验可用 `eval/run_causal.py` 生成目标、运行共享账户并封存因子和核心源码，随后用 `verify/audit_causal_run.py` 复核。归档中的 `eval/dividends_2024.json` 保留为原实验输入，运行时校验使用 Stock 包内目录。两者一致性由自动化测试检查。

## 验收范围

- `verify/compare_stock.py` 锁定原四组实验清单的 SHA-256，核对原始输入和情景配置，逐一比较 33 个结果文件的 JSON 内容。改写日志并重新计算文件哈希仍会被发现。
- `verify/audit_hybrid.py` 从原始股票行情、ETF 价格和公告复算成交、费用、可用现金、应收、持仓、估值和回撤。它不调用 Stock 的账户计算函数。完整比对需要原实验的覆盖诊断，缺少本地日期表时可单独运行该审计。
- [迁移核对记录](stock-parity.json)中的 4 组共 968 条日终记录与 42 笔成交均已核对。单年固定样本的 `backtest_ready` 仍为 `false`。复现一致只能说明实现保留了原实验行为。

## 年度七组对照

[Stock 年度研究方法与结果](https://github.com/EntranceCode/Stock/blob/9de135fc0e0cea756e1e1de794a870777b1c9f99/docs/annual-study.md)列出数据要求、费用假设及逐年对照。[年度核对记录](annual-audit.json)绑定核心提交、已发布摘要的哈希、复核脚本以及逐组核对结果。三个年度都已有开发记录，封存的交易日数为零。

1. 本仓的 `eval/annual_selection.py` 使用历史分区、既有时点因子与每年首个收盘截面，核对三个年度的选股名单及原始分区摘要。每年种子重置为 7。
2. Stock 使用同一批选股结果，核对原始 PDF、交易日和双源行情，生成年度报告。每年本金 20,000 元，分别比较留现金、固定轮动、动态轮动、四只 ETF 各自买入持有。
3. `verify/audit_annual.py` 独立读取经校验的原始开收盘价和分红目录。它按除息日红利再投资份额重算每月 60 日总回报，核对正分入选和空仓。再独立逐笔复算现金、费率、持仓、应收、收盘估值、回撤与每只基金的损益。它不调用 Stock 的计算函数。订单产生逻辑、公告原文释义和全市场覆盖仍需单独检查。

在本仓根目录运行以下命令，假设已激活本仓虚拟环境，且两仓都有对应的原始数据。下方仅使用指明的 Stock 目录读取证据，回放使用依赖中锁定的安装包。

```powershell
$stock = (Resolve-Path "../Stock").Path
python eval/annual_selection.py --check "$stock/hybrid_quant/annual_selection.json"
if ($LASTEXITCODE -ne 0) { throw "选股或分区已改变" }
$run = python -B -m hybrid_quant.annual --lab-root . --evidence "$stock/data/research/annual" --out "$stock/reports/research/annual"
if ($LASTEXITCODE -ne 0) { throw "年度回放失败" }
python verify/audit_annual.py --run $run --stock-root $stock --lab-root .
if ($LASTEXITCODE -ne 0) { throw "核对失败" }
```

仅克隆两个仓库时，可直接运行上方的离线单元测试。真实数据回放还需要本机历史分区、ETF 归档和公告证据，原始数据未上传。
