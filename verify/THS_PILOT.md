# 同花顺官方接口小样本试用

2026-12-14。独立验证入口，不修改 collect/collect.py、data/raw、因子参数或既有研究报告。

已实测网络可达：未带密钥的历史日线请求返回 HTTP 200，业务 code=2003（Missing X-api-key）。这仅证明认证要求与连通性，不能据此认定已经取得行情或验证账号权限。7 项离线检查通过。

## 配置凭据

在官方 https://fuyao.aicubes.cn/admin/ 创建 Key。不要粘贴到聊天或代码中。在项目根目录的 PowerShell 执行以下命令，通过隐藏输入保存到当前 Windows 用户环境变量：

```powershell
& .\verify\configure_ths_key.ps1
```

也可以通过 Windows 的“编辑账户的环境变量”新建 `HITHINK_FINANCE_API_KEY`。探测器同时支持进程变量和 Windows 用户变量，不需要重启 Codex。配置助手只在人工运行时写用户变量，探测器只读凭据，不输出或保存 Key。

## 执行探测

```powershell
& .\.venv\Scripts\python.exe -B verify\ths_probe.py
& .\.venv\Scripts\python.exe -B -m unittest discover -s verify -p test_ths_probe.py -v
```

正常股600000、停牌候选600027、分红候选600519、制度切换区间300750及退市股600001/600068，共6组固定请求，每组尝试取未复权与后复权日线。可用 `--cases delisted_recent` 只补测600068，避免重复请求。停牌/分红只是待验证样本标签，不把缺日推定为停牌。未查询ETF、财务、更正版本或分红支付日期，不下载全市场包。

每次写入唯一 `data/provider_pilots/ths/<运行ID>/`：HTTP实体响应、参数、采集时点、SHA-256、规范化JSON及报告。仅核对所选股票在本地已有年分区中的共同日期，不把差异自动覆盖进旧库。两源交易日差集也保留。后复权只检验日期对齐与正比例，不宣称收益连续性已经通过。

HTTP 200与业务成功分别检查；缺少/无效凭据时首个请求即停止（退出码2）；网络失败及样本错误保留失败类型；失败和空响应不能当成历史不存在。请求不自动跟随重定向，避免把自定义认证头转给其它主机；若响应回显 Key，会脱敏并明确记录，响应头只保留非凭据白名单。

前收盘、换手率、停牌、ST、涨跌停价及历史可用时间不由价量字段猜测，统一保留 null。本试用始终 `backtest_ready=false`；任何成功都不会自动切换研究库或沿用旧绩效结论。

接口依据：https://github.com/Hithink-Tech-Org/Financial-API/blob/main/docs/api/a-share/prices.md

## 已完成的首轮实跑

本机Key已成功认证。4组价量样本合计取得549条未复权和549条后复权记录，其中600027的232个共同日期与本地价量在容差内一致；另外三组本地无共同日期，未宣称独立验证。两只退市样本均返回Unknown thscode，覆盖未解决。600027的10个缺行日期在本地明确标记停牌。详细结果与证据哈希见[首轮结果](../reports/ths_pilot_20261214.md)及同名JSON。
