# 因子实验仓与 Stock 的分工

本仓维护 `eval/ic.py` 的因子定义、`eval/causal_research.py` 的时点特征和选股假设，以及 `verify/` 的独立复核。账户、现金分红、ETF 面板、轮动和四组对照由 [Stock 0.3.2](https://github.com/EntranceCode/Stock/tree/93ecc26d17c77f8e14571aa95cbf689b42e023ab) 维护。旧脚本保留命令行入口，调用同一 Python 包。原始行情、账户密钥、个人持仓与本机快照均不上传。

## 环境与升级

`python -m pip install -r requirements.txt` 安装锁定提交的核心包及实验环境。该命令需要 Git。新环境使用 Python 3.13。离线开发时，已装好其他依赖的环境可运行 `python -m pip install --no-deps ../Stock`，应先确认本地 Stock 与锁定提交一致。每次升级核心包，先跑两仓测试，再用原始数据复核，最后更新依赖版本。禁止从任意相邻目录自动装载未经确认的代码。

## 从同一个快照复现

在 Stock 项目目录按[共享账户与快照说明](https://github.com/EntranceCode/Stock/blob/93ecc26d17c77f8e14571aa95cbf689b42e023ab/docs/shared-research.md)构建快照。在本仓根目录使用下列 PowerShell 命令。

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
