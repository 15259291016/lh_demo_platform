<template>
  <section class="card">
    <div class="card-header">
      <h2>账户级总亏损熔断</h2>
      <span class="pill" :class="view?.locked ? 'danger' : (view?.enabled ? 'ok' : 'muted')">
        {{ view?.locked ? '已熔断' : (view?.enabled ? '监控中' : '未启用') }}
      </span>
    </div>

    <p class="hint">
      账户级风控<b>优先于所有策略级风控</b>：汇总全部策略的已实现 + 浮动盈亏，触及阈值即锁定<b>所有策略禁止新开仓</b>。
      默认<b>只拦新仓，绝不自动平仓</b>；锁定后须人工解除，重启策略不会绕过。金额单位 USD，principal_pct 模式按当日账户本金百分比计算。
    </p>

    <p v-if="error" class="error-tip">{{ error }}</p>

    <div v-if="view?.locked" class="lock-banner">
      <b>账户已熔断</b>
      <div class="lock-reason">{{ view.lock?.reason }}</div>
      <div class="lock-meta">
        触发于 {{ view.lock?.at }} · 已实现 {{ fmt(view.lock?.realized) }} · 浮动 {{ fmt(view.lock?.floating) }} USD
      </div>
      <button class="resume-btn" :disabled="busy" @click="onResume">
        {{ busy ? '处理中…' : '人工解除熔断' }}
      </button>
      <span class="resume-tip">解除仅放行新开仓，不影响任何现有持仓</span>
    </div>

    <div class="grid" v-if="view">
      <label class="field">
        <span>启用熔断</span>
        <input v-model="draft.enabled" type="checkbox" />
      </label>
      <label class="field">
        <span>计算方式</span>
        <select v-model="draft.mode" :disabled="!draft.enabled">
          <option value="principal_pct">按本金百分比</option>
          <option value="usd">按固定金额(USD)</option>
        </select>
      </label>
      <label class="field">
        <span>日亏损限额 <em>{{ draft.mode === 'principal_pct' ? '%' : 'USD' }}</em></span>
        <input v-model.number="draft.daily_loss_limit" type="number" min="0" step="0.1" :disabled="!draft.enabled" />
        <small v-if="draft.mode === 'principal_pct' && view.aggregates?.principal > 0">
          = {{ (view.aggregates.principal * Number(draft.daily_loss_limit || 0) / 100).toFixed(2) }} USD
        </small>
      </label>
      <label class="field">
        <span>最大浮亏 <em>{{ draft.mode === 'principal_pct' ? '%' : 'USD' }}</em></span>
        <input v-model.number="draft.max_floating_loss" type="number" min="0" step="0.1" :disabled="!draft.enabled" />
      </label>
      <label class="field">
        <span>最大连亏笔数</span>
        <input v-model.number="draft.max_consecutive_losses" type="number" min="0" step="1" :disabled="!draft.enabled" />
      </label>
      <label class="field">
        <span>人工解除后才恢复</span>
        <input v-model="draft.manual_resume_required" type="checkbox" :disabled="!draft.enabled" />
      </label>
    </div>

    <div v-if="view?.aggregates" class="agg">
      当前汇总：已实现 <b>{{ fmt(view.aggregates.realized) }}</b> · 浮动 <b>{{ fmt(view.aggregates.floating) }}</b> ·
      日初本金 <b>{{ fmt(view.aggregates.principal) }}</b> USD
    </div>

    <div class="foot-actions">
      <span v-if="dirty" class="dirty-dot">● 有未保存修改</span>
      <button class="refresh-btn" :disabled="busy" @click="load">刷新</button>
      <button class="refresh-btn primary" :disabled="busy || !dirty" @click="onSave">
        {{ busy ? '保存中…' : '保存' }}
      </button>
    </div>

    <div v-if="view?.audit_tail?.length" class="audit">
      <h3>最近审计</h3>
      <div v-for="(a, i) in [...view.audit_tail].reverse()" :key="i" class="audit-row">
        {{ a.at }} · {{ a.resumed ? '人工解除' : '触发' }} · {{ a.reason || a.resume_note || '-' }}
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import axios from 'axios'
import { failText, showToast } from '../utils/toast'

const api = axios.create({ baseURL: '/api/exness/risk/account', timeout: 20000 })
const view = ref(null)
const draft = ref({})
const error = ref('')
const busy = ref(false)

function fmt(v) {
  const n = Number(v || 0)
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)}`
}

function syncDraft() {
  const c = view.value?.config || {}
  draft.value = {
    enabled: !!c.enabled,
    mode: c.mode || 'principal_pct',
    daily_loss_limit: Number(c.daily_loss_limit ?? 0),
    max_floating_loss: Number(c.max_floating_loss ?? 0),
    max_consecutive_losses: Number(c.max_consecutive_losses ?? 0),
    manual_resume_required: c.manual_resume_required !== false,
  }
}

const dirty = computed(() => {
  if (!view.value) return false
  const c = view.value.config || {}
  return draft.value.enabled !== !!c.enabled
    || draft.value.mode !== (c.mode || 'principal_pct')
    || Number(draft.value.daily_loss_limit) !== Number(c.daily_loss_limit ?? 0)
    || Number(draft.value.max_floating_loss) !== Number(c.max_floating_loss ?? 0)
    || Number(draft.value.max_consecutive_losses) !== Number(c.max_consecutive_losses ?? 0)
    || draft.value.manual_resume_required !== (c.manual_resume_required !== false)
})

async function load() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  const editing = dirty.value
  try {
    const { data } = await api.get('')
    view.value = data
    if (!editing) syncDraft()
  } catch (e) {
    error.value = e?.response?.data?.detail ?? e.message
  } finally {
    busy.value = false
  }
}

async function onSave() {
  busy.value = true
  error.value = ''
  try {
    const { data } = await api.post('', { config: draft.value })
    view.value = data
    syncDraft()
    const triggered = data?.evaluation?.triggered
    showToast(triggered ? 'ok' : 'ok',
      triggered ? '配置已保存，当前盈亏已触发账户熔断' : '账户熔断配置已保存')
  } catch (e) {
    error.value = e?.response?.data?.detail ?? e.message
    showToast('fail', `保存失败：${failText(error.value)}`)
  } finally {
    busy.value = false
  }
}

async function onResume() {
  if (!window.confirm('确认人工解除账户熔断？解除后所有策略将允许新开仓，请确认风险已复核。')) return
  busy.value = true
  error.value = ''
  try {
    await api.post('/resume', { note: '前端人工解除' })
    showToast('ok', '账户熔断已解除')
    await load()
  } catch (e) {
    error.value = e?.response?.data?.detail ?? e.message
    showToast('fail', `解除失败：${failText(error.value)}`)
  } finally {
    busy.value = false
  }
}

let timer = null
onMounted(async () => {
  await load()
  timer = setInterval(() => {
    if (document.visibilityState === 'visible' && !dirty.value) load()
  }, 15000)
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.pill { padding: 2px 10px; border-radius: 10px; font-size: 12px; }
.pill.ok { color: #4ade80; border: 1px solid rgba(74,222,128,.4); }
.pill.danger { color: #f87171; border: 1px solid rgba(248,113,113,.5); background: rgba(248,113,113,.08); }
.pill.muted { color: #94a3b8; border: 1px solid rgba(148,163,184,.35); }
.hint { margin: 4px 0 12px; font-size: 12px; line-height: 1.7; color: #94a3b8; }
.error-tip { font-size: 12px; color: #f87171; }
.lock-banner { padding: 12px 14px; margin-bottom: 14px; border-radius: 8px; border: 1px solid rgba(248,113,113,.45); background: rgba(248,113,113,.07); }
.lock-banner b { color: #f87171; }
.lock-reason { margin-top: 6px; font-size: 13px; }
.lock-meta { margin-top: 4px; font-size: 12px; color: #94a3b8; }
.resume-btn { margin-top: 10px; padding: 5px 14px; border-radius: 8px; border-color: #f87171; color: #fecaca; background: transparent; cursor: pointer; }
.resume-btn:disabled { opacity: .5; }
.resume-tip { margin-left: 10px; font-size: 11px; color: #64748b; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px 16px; }
.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #cbd5e1; }
.field em { color: #fbbf24; font-style: normal; }
.field small { color: #64748b; font-size: 11px; }
.field input[type=number], .field select { background: rgba(15,23,42,.9); color: #e2e8f0; border: 1px solid rgba(148,163,184,.35); border-radius: 8px; padding: 5px 8px; }
.field input[type=checkbox] { width: 16px; height: 16px; }
.agg { margin-top: 12px; font-size: 12px; color: #94a3b8; }
.agg b { color: #e2e8f0; }
.foot-actions { display: flex; justify-content: flex-end; align-items: center; gap: 8px; margin-top: 14px; }
.dirty-dot { font-size: 12px; color: #fbbf24; }
.refresh-btn { min-width: 64px; padding: 5px 12px; border-radius: 8px; border: 1px solid rgba(148,163,184,.35); background: transparent; color: #e2e8f0; cursor: pointer; }
.refresh-btn.primary { border-color: #38bdf8; color: #e0f2fe; }
.refresh-btn:disabled { opacity: .5; cursor: default; }
.audit { margin-top: 16px; border-top: 1px solid rgba(148,163,184,.15); padding-top: 10px; }
.audit h3 { font-size: 13px; margin: 0 0 8px; }
.audit-row { font-size: 11px; color: #94a3b8; padding: 3px 0; }
</style>
