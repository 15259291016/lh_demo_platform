# MT5 + Exness Python 量化交易 Demo

这是一个最小可运行的示例：
- 连接 Exness 的 MT5 账户
- 使用 `20/50` 均线交叉生成信号
- 只在无持仓时开仓（按 `magic` 识别）
- 支持 `dry_run` 模拟下单

## 1) 环境准备

1. 已安装 **MetaTrader 5 客户端**（Windows）
2. 已有 Exness MT5 账户（真实或模拟）
3. MT5 已登录到对应账号，且交易品种在市场报价中可见

## 2) 安装依赖

```bash
pip install -r requirements.txt
```

## 3) 配置参数

复制配置模板：

```bash
copy config.example.json config.json
```

然后修改 `config.json` 中：
- `login`
- `password`
- `server`（例如 `Exness-MT5Trial` / `Exness-MT5Real...`）
- `symbol`（例如 `EURUSDm`，以你账户实际后缀为准）
- `path`（本机 `terminal64.exe` 路径）

建议初次使用 `dry_run: true`，只打印请求不真实下单。

## 4) 运行

```bash
python mt5_exness_demo.py --config config.json
```

## 风险提示

该示例仅用于学习 MT5 Python API 对接与下单流程，不构成投资建议。
实盘前请先在模拟盘充分测试。

