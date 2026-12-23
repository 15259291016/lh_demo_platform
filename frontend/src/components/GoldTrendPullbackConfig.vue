<template>
  <section class="card research-config">
    <div class="card-header">
      <div>
        <h2>黄金趋势回调策略（离线回测）</h2>
        <p class="panel-sub">数据、指标、信号、风控、成本和回测参数</p>
      </div>
      <button class="refresh-btn" type="button" @click="load" :disabled="loading">刷新</button>
    </div>
    <p class="notice">仅用于历史数据分析和模拟回测，不连接 MT5，不自动下单。</p>
    <p v-if="error" class="error-tip">{{ error }}</p>
    <p v-if="config" class="mode-line">运行模式 <b>{{ config.mode }}</b> · 黄金品种 <b>{{ config.instrument.symbol }}</b></p>
    <div v-if="config" class="groups">
      <section v-for="(group, groupName) in editableGroups" :key="groupName" class="config-group">
        <h3>{{ groupLabels[groupName] || groupName }}</h3>
        <div class="fields">
          <label v-for="(value, key) in group" :key="key" class="field">
            <span>{{ fieldLabels[key] || key }}</span>
            <input v-if="typeof value === 'boolean'" v-model="config[groupName][key]" type="checkbox" />
            <input v-else-if="typeof value === 'number'" v-model.number="config[groupName][key]" type="number" step="any" />
            <input v-else-if="key === 'start_date' || key === 'end_date'" v-model="config[groupName][key]" type="date" />
            <textarea v-else-if="Array.isArray(value) || (value && typeof value === 'object')" v-model="jsonFields[`${groupName}.${key}`]" rows="3" />
            <input v-else v-model="config[groupName][key]" type="text" />
          </label>
        </div>
      </section>
    </div>
    <div class="save-row">
      <span class="save-note">保存时由后端校验配置格式和参数范围。</span>
      <button class="save-btn" type="button" @click="save" :disabled="saving">
        {{ saving ? '保存中…' : '保存回测配置' }}
      </button>
    </div>
  </section>
</template>

<script setup>
import axios from 'axios'
import { computed, onMounted, ref } from 'vue'
import { failText, showToast } from '../utils/toast'

const api = axios.create({ baseURL: '/api/exness/research/gold-trend-pullback', timeout: 15000 })
const config = ref(null)
const jsonFields = ref({})
const error = ref('')
const loading = ref(false)
const saving = ref(false)
const groupLabels = {
  data: '数据和周期', indicators: '技术指标', regime: '市场状态', signals: '入场信号',
  exits: '止损和止盈', instrument: '合约规格', costs: '交易成本', risk: '资金管理',
  backtest: '回测设置', output: '回测输出',
}
const fieldLabels = {
  timezone: '统一时区', timestamp_column: '时间列', required_columns: '必需字段', volume_column: '成交量列',
  duplicate_timestamps: '重复时间处理', missing_ohlc: '缺失 OHLC 处理', reject_negative_prices: '拒绝非正价格',
  source_timeframe: '输入周期', trend_timeframe: '趋势周期', entry_timeframe: '入场周期',
  ema_fast_period: 'EMA 快线周期', ema_slow_period: 'EMA 慢线周期', ema_slope_lookback: 'EMA 斜率回看',
  rsi_period: 'RSI 周期', atr_period: 'ATR 周期', consolidation_ema_distance_atr: '震荡 EMA 距离 ATR',
  consolidation_slope_atr: '震荡斜率 ATR', minimum_history_bars: '最少历史 K 线', pullback_distance_atr: '回调距离 ATR',
  swing_lookback: '摆动点回看', support_resistance_lookback: '支撑阻力回看', enabled_confirmations: '启用确认形态（JSON 数组）',
  wick_body_ratio: '影线/实体比例', rsi_filter: 'RSI 过滤', allow_long: '允许做多', allow_short: '允许做空',
  execution: '成交时点', atr_stop_multiplier: 'ATR 止损倍数', stop_buffer_atr: '结构止损缓冲 ATR',
  maximum_stop_atr: '最大止损 ATR', first_target_r: '第一止盈 R', second_target_r: '第二止盈 R',
  move_to_breakeven_at_r: '保本触发 R', first_target_close_fraction: '第一目标平仓比例',
  trailing_atr_multiplier: '移动止损 ATR 倍数', exit_on_reverse_regime: '反向趋势退出', same_bar_stop_first: '同 K 线止损优先',
  symbol: '品种', contract_multiplier: '合约乘数', minimum_volume: '最小手数', volume_step: '手数步进', point_size: '点大小',
  point_value_account_currency: '点值（账户货币）', account_currency: '账户货币', account_currency_per_quote_currency: '计价货币换算率',
  spread_points: '点差（点）', commission_per_lot_per_side: '单边每手手续费', slippage_points: '滑点（点）',
  overnight_fee_per_lot_per_day: '每日隔夜费/手', charge_overnight_fee: '计入隔夜费', initial_capital: '初始资金',
  risk_per_trade: '单笔风险比例', max_open_positions: '最大持仓数', max_daily_loss: '单日最大亏损比例',
  max_consecutive_losses: '最大连续亏损次数', start_date: '开始日期', end_date: '结束日期', warmup_bars: '预热 K 线数量',
  parameter_sets: '参数对比组（JSON）', report_path: '报告路径', trades_path: '交易明细路径', chart_path: '图表路径', show_plot: '显示图表',
}
const editableGroups = computed(() => Object.fromEntries(
  Object.entries(config.value || {}).filter(([key, value]) => key !== 'mode' && key !== 'strategy_name' && value && typeof value === 'object' && !Array.isArray(value)),
))

async function load() {
  loading.value = true
  error.value = ''
  try {
    const { data } = await api.get('/config')
    config.value = data.config
    jsonFields.value = {}
    for (const [groupName, group] of Object.entries(editableGroups.value)) {
      for (const [key, value] of Object.entries(group)) {
        if (Array.isArray(value) || (value && typeof value === 'object')) jsonFields.value[`${groupName}.${key}`] = JSON.stringify(value, null, 2)
      }
    }
  } catch (e) {
    error.value = failText(e?.response?.data?.detail ?? e.message)
  } finally {
    loading.value = false
  }
}

async function save() {
  const payload = structuredClone(config.value)
  try {
    for (const [path, raw] of Object.entries(jsonFields.value)) {
      const [groupName, key] = path.split('.')
      payload[groupName][key] = JSON.parse(raw)
    }
  } catch {
    error.value = '字段中的 JSON 数组或对象格式无效'
    return
  }
  saving.value = true
  error.value = ''
  try {
    const { data } = await api.put('/config', payload)
    config.value = data.config
    await load()
    showToast('ok', '黄金趋势回测配置已保存')
  } catch (e) {
    error.value = failText(e?.response?.data?.detail ?? e.message)
    showToast('fail', error.value)
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.research-config { border-color: rgba(56, 189, 248, .3); }
.panel-sub { margin: 3px 0 0; color: #94a3b8; font-size: 12px; }
.notice { color: #7dd3fc; font-size: 12px; }
.mode-line { color: #94a3b8; font-size: 12px; }
.mode-line b { color: #7dd3fc; }
.groups { display: grid; gap: 12px; }
.config-group { padding: 12px; border: 1px solid rgba(148, 163, 184, .18); border-radius: 8px; }
.config-group h3 { margin: 0 0 10px; color: #cbd5e1; font-size: 14px; }
.fields { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.field { display: grid; gap: 5px; align-content: start; color: #94a3b8; font-size: 12px; }
.field input:not([type='checkbox']), .field textarea { width: 100%; box-sizing: border-box; padding: 7px 8px; color: #e2e8f0; background: #081225; border: 1px solid rgba(148, 163, 184, .25); border-radius: 6px; }
.field input[type='checkbox'] { justify-self: start; accent-color: #38bdf8; }
.field textarea { resize: vertical; font: 11px/1.45 'IBM Plex Mono', monospace; }
@media (max-width: 850px) { .fields { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) { .fields { grid-template-columns: 1fr; } }
</style>
