# 黄金趋势回调策略配置

`config.json` 是黄金趋势回调策略的唯一研究参数入口。它只用于历史数据分析和模拟回测，`mode` 固定为 `offline_backtest`，不会登录 MT5、读取账户或提交订单。

配置分组如下：

- `data` 控制 CSV 字段、时区、重复时间、异常价格和 1/5/15 分钟周期。
- `indicators` 控制 EMA、RSI、ATR 周期。
- `regime` 控制趋势、震荡和数据不足的判定阈值。
- `signals` 控制回调距离、确认形态、RSI 过滤和下一根开盘执行规则。
- `exits` 控制 ATR/结构止损、1R 保本、分批止盈、移动止损和同 K 线成交顺序。
- `instrument` 控制黄金合约乘数、最小手数、步进、点值和账户换算。
- `costs` 控制点差、手续费、滑点和隔夜费用。
- `risk` 控制初始资金、单笔风险、最大持仓、单日亏损和连续亏损限制。
- `backtest` 控制回测区间、预热长度和参数组。
- `output` 控制交易明细、统计报告和图表输出位置。

加载配置：

```powershell
D:\Miniconda3\envs\lh-demo-0.1\python.exe -c "from config import load_config; print(load_config().model_dump())"
```

运行配置测试：

```powershell
D:\Miniconda3\envs\lh-demo-0.1\python.exe -m unittest discover -s . -p 'test_*.py'
```
