<template>
  <section class="card overview">
    <div class="card-header">
      <h2>今日概览</h2>
      <button class="refresh-btn" :disabled="loading" @click="load()">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>

    <p v-if="error" class="error-tip">{{ error }}</p>
    <p v-if="risk?.data_ready === false" class="empty-tip">今日盈亏暂不可用，正在等待后台数据。</p>
    <p v-else-if="risk?.data_stale" class="empty-tip">当前显示上次成功读取的盈亏。</p>
    <p v-if="risk?.summary_stale" class="empty-tip">{{ pnlSummary ? '成交统计显示上次成功读取的结果。' : '成交统计暂不可用，正在等待后台数据。' }}</p>

    <div class="kpi-row">
      <div class="kpi">
        <span class="kpi-label">账户净值</span>
        <b class="kpi-value">{{ fmt(account?.equity) }}</b>
        <em class="kpi-sub">余额 {{ fmt(account?.balance) }} · 可用 {{ fmt(account?.margin_free) }}</em>
      </div>
      <div class="kpi" :class="sign(realized)">
        <span class="kpi-label">今日已实现</span>
        <b class="kpi-value">{{ risk?.data_ready === false ? '—' : fmtPnl(realized) }}</b>
        <em class="kpi-sub">{{ tradeCount ?? '—' }} 笔已平仓</em>
      </div>
      <div class="kpi" :class="sign(floating)">
        <span class="kpi-label">当前浮动</span>
        <b class="kpi-value">{{ risk?.data_ready === false ? '—' : fmtPnl(floating) }}</b>
        <em class="kpi-sub">{{ positionCount }} 个持仓</em>
      </div>
      <div class="kpi" :class="sign(total)">
        <span class="kpi-label">今日合计</span>
        <b class="kpi-value">{{ risk?.data_ready === false ? '—' : fmtPnl(total) }}</b>
        <em class="kpi-sub">止盈目标 {{ risk?.data_ready === false ? '—' : fmt(targetTotal) }}</em>
      </div>
    </div>

    <!-- 手动与策略营收：精简版，完整表格在「策略」页 -->
    <div class="risk-block" v-if="pnlRows.length">
      <div class="block-title">手动与策略营收 <em>今日净盈亏（含手续费滑点）</em></div>
      <div class="pnl-head">
        <span>合计 <b :class="totalPnl >= 0 ? 'up' : 'down'">{{ fmtPnl(totalPnl) }}</b></span>
        <span class="hint">{{ totalClosed }} 笔平仓 · 胜率 {{ totalWinRate }}%</span>
      </div>
      <div v-for="r in pnlRows" :key="r.name" class="pnl-row">
        <span class="pnl-name" :class="{ 'is-manual': r.name === 'manual' }">{{ r.label }}</span>
        <span class="pnl-net" :class="r.net >= 0 ? 'up' : 'down'">{{ fmtPnl(r.net) }}</span>
        <span class="hint">{{ r.closed }} 笔 · 胜率 {{ r.win_rate }}%</span>
      </div>
    </div>
    <div class="risk-block" v-else-if="pnlSummary">
      <div class="block-title">手动与策略营收</div>
      <p class="empty-tip">今日暂无平仓成交</p>
    </div>

    <div class="risk-block" v-if="risk?.data_ready !== false && riskRows.length">
      <div class="block-title">单日风控进度</div>
      <div v-for="r in riskRows" :key="r.name" class="risk-row">
        <div class="risk-head">
          <span class="risk-name">
            <i class="dot" :class="r.dotClass" />{{ r.label }}
          </span>
          <span class="risk-num">
            <b :class="r.pnlClass">{{ fmtPnl(r.total) }}</b>
            <em>/ {{ fmt(r.target_usd) }}</em>
          </span>
        </div>
        <div class="bar">
          <div class="bar-fill" :class="r.barClass" :style="{ width: r.pct + '%' }" />
        </div>
        <div class="risk-foot">
          <span class="badge" :class="r.badgeClass">{{ r.badge }}</span>
          <span class="hint">
            {{ r.gap > 0 ? `距止盈还差 ${fmt(r.gap)} USD · 已完成 ${r.pct}%` : '已达止盈目标' }}
          </span>
        </div>
      </div>
    </div>

    <div class="risk-block" v-if="strategyRows.length">
      <div class="block-title">策略运行状态</div>
      <div v-for="s in strategyRows" :key="s.name" class="strat-row">
        <span class="strat-name">{{ s.label }}</span>
        <span class="badge" :class="s.badgeClass">{{ s.badge }}</span>
        <span class="strat-meta">最近信号 {{ s.lastSignal || '—' }}</span>
        <span class="strat-meta">最近活动 {{ s.lastLog || '—' }}</span>
      </div>
    </div>
  </section>
</template>

<script setup>
import axios from 'axios'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useExnessStore } from '../stores/exness'
import { strategyLabel } from '../utils/strategyLabels'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })
const exness = useExnessStore()

const risk = ref(null)
const loading = ref(false)
const error = ref('')
let timer = null
let requestPending = false

const pnlSummary = ref(null)
const pnlRows = computed(() => {
  const list = pnlSummary.value?.strategies || []
  // manual 置顶，其余按净盈亏降序；显示名走注册表（与全局一致）
  return [...list].sort((a, b) => {
    if (a.name === 'manual') return -1
    if (b.name === 'manual') return 1
    return Number(b.net || 0) - Number(a.net || 0)
  }).map((s) => ({
    name: s.name,
    label: strategyLabel(s.name),
    net: Number(s.net || 0),
    closed: Number(s.closed || 0),
    win_rate: Number(s.win_rate || 0),
  }))
})
const totalPnl = computed(() => Number(pnlSummary.value?.totals?.net || 0))
const totalClosed = computed(() => Number(pnlSummary.value?.totals?.closed || 0))
const totalWinRate = computed(() => Number(pnlSummary.value?.totals?.win_rate || 0).toFixed(1))

const account = computed(() => exness.account)
const positionCount = computed(() => (exness.positions || []).length)

const rows = computed(() => risk.value?.strategies || [])
const realized = computed(() => sum(rows.value, 'realized'))
const floating = computed(() => sum(rows.value, 'floating'))
const total = computed(() => realized.value + floating.value)
const targetTotal = computed(() => sum(rows.value, 'target_usd'))

function sum(list, key) {
  return list.reduce((acc, r) => acc + Number(r[key] || 0), 0)
}

const tradeCount = computed(() => risk.value?.closed_trades ?? null)

const strategyRows = computed(() => {
  const list = exness.strategies || {}
  return Object.entries(list).map(([name, s]) => {
    const stale = s.running && s.stale
    return {
      name,
      label: strategyLabel(name),
      badge: !s.running ? '已停止' : stale ? '无响应' : '运行中',
      badgeClass: !s.running ? 'badge-stop' : stale ? 'badge-warn' : 'badge-ok',
      lastSignal: (s.last_signal_at || '').slice(11, 19),
      lastLog: (s.last_log_at || '').slice(11, 19),
    }
  })
})

// 进度条与状态：>=80% 视为接近触发，已锁定直接红
const riskRows = computed(() =>
  rows.value.map((r) => {
    const t = Number(r.target_usd || 0)
    const v = Number(r.total || 0)
    const pct = t > 0 ? Math.max(0, Math.min(100, Math.round((v / t) * 100))) : 0
    const locked = !!r.locked
    const near = pct >= 80 && !locked
    return {
      ...r,
      pct,
      gap: t - v,
      pnlClass: v >= 0 ? 'up' : 'down',
      dotClass: !r.running ? 'off' : locked ? 'stop' : 'on',
      barClass: locked ? 'stop' : near ? 'warn' : 'ok',
      badge: locked ? '已锁定' : !r.enabled ? '未启用' : near ? '接近止盈' : '正常',
      badgeClass: locked ? 'badge-stop' : !r.enabled ? 'badge-off' : near ? 'badge-warn' : 'badge-ok',
    }
  }),
)

function fmt(v) {
  const n = Number(v || 0)
  return n.toFixed(2)
}
function fmtPnl(v) {
  const n = Number(v || 0)
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)} USD`
}
function sign(v) {
  const n = Number(v || 0)
  return n > 0 ? 'up-card' : n < 0 ? 'down-card' : ''
}

async function load() {
  if (requestPending) return
  requestPending = true
  loading.value = true
  error.value = ''
  try {
    const daily = await api.get('/risk/daily', { params: { include_summary: true } })
    risk.value = daily.data
    pnlSummary.value = daily.data?.pnl_summary || null
  } catch (e) {
    error.value = e?.response?.data?.detail ?? e.message
  } finally {
    requestPending = false
    loading.value = false
  }
}

onMounted(() => {
  load()
  let elapsed = 0
  timer = setInterval(() => {
    elapsed += 3
    if (document.visibilityState !== 'visible' || requestPending) return
    if (risk.value?.refreshing || risk.value?.summary_refreshing || elapsed >= 15) {
      elapsed = 0
      load()
    }
  }, 3000)
})

onBeforeUnmount(() => clearInterval(timer))

defineExpose({ reload: load })
</script>

<style scoped>
.kpi-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.kpi {
  border: 1px solid rgba(148, 163, 184, 0.25);
  border-radius: 10px;
  padding: 12px 14px;
  background: rgba(15, 23, 42, 0.55);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.kpi.up-card { border-color: rgba(34, 197, 94, 0.35); background: rgba(34, 197, 94, 0.07); }
.kpi.down-card { border-color: rgba(244, 63, 94, 0.35); background: rgba(244, 63, 94, 0.07); }
.kpi-label { font-size: 12px; color: #94a3b8; }
.kpi-value { font-size: 20px; font-variant-numeric: tabular-nums; }
.kpi-sub { font-style: normal; font-size: 11px; color: #64748b; }

.risk-block { margin-top: 16px; }
.block-title { font-size: 12px; color: #94a3b8; margin-bottom: 10px; }
.block-title em { font-style: normal; font-weight: 400; color: #64748b; margin-left: 6px; }

/* 手动与策略营收（精简版） */
.pnl-head {
  display: flex; justify-content: space-between; align-items: baseline;
  padding: 8px 10px; margin-bottom: 6px; border-radius: 8px;
  background: rgba(148, 163, 184, 0.08); font-size: 12px; color: #94a3b8;
}
.pnl-head b { font-size: 15px; margin-left: 4px; font-variant-numeric: tabular-nums; }
.pnl-row {
  display: flex; align-items: center; gap: 10px;
  padding: 7px 10px; border-bottom: 1px dashed rgba(148, 163, 184, 0.18); font-size: 12px;
}
.pnl-name { flex: 1; color: #cbd5e1; }
.pnl-name.is-manual { color: #94a3b8; }
.pnl-net { min-width: 96px; text-align: right; font-variant-numeric: tabular-nums; }
.pnl-row .hint { min-width: 120px; text-align: right; }

.risk-row {
  border: 1px solid rgba(148, 163, 184, 0.18);
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 8px;
}
.risk-head { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px; }
.risk-name { display: flex; align-items: center; gap: 6px; font-size: 13px; }
.risk-num b { font-size: 15px; font-variant-numeric: tabular-nums; }
.risk-num em { font-style: normal; font-size: 12px; color: #64748b; margin-left: 4px; }

.bar { height: 6px; border-radius: 999px; background: rgba(148, 163, 184, 0.18); overflow: hidden; }
.bar-fill { height: 100%; border-radius: 999px; transition: width 0.3s ease; }
.bar-fill.ok { background: #22c55e; }
.bar-fill.warn { background: #fbbf24; }
.bar-fill.stop { background: #f43f5e; }

.risk-foot { display: flex; justify-content: space-between; align-items: center; margin-top: 8px; }
.hint { font-size: 11px; color: #64748b; }

.dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; }
.dot.on { background: #22c55e; }
.dot.stop { background: #f43f5e; }
.dot.off { background: #64748b; }

.strat-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 10px;
  border-bottom: 1px dashed rgba(148, 163, 184, 0.18);
  font-size: 12px;
}
.strat-name { width: 90px; color: #cbd5e1; }
.strat-meta { color: #64748b; }

.badge {
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  border: 1px solid transparent;
}
.badge-ok { color: #4ade80; border-color: rgba(34, 197, 94, 0.4); background: rgba(34, 197, 94, 0.1); }
.badge-warn { color: #fbbf24; border-color: rgba(251, 191, 36, 0.45); background: rgba(251, 191, 36, 0.1); }
.badge-stop { color: #fb7185; border-color: rgba(244, 63, 94, 0.45); background: rgba(244, 63, 94, 0.1); }
.badge-off { color: #94a3b8; border-color: rgba(148, 163, 184, 0.3); }

@media (max-width: 1200px) {
  .kpi-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
