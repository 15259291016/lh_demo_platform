# 策略版本管理

给每个策略做**可记录、可回退**的版本快照，解决过去"一个 commit 混四个策略、代码回退了配置没跟上"的问题。

## 一个版本包含什么

| 类别 | 内容 | 回退时 |
|---|---|---|
| 代码 | 策略 `.py` 完整拷贝 | 整体覆盖 |
| 静态配置 | daily_risk / lot_size / trade_sl_tp 中**该策略那一节** | 只覆盖该节，不动其他策略 |
| 参数节 | setting.json 中该策略配置节（已脱敏，无账号密码） | 合并回去 |
| 独立配置 | guard.json / score_gate.json / donchian.json | 整体覆盖 |
| 元数据 | 时间、说明、git commit、每个文件 sha256、共享模块 hash | — |

**不进版本、回退时原样保留**：连胜倍率 momentum、评分流水 scores.jsonl、PID 文件、当日风控 lock、箱体持仓对、唐奇安 state。它们是真实交易历史和运行态，不该被回退抹掉。

共享模块 `strategies/common/*.py` 只记录 hash、不自动回退，避免改一个策略时误伤其他策略；`show` 会提示它与版本记录是否一致。

目录结构：
```
versions/
  config.json              # 声明每个策略管哪些文件（单一数据源，新增策略改这里）
  registry.json            # 版本索引：各策略有哪些版本、最后保存的是哪个（active ≠ 当前运行配置）
  <策略>/vNNN/
    manifest.json          # 元数据 + 文件清单 + sha256
    files/                 # 快照内容
```

## 命令

均在**项目根目录**执行：`python tools/strategy_version.py <命令>`

```bash
# 列出版本（* 表示最后保存/回退到的版本；下面会显示当前配置是否与之一致）
python tools/strategy_version.py list
python tools/strategy_version.py list gold_trade

# 保存当前状态为一个新版本（--note 必填，写清楚改了什么）
python tools/strategy_version.py save gold_trade --note "降低手数上限到0.2"

# 查看某版本详情 / 当前状态
python tools/strategy_version.py show gold_trade v001
python tools/strategy_version.py show gold_trade current

# 对比两个版本（current 可代表当前工作区）
python tools/strategy_version.py diff gold_trade v001 current

# 回退（详见下方流程）
python tools/strategy_version.py rollback gold_trade v001 --dry-run          # 先预演
python tools/strategy_version.py rollback gold_trade v001                    # 真实回退（停策略+重启）
python tools/strategy_version.py rollback gold_trade v001 --no-restart       # 只回退文件，不动进程
```

四个策略名：`gold_trade`（黄金快攻）、`gold_box_hedge`（箱体对冲）、`gold_donchian`（唐奇安）、`gold_score_gate`（评分门槛）。

## 回退流程（原子化）

1. **备份当前状态**为新的 `vNNN`，注记"回退 X 之前"——回错也能再退回来
2. **停策略**（调后端 API；`--no-restart` 可跳过）
3. **整体覆盖**代码+配置（瞬时状态不动）
4. **语法检查**，失败立即报错并提示从备份还原，不留半成品
5. **重启策略并核对** running / stale / identity 状态

安全闸：`--dry-run` 预演、真下单环境二次确认（输入 yes）、`--yes` 跳过确认仅用于脚本化、覆盖前自动备份、语法检查兜底。

## 使用约定

- **改配置前先 save 一个版本**，写下说明。这样任何时候都能退回已知可用状态。
- **回退前先 `diff ... current <目标版本>`**，看清会改哪些文件，避免回错方向。
- **回退默认会停/启策略**。若策略正持仓，停启后由策略自行接管原仓位——这是正常行为。
- 本工具**不自动 git commit/push**（遵循项目约定）；版本快照是本地文件。需要纳入版本库时由你决定何时提交。
- 新增策略时，在 `config.json` 的 `strategies` 下加一项，声明它的 code / sections / sensitive / whole 文件即可。
