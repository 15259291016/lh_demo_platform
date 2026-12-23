import { reactive, ref } from 'vue'
import axios from 'axios'

// 内置兜底显示名；平台注册表的 name 会覆盖同名项（用户改了显示名立即同步）
export const STRATEGY_LABELS = reactive({
  gold_trade: '黄金快攻',
  gold_box_hedge: '箱体对冲',
  gold_donchian: '唐奇安严格突破',
  gold_score_gate: '评分门槛实验',
  gold_trade_guard: '黄金快攻护栏版',
  usoil_volrisk: 'USOIL 阶段记忆+振幅法',
  causal_law: '因果律',
  grid: '顺势网格',
  btc_trade: 'BTC主策略',
  btc_scalp: 'BTC剥头皮',
  manual: '手动下单',
  unknown: '未知来源',
})

// 平台注册的策略清单（含内置），供成交筛选下拉等复用；注册表拉取后填充
export const registeredStrategies = ref([])

// 记录由注册表注入的键，刷新时先清掉旧键（注销策略后显示名要回退/消失）
const injectedKeys = new Set()

export function registerStrategyLabels(map, strategies) {
  if (map && typeof map === 'object') {
    for (const k of injectedKeys) delete STRATEGY_LABELS[k]
    injectedKeys.clear()
    for (const [id, label] of Object.entries(map)) {
      if (id && label) {
        STRATEGY_LABELS[id] = label
        injectedKeys.add(id)
      }
    }
  }
  if (Array.isArray(strategies)) {
    registeredStrategies.value = strategies.map((s) => ({
      id: s.id,
      name: s.name,
      builtin: !!s.builtin,
    }))
  }
}

// 从注册表重新拉取显示名与清单；注册/编辑/注销后调用即可在当前会话即时生效
// 注册表 API 不需要 MT5 登录，任何页面都能安全调用
export async function refreshStrategyLabels() {
  try {
    const { data } = await axios.get('/api/strategy-registry', { timeout: 10000 })
    const rows = Array.isArray(data?.strategies) ? data.strategies : []
    const map = {}
    for (const s of rows) if (s.id && s.name) map[s.id] = s.name
    registerStrategyLabels(map, rows)
    return rows
  } catch (e) {
    // 注册表读取失败不影响主流程，显示名回退为内置兜底 / 策略 id
    return []
  }
}

export function strategyLabel(name) {
  return STRATEGY_LABELS[name] || name || '未知'
}
