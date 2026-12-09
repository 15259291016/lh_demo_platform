<template>
  <section class="card donchian-panel">
    <div class="card-header">
      <div>
        <h2>唐奇安严格突破</h2>
        <span class="panel-sub">gold_donchian · 独立策略、独立配置</span>
      </div>
      <div class="head-actions">
        <span class="run-badge" :class="running ? 'on' : 'off'">{{ running ? '运行中' : '已停止' }}</span>
        <button class="refresh-btn" type="button" @click="load()">刷新</button>
      </div>
    </div>

    <p v-if="error" class="error-tip">{{ error }}</p>

    <div class="rule-box">
      <strong>严格规则（不含其他指标过滤）</strong>
      <p>
        只看已收盘 K 线：收盘价上破前 {{ draft.donchian_period || 20 }} 根最高价 → 做多；
        下破前 {{ draft.donchian_period || 20 }} 根最低价 → 做空。
      </p>
      <p>
        同向信号不重复开仓；反向信号先平仓再按同一信号反手。没有 EMA / RSI / MACD / ATR、
        箱体、成交量、时段、冷却或固定止盈止损。启动与改参数后不追溯历史信号。
      </p>
      <p class="risk-note">
        手数在「风控 → 手数设置」里按本策略单独配置；当前默认 0.01 手。
        单日止盈止损在「风控」页按本策略单独配置（下方实时显示启用状态）。
      </p>
    </div>

    <div class="config-grid" v-if="view">
      <label>
        <span>品种</span>
        <input v-model.trim="draft.symbol" type="text" />
        <em>MT5 中的实际合约名</em>
      </label>
      <label>
        <span>周期</span>
        <select v-model="draft.timeframe">
          <option v-for="tf in timeframes" :key="tf" :value="tf">{{ tf }}</option>
        </select>
        <em>一根新K线收盘后判定一次</em>
      </label>
      <label>
        <span>唐奇安长度</span>
        <input v-model.number="draft.donchian_period" type="number" min="2" max="200" step="1" />
        <em>2–200 根；默认 20，整数</em>
      </label>
      <label>
        <span>扫描间隔</span>
        <input v-model.number="draft.loop_seconds" type="number" min="0.2" max="60" step="0.2" />
        <em>0.2–60 秒，不影响信号口径</em>
      </label>
      <label>
        <span>允许滑点</span>
        <input v-model.number="draft.deviation" type="number" min="0" max="500" step="1" />
        <em>0–500 point；只影响成交，不产生信号</em>
      </label>
      <label>
        <span>下单模式</span>
        <button class="mode-btn" :class="draft.dry_run ? 'dry' : 'live'" type="button" @click="toggleMode">
          {{ draft.dry_run ? '模拟运行（不下真单）' : '真实下单（危险）' }}
        </button>
        <em>运行中可直接热切换；切真实需二次确认</em>
      </label>
    </div>

    <div class="save-row">
      <span v-if="dirty" class="dirty-tip">● 有未保存修改</span>
      <span class="save-note">保存后策略下一轮热生效；运行中也能切换模拟/真实（切真实需二次确认）。</span>
      <button class="save-btn" type="button" @click="save" :disabled="saving">
        {{ saving ? '保存中…' : '保存' }}
      </button>
    </div>

    <div v-if="view" class="meta-row">
      <span>Magic <b>{{ view.config.magic }}</b></span>
      <span>配置更新 {{ view.config.updated_at || '尚未保存' }}</span>
      <span>
        单日风控：
        <b v-if="risk.enabled" class="risk-on">已启用 · 止盈 {{ risk.target }} USD / 止损 {{ risk.stop }} USD</b>
        <b v-else class="risk-off">关闭</b>
      </span>
      <span class="auto-sync-tip">每 15 秒自动同步</span>
    </div>
  </section>
</template>

<script setup>
import axios from 'axios'
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useExnessStore } from '../stores/exness'
import { failText, showToast } from '../utils/toast'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })
const exness = useExnessStore()
const view = ref(null)
const error = ref('')
const saving = ref(false)
const loading = ref(false)
const timeframes = ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1']
const keys = ['symbol', 'timeframe', 'donchian_period', 'loop_seconds', 'deviation', 'dry_run']
const draft = ref({})
const risk = reactive({ enabled: false, target: '', stop: '' })
let pollTimer = null

const running = computed(() => Boolean(exness.strategies?.gold_donchian?.running))
const dirty = computed(() => {
  if (!view.value?.config) return false
  return keys.some((k) => draft.value[k] !== view.value.config[k])
})

function syncDraft() {
  const c = view.value?.config || {}
  draft.value = Object.fromEntries(keys.map((k) => [k, c[k]]))
}

async function load(silent = false) {
  if (!silent) loading.value = true
  error.value = ''
  const editing = dirty.value
  try {
    const { data } = await api.get('/donchian/config')
    view.value = data
    if (!saving.value && !editing) syncDraft()
  } catch (e) {
    error.value = failText(e?.response?.data?.detail ?? e.message)
  } finally {
    loading.value = false
  }
}

function toggleMode() {
  if (!draft.value.dry_run) {
    draft.value = { ...draft.value, dry_run: true }
    return
  }
  const ok = window.confirm(
    '⚠️ 真实下单会向 MT5 发送实际买卖订单，可能造成真实资金亏损。\n\n' +
    '运行中切换会立即生效，无需重启。请确认当前没有非本策略预期的持仓，且品种与手数正确。\n\n确认继续切换到真实下单吗？'
  )
  if (!ok) return
  draft.value = { ...draft.value, dry_run: false }
}

function validate() {
  if (!String(draft.value.symbol || '').trim()) return '品种不能为空'
  if (!timeframes.includes(draft.value.timeframe)) return '周期不支持'
  const period = Number(draft.value.donchian_period)
  if (!Number.isInteger(period) || period < 2 || period > 200) return '唐奇安长度必须是 2–200 的整数'
  const loop = Number(draft.value.loop_seconds)
  if (!(loop >= 0.2 && loop <= 60)) return '扫描间隔必须在 0.2–60 秒之间'
  const deviation = Number(draft.value.deviation)
  if (!Number.isInteger(deviation) || deviation < 0 || deviation > 500) return '滑点必须是 0–500 的整数'
  return ''
}

async function save() {
  const invalid = validate()
  if (invalid) {
    showToast('fail', invalid)
    return
  }
  if (!draft.value.dry_run) {
    const wasDry = Boolean(view.value?.config?.dry_run)
    if (wasDry) {
      const ok = window.confirm(
        '⚠️ 再次确认：保存后策略将在下一轮巡检开始真实下单（运行中无需重启）。\n\n' +
        `品种 ${draft.value.symbol} · ${draft.value.timeframe} · N=${draft.value.donchian_period}。\n` +
        '确认保存吗？'
      )
      if (!ok) return
    }
  }
  saving.value = true
  error.value = ''
  try {
    const payload = {
      symbol: String(draft.value.symbol).trim(),
      timeframe: draft.value.timeframe,
      donchian_period: Number(draft.value.donchian_period),
      loop_seconds: Number(draft.value.loop_seconds),
      deviation: Number(draft.value.deviation),
      dry_run: Boolean(draft.value.dry_run),
    }
    if (!payload.dry_run) {
      payload.allow_live = true
      payload.live_confirmation = 'LIVE'
    }
    const { data } = await api.post('/donchian/config', payload)
    view.value = data
    syncDraft()
    showToast('ok', payload.dry_run
      ? '保存成功，策略下一轮按新参数模拟运行'
      : '保存成功；真实下单已启用，运行中下一轮巡检生效，请再次核对账户')
  } catch (e) {
    const msg = failText(e?.response?.data?.detail ?? e.message)
    error.value = msg
    showToast('fail', msg)
  } finally {
    saving.value = false
  }
}

async function loadRisk() {
  try {
    const { data } = await api.get('/risk/daily')
    const item = (data.strategies || []).find((s) => s.name === 'gold_donchian')
    if (item) {
      risk.enabled = Boolean(item.enabled)
      risk.target = item.target_usd ?? item.target ?? 0
      risk.stop = item.stop_usd ?? item.stop ?? 0
    }
  } catch {
    /* 风控状态读取失败不打断面板，保留上次值 */
  }
}

onMounted(() => {
  load()
  loadRisk()
  pollTimer = setInterval(() => {
    if (!saving.value) {
      load(true)
      loadRisk()
    }
  }, 15000)
})

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<style scoped>
.donchian-panel { border-color: rgba(244, 114, 182, 0.28); }
.panel-sub { display: block; margin-top: 2px; font-size: 11px; color: #64748b; }
.head-actions { display: flex; align-items: center; gap: 8px; }
.run-badge { padding: 2px 8px; border-radius: 999px; font-size: 11px; }
.run-badge.on { color: #4ade80; background: rgba(34, 197, 94, 0.12); }
.run-badge.off { color: #94a3b8; background: rgba(148, 163, 184, 0.1); }
.rule-box {
  margin: 8px 0 12px; padding: 10px 12px; border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.22); background: rgba(15, 23, 42, 0.48);
  font-size: 12px; color: #cbd5e1; line-height: 1.65;
}
.rule-box strong { color: #f9a8d4; }
.rule-box p { margin: 4px 0 0; }
.risk-note { color: #fbbf24; }
.config-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
.config-grid label {
  display: flex; flex-direction: column; gap: 5px; padding: 9px 10px;
  border: 1px solid rgba(148, 163, 184, 0.2); border-radius: 8px; background: rgba(15, 23, 42, 0.35);
}
.config-grid label > span { font-size: 12px; color: #94a3b8; }
.config-grid input, .config-grid select {
  width: 100%; padding: 5px 7px; border: 1px solid #334155; border-radius: 5px;
  background: #0b1220; color: #e2e8f0;
}
.config-grid em { font-style: normal; font-size: 11px; color: #64748b; }
.mode-btn {
  width: 100%; padding: 6px 8px; border-radius: 6px; cursor: pointer; font-size: 12px;
}
.mode-btn.dry { color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.55); background: rgba(56, 189, 248, 0.1); }
.mode-btn.live { color: #fb7185; border: 1px solid rgba(244, 63, 94, 0.6); background: rgba(244, 63, 94, 0.12); }
.save-row { display: flex; align-items: center; gap: 10px; margin-top: 12px; }
.dirty-tip { color: #fbbf24; font-size: 12px; white-space: nowrap; }
.save-note { flex: 1; font-size: 11px; color: #64748b; }
.save-btn {
  min-width: 76px; padding: 6px 14px; border-radius: 6px; cursor: pointer;
  color: #e2e8f0; background: #0ea5e9; border: 1px solid #38bdf8;
}
.save-btn:disabled { opacity: 0.6; cursor: wait; }
.meta-row { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 8px; font-size: 11px; color: #64748b; }
.meta-row .risk-on { color: #fbbf24; font-weight: 600; }
.meta-row .risk-off { color: #64748b; font-weight: 600; }
.auto-sync-tip { color: #475569; }
@media (max-width: 900px) { .config-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) { .config-grid { grid-template-columns: 1fr; } }
</style>
