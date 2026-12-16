# 2024 年个股与 ETF 轮动试验

初始资金 20,000 元，2024 年 1 月 2 日至 12 月 31 日共 242 个交易日。四组使用相同日期、资金和次日开盘成交规则。每组在自己的账户内共享现金，保留整手约束、应收和费用。原始行情和 PDF 留在本地。

| 预算方案 | 期末净值（元） | 年度变化 | 最大回撤幅度 | 日均股票 / ETF / 现金 | 成交费用（元） |
| --- | ---: | ---: | ---: | --- | ---: |
| 纯股票 | 21105.56 | +5.53% | 26.66% | 77.28% / 0 / 22.72% | 50.00 |
| 纯 ETF | 19232.29 | −3.84% | 15.43% | 0 / 66.43% / 33.55% | 46.11 |
| 股票与 ETF 各半 | 19882.36 | −0.59% | 9.72% | 23.61% / 32.90% / 43.48% | 85.00 |
| 股票与现金各半 | 20257.56 | +1.29% | 8.86% | 23.48% / 0 / 76.52% | 35.00 |

日均权重另有少量应收股利和四舍五入差异。股票预算减半后每个标的只有 1,000 元，3 只不足一手，剩余 7 只在两组内逐日股数一致。年内 4 个月 ETF 信号为空仓。混合组比相同股票加现金少 375.20 元，最大回撤幅度多约 0.86 个百分点。降低股票预算和现金占比差异会影响比较。仅凭这年不能认定轮动有效或已实现长期回撤目标。

## 固定规则与验证

- 复用[上次已核对的股票决策](../reports/causal/20261215T113203Z_a2635e0e/size_decisions.json)，完整校验行情分区与决策归档，纯股票逐日账本必须相同。股票不在月度换仓时重配。
- 仅覆盖上海市场 510050、510300、510500、512100。腾讯与新浪未复权报价逐日对比，2023-09-01 至 2024-12-31 共 1,288 条 OHLC 与 BaoStock 日历对齐。缺日、价格冲突及异常日线阻止比较。仅根据有效日线假定正常交易，未独立验证盘中停牌和成交深度。
- 月首交易日收盘计算 60 个交易日含息收益。每日因子为（收盘价＋当日每份除息额）除以前收，连乘后排名。选取正收益最高者，平分取最小代码，都不为正则留现金。次交易日开盘按固定订单执行。持仓分红只在发放日收盘转为可用现金。
- 分红依据为上交所披露的[上证50预热期公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2023-11-20/510050_20231120_P91K.pdf)、[沪深300公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2024-01-11/510300_20240111_QQFV.pdf)、[中证500公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2024-05-10/510500_20240510_LM77.pdf)和[上证50年度公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2024-11-25/510050_20241125_J74G.pdf)。使用[股票 ETF 的交易单位和价格精度](https://www.sse.com.cn/assortment/fund/etf/question/)，情景假设为 10% 价格带、佣金万三且最低 5 元、ETF 卖出税率为零。未模拟滑点或卖出补缴红利税。
- [汇总](../reports/hybrid/20261215T120126Z_3d26f9c0/summary.json)和[信号](../reports/hybrid/20261215T120126Z_3d26f9c0/signals.json)配有订单、成交、逐日持仓、费用和输入哈希。独立审计按股票原始行情与新浪 ETF 开收盘价重算，4 组共 968 个账户日核对通过。年度试验受固定样本和事后选池影响，保留 backtest_ready=false。

## 历史数据覆盖

[五个时点的名单对照](../reports/local_overlap/046b11bd7169/result.json)使用沪深 60、68、00、30 前缀。2024-01-02 名单 5,097 只，缓存 949 只，本地文件可额外覆盖 3,211 只，两边都缺 937 只。年末相应为 5,122、934、3,269 和 919 只。名单只作诊断，缺记录不能推断退市或停牌。

本地 time 按千秒时间戳还原日期。2024 年 217,971 条重叠活跃日线在 0.0001 元容差内价格一致。按[每日覆盖表](../reports/hybrid/20261215T120126Z_3d26f9c0/daily_coverage.json)隔离 3,274 个代码的 784,174 条候选日线，无重复导入。仅保留日期、代码和 OHLC，暂缺可靠成交额、复权、历史状态与披露版本。候选区与 data/raw 分开，未改变任何策略输入。

## 复现

先按[共享核心说明](stock-core.md)安装依赖。已有 Stock 快照时，可直接使用 `python eval/run_hybrid.py --snapshot <路径>`，无需重新采集行情。

在项目根目录使用原行情、上轮股票归档及已核对的分红原件。数据采集会创建新目录，请将下列变量替换为各入口实际打印的路径。新浪接口返回滚动窗口，历史区间滚出窗口后请使用已保存且通过哈希检查的数据。若名单采集超时，可用已保存的 calendar.json 和同目录下已完成的名单，输出会列出实际覆盖日期。

```powershell
python eval/dividends.py
python collect/history_2024.py
python eval/etf_data.py
$historyDir = 'data/history_2024/4c637b620e52'
$fundDir = 'data/etf_2024/cfe09f08c82e'
$stocksDir = 'D:\vscode\data\A股数据\parquet\stocks'
python collect/compare_local_history.py $stocksDir "$historyDir/calendar.json"
python collect/audit_local_prices.py $stocksDir "$historyDir/history.json" "$historyDir/local_dates.json"
python collect/stage_local_prices.py $stocksDir "$historyDir/local_dates.json"
python eval/run_hybrid.py --history "$historyDir/history.json" --funds $fundDir --local-dates "$historyDir/local_dates.json"
python verify/audit_hybrid.py --run reports/hybrid/20261215T120126Z_3d26f9c0 --history "$historyDir/history.json" --funds $fundDir
python -B -m unittest discover -s verify -p 'test_*.py'
```

本地行情核对与候选提取为可选步骤。没有本地导出时可省略这三条命令及 --local-dates。已有 local_dates.json 时直接复用。下一步优先核实候选区的成交额、复权与状态，再固定规则扩展到独立年份并加入相同预算的宽基持有对照。
