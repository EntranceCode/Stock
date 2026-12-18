# 从本地归档恢复 Stock

这份归档解决两个具体问题。重新下载可能得到不同版本的数据，直接移动项目又会使清单里的绝对路径失效。先恢复已有版本，确认实验可重复，再决定要补哪些数据。

## 2026-12-18 演练

在同一台 Windows 电脑的另一目录完成。18 个已登记数据集共 14,709 项，其中 14,701 项使用绝对路径。归档共包含 26,019 个文件，另有一份归档索引。恢复后核验全部登记项的 SHA-256 与行数，读取了 000001 和 sh510300 日线，工作台能读取 2024 年四组对照、年度七组对照及三份核验报告。

使用恢复目录里的原始分区、基金报价、交易日历和公告，重新执行 [年度实验](annual-study.md)。三年七组共 138 个输出文件与原始归档哈希一致。[数据准入](data-recovery.md)仍为 13 / 18 项通过，个股缺日和涨跌停复验、ETF 成交额覆盖、财报版本及退市边界仍未通过。证券元信息的来源异常继续阻断正式回测。

## 使用顺序

在 Stock 根目录执行，使用已安装项目 data 和 research 依赖的 Python 3.11 或更高版本。以下命令用 PowerShell。只处理自己创建、可信的归档。

### 1. 固定当前批次

已有归档时直接从第 2 步开始。新建归档前先完成数据注册和准入检查，待采集、配置编辑和报告写入结束后再归档。准入检查返回 2 时请查看原因，正式回测受限的研究数据也可以保存。

```powershell
python -X utf8 -B -m hybrid_quant check-data
python -X utf8 -B scripts/evidence_archive.py create --lab-root "../A股量化系统设计" --raw-root "../data/A股数据/parquet"
```

脚本先验证登记文件，再核对归档中的内容与登记摘要，写入新文件。创建中断时留下的 `.partial` 不能用于恢复。完成后在 `backups/` 生成同名的 ZIP 和 SHA-256 文件，请成对保存。两份文件都在同一硬盘时，无法防止硬盘损坏。归档未加密，含原始数据、本机路径和历史响应，目录已加入 Git 忽略列表，切勿发布。

### 2. 在新目录恢复

把下方名称换成选定的批次。恢复需要一个尚不存在的目录。校验或写入失败时保留已写入的文件以便排查，换新目录重试。不要往现有工作目录覆盖解包。

```powershell
$archive = "backups/stock-20261218T114026Z-22a477de.zip"
$target = "backups/recovered-20261218"
python -X utf8 -B scripts/evidence_archive.py verify $archive
if ($LASTEXITCODE -ne 0) { throw "归档完整性校验失败" }
python -X utf8 -B scripts/evidence_archive.py restore $archive --to $target
if ($LASTEXITCODE -ne 0) { throw "恢复未完成" }
python -X utf8 -B scripts/evidence_archive.py drill $target
if ($LASTEXITCODE -ne 0) { throw "恢复演练未通过，请保留旧版本" }
```

恢复成功后查看 `restore-result.json`。演练结果保存在恢复目录的 `drills/<批次>/drill-result.json`。若 `changed_code` 非空，需要复查列出的本机代码变化。脚本不会替换当前的 `config/datasets.json`，也不会把恢复副本自动切换成生产数据。

### 3. 判断差异

- ZIP 外部摘要校验失败时停止使用该副本。哈希可发现意外损坏，无法证明来源可信。
- 登记项校验失败时查文件路径、内容和行数。迁移只更新恢复副本中的活动清单、关联审计报告及能匹配旧摘要的引用。ZIP 内的历史原件保持不变。原始响应、历史日志和 Parquet 内记录的旧路径仅用于追溯。
- 准入判据、明细或证据位置变化时，检查状态来源、策略阈值和历史清单。再次运行演练时会保留首次恢复的判据作为对照。
- 年度回放不一致时，先核对冻结的选股名单、输入哈希及当前代码。不要通过改写期望收益或降低准入标准消除差异。

## 边界

归档覆盖 Stock 的规范化数据、外部证据、研究输入和报告、配置、来源校验、已登记的 4,272 个原始行情文件、362 个实验仓分区和 8 份 ETF 报价。未复制整个实验仓、AlphaMaster、Python 环境或项目源码。代码仍需通过版本管理单独保留。演练使用本地 Stock 代码，未从归档执行 Python 文件。当前验证范围是 Windows 同平台迁移、登记核验、工作台读取与年度复现，尚未验证跨操作系统迁移和所有历史采集脚本的重新运行。
