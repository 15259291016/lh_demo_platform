# USOIL 15 分钟状态预测策略（演示版）

预测未来 15 分钟属于 **拉升 / 洗盘 / 下跌**，并据此做多 / 做空 / 不动。

当前状态：**演示版，且建模可行性已被证伪**。链路（取数 → 特征 → 预测 → 决策 →
预测vs实际回填）已全部打通，预测器是**占位规则，不是模型**——占位实现不允许下真实订单。

> **重要**：2026-12-18 实测证明本策略的建模前提不成立——15 分钟方向在 USOILm 上是
> 随机游走（AUC 0.514），无法覆盖点差成本（需胜率 52.1%，实测上限 50.2%）。
> **不应再朝"训练出可盈利的三分类模型"投入。** 详见 [`MODELING_FINDINGS.md`](./MODELING_FINDINGS.md)。
> 本目录当前的价值是**工程链路参考**（取数、因果特征、预测vs实际闭环、安全约定），
> 而不是可上线的策略。

## 目录

| 文件 | 作用 |
|---|---|
| `usoil_regime_15m.py` | 策略主程序：连 MT5、取数、决策、状态上报 |
| `labels.py` | 三分类标签口径（离线训练与线上必须共用） |
| `features.py` | 因果特征（只用信号K线及之前的数据） |
| `predictor.py` | 预测器接口 + 占位实现 + 真实模型接入约定 |
| `MODELING_FINDINGS.md` | **建模可行性实测结论：原定路线不可行的完整证据** |
| `strategies/common/usoil_regime_config.py` | 运行时热加载配置（`runtime/usoil_regime_15m.json`） |

## 运行

```powershell
# 离线自测，不连 MT5
python usoil_regime_15m.py --selftest

# 连 MT5 跑一轮后退出（只读 + 虚拟持仓，不发订单）
python usoil_regime_15m.py --once

# 持续运行
python usoil_regime_15m.py
```

## 安全约定

* 默认 `dry_run=True`，只维护虚拟持仓，不发真实订单。
* 切真实下单需同时提交 `allow_live=True` 与 `live_confirmation="LIVE"`。
* **非 dry_run 下使用占位预测器会直接拒绝启动**，避免占位规则被当成模型上线。
* 只用已收盘K线：`rates[-1]` 是未收盘K线，一律丢弃。
* 数据陈旧保护：最新已收盘K线距今超过 `max_staleness_minutes`（默认 5 分钟）则拒绝决策。
  终端在 `login()` 后重同步历史时会返回陈旧快照，这个保护就是为它准备的。
* 实单开仓要求服务器硬 SL/TP 有效，否则拦截（不允许无保护裸奔）。

## 标签口径

互斥判定，命中即返回：

1. **拉升**：净涨幅 ≥ `label_rally_min` 且 路径效率 ≥ `label_eff_min`
2. **下跌**：净跌幅 ≥ `label_decline_min` 且 路径效率 ≥ `label_eff_min`
3. **洗盘**：区间高度 ≤ `label_band`
4. **ambiguous**：其余情况。训练时应**丢弃**，不要硬塞进洗盘。

路径效率 = |净位移| / Σ|相邻收盘价差|，衡量涨得是否干脆。

## 接入真实模型

训练侧落盘（必须带 `feature_names`，加载时会校验顺序）：

```python
import joblib
from features import FEATURE_NAMES

joblib.dump({"model": clf, "feature_names": list(FEATURE_NAMES)},
            "runtime/models/usoil_15m.joblib")
```

要求模型对象实现 `predict_proba(X)`，并带 `classes_`（值域覆盖 `labels.CLASSES`）。

然后改配置：

```json
{"predictor": "model", "model_path": "runtime/models/usoil_15m.joblib"}
```

加载失败会**直接报错、拒绝启动**，绝不静默退回占位规则。

## 预测 vs 实际

每根新K线的预测写入 `runtime/usoil_regime_15m_predictions.jsonl`；
15 分钟窗口走完后自动回填 `realized_label` 与 `hit`。
这份日志就是后续评估模型质量的现成数据集。

## 尚未接入（下一步）

* 后端注册：`backend/strategy_identity.py` 的 `SECTION_TO_STRATEGY` 加映射；
  或走 `runtime/strategy_registry.json` 平台注册。
* 账户级风控：目前只接了 `daily_risk.get_lock` 读取，尚未接 `trade_sl_tp` 的单笔风控巡检。

## 数据量说明（修正早期误判）

早期结论"9 点档仅 54 个窗口、拉升样本 3 个"是**把范围限定在每日 9 点 1 小时**所致。
实测 USOILm M1 全量 100,010 根（2026-09-08 起 101 天），**不重叠 15 分钟窗口 6,651 个**。
样本量从来不是瓶颈——真正的问题是标签里没有方向信息。

终端 `MaxBars=100000` 封顶，`copy_rates_range` 跨大区间会返回 0，需**逐日分段拉取**。
