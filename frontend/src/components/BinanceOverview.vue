<template>
  <div class="binance-overview">
    <section class="card">
      <div class="overview-header">
        <div>
          <h2>BTCUSDT 永续合约模拟盘</h2>
          <p class="overview-note">近 7 天的策略成交来自 Binance Demo。净盈亏已扣 USDT 手续费，未计入资金费。</p>
        </div>
        <button class="refresh-btn" :disabled="loading || statusLoading || eventLoading" @click="refresh">
          {{ loading || statusLoading || eventLoading ? '刷新中…' : '刷新总览' }}
        </button>
      </div>
      <p v-if="error" class="error-tip" role="alert">{{ error }}<template v-if="report">。账户资产和收益为上次成功加载的数据。</template></p>
      <p v-if="store.error" class="error-tip" role="alert">策略状态加载失败：{{ store.error }}</p>
      <div class="overview-metrics">
        <div>
          <span>永续策略运行中</span>
          <strong>{{ statusKnown ? running + ' / ' + strategies.length : '—' }}</strong>
        </div>
        <div>
          <span>已平仓净盈亏</span>
          <strong :class="tone(netPnl)">{{ money(netPnl, true) }} <small v-if="netPnl != null">USDT</small></strong>
        </div>
        <div>
          <span>已平仓笔数</span>
          <strong>{{ closedTrades ?? '—' }}</strong>
        </div>
        <div>
          <span>当前浮动盈亏</span>
          <strong :class="tone(report?.position?.unrealized_pnl)">{{ money(report?.position?.unrealized_pnl, true) }} <small v-if="report?.position">USDT</small></strong>
          <small v-if="report && !report.position">{{ report.unattributed_position ? '持仓待归属' : '当前无持仓' }}</small>
        </div>
      </div>
      <p v-if="report" class="data-time">数据截至 {{ date(report.as_of) }}（北京时间）</p>
      <p v-else-if="loading" class="data-time" role="status">正在读取模拟盘数据…</p>
    </section>

    <section class="card">
      <h2>模拟盘账户资产</h2>
      <div v-if="report?.account_assets?.length" class="overview-table">
        <table class="ui-table">
          <thead>
            <tr><th scope="col">币种</th><th scope="col">钱包余额</th><th scope="col">保证金余额</th><th scope="col">可用余额</th></tr>
          </thead>
          <tbody>
            <tr v-for="asset in report.account_assets" :key="asset.asset">
              <th scope="row">{{ asset.asset }}</th>
              <td>{{ balanceFormat.format(asset.wallet_balance) }}</td>
              <td>{{ balanceFormat.format(asset.margin_balance) }}</td>
              <td>{{ balanceFormat.format(asset.available_balance) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="overview-note">{{ loading ? '正在读取账户资产…' : '账户资产暂不可用。' }}</p>
    </section>

    <section class="card">
      <EventContractAccount :account="eventAccount" :error="eventError">
        <button class="refresh-btn" @click="$emit('navigate', 'event-contracts', { kind: 'account' })">查看事件合约</button>
      </EventContractAccount>
    </section>

    <section class="card event-ops">
      <div class="overview-header">
        <div>
          <h2>事件合约运营（10 分钟模拟）</h2>
          <p class="overview-note">今日按 UTC 自然日统计，时间按北京时间展示；刷新只读本地账本。</p>
        </div>
        <button class="refresh-btn" :disabled="opsLoading" @click="loadOperations">
          {{ opsLoading ? '读取中…' : '刷新运营数据' }}
        </button>
      </div>
      <p v-if="opsError" class="error-tip" role="alert">{{ opsError }}<template v-if="ops">。以下为 {{ date(opsSuccessAt) }} 的上次成功快照。</template></p>
      <template v-if="ops">
        <p class="data-time">统计日 {{ ops.utc_day }}（UTC） · 采样 {{ date(ops.as_of_ms) }}（北京时间）</p>
        <div v-if="opAlerts.length" class="op-alerts">
          <span v-for="(alert, index) in opAlerts" :key="index" :class="alert.tone">{{ alert.text }}</span>
        </div>
        <dl class="op-metrics">
          <div>
            <dt>进程状态</dt>
            <dd :class="processTone(ops.process.code)">{{ ops.process.label }}</dd>
            <small>采样 {{ date(ops.process.sampled_at_ms) }}</small>
          </div>
          <div><dt>近 60 分钟覆盖</dt><dd>{{ coverageLabel(ops.process.coverage_60m) }}</dd></div>
          <div>
            <dt>到期待结算</dt>
            <dd :class="backlogTone(ops.settlement.oldest_delay_ms)">{{ ops.settlement.overdue_count }} 笔</dd>
            <small>占用 {{ opsMoney(ops.settlement.overdue_principal) }} U · 最久 {{ delayText(ops.settlement.oldest_delay_ms) }}</small>
          </div>
          <div>
            <dt>可用 / 账面余额</dt>
            <dd>{{ opsMoney(ops.account.available_balance) }} / {{ opsMoney(ops.account.wallet_balance) }} U</dd>
            <small>未结算占用 {{ opsMoney(ops.account.reserved) }} U</small>
          </div>
        </dl>
        <div class="overview-table">
          <table class="ui-table">
            <thead>
              <tr>
                <th scope="col">标的</th><th scope="col">行情状态</th><th scope="col">最后成交</th><th scope="col">决策新鲜度</th>
                <th scope="col">观望</th><th scope="col">方向信号</th><th scope="col">开仓</th><th scope="col">拦截</th>
                <th scope="col">采集失败</th><th scope="col">今日结算 / 净盈亏</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="sym in ['BTCUSDT', 'ETHUSDT']" :key="sym">
                <th scope="row">{{ sym }}</th>
                <td :class="quoteTone(ops.quotes[sym].status)">{{ quoteLabel(ops.quotes[sym]) }}</td>
                <td>{{ ops.quotes[sym].last_price ?? '—' }}<small v-if="ops.quotes[sym].last_trade_at_ms">{{ date(ops.quotes[sym].last_trade_at_ms) }}</small></td>
                <td>{{ freshLabel(ops.symbols[sym].decision_freshness) }}</td>
                <td><button class="link-btn" @click="drillDecision(sym, 'hold')">{{ ops.symbols[sym].hold }}</button></td>
                <td><button class="link-btn" @click="drillDecision(sym, 'directional')">{{ ops.symbols[sym].directional }}</button></td>
                <td><button class="link-btn" @click="drillDecision(sym, 'opened')">{{ ops.symbols[sym].opened }}</button></td>
                <td><button class="link-btn" @click="drillDecision(sym, 'blocked')">{{ ops.symbols[sym].blocked }}</button></td>
                <td><button class="link-btn" @click="drillDiagnosis">失败 {{ ops.symbols[sym].failed_attempts + (sym === 'BTCUSDT' ? ops.unattributed_failed_attempts : 0) }}</button></td>
                <td><button class="link-btn" @click="drillOrders({ time_field: 'settled', symbol: sym, source: 'strategy' })">{{ ops.symbols[sym].settled }} 笔 · {{ opsMoney(ops.symbols[sym].realized_pnl) }} U</button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p class="overview-note">已结算 {{ btcEth('settled') }} 笔（赢 {{ btcEth('wins') }} / 亏 {{ btcEth('losses') }} / 平 {{ btcEth('ties') }}）。方向信号 = 拦截 + 开仓；自动策略与手动订单共用资金和积压，策略漏斗只统计自动策略。</p>
        <div class="op-links">
          <button class="refresh-btn" @click="drillOrders({ overdue_only: true })">待结算明细</button>
          <button class="refresh-btn" @click="drillOrders({ time_field: 'settled', source: 'strategy' })">今日结算明细</button>
          <button class="refresh-btn" @click="drillDiagnosis">查看诊断</button>
          <button class="refresh-btn" @click="$emit('navigate', 'event-contracts', { kind: 'account' })">账户与订单</button>
        </div>
      </template>
      <p v-else-if="opsLoading" class="empty-tip" role="status">正在读取事件合约运营数据…</p>
    </section>

    <section class="card">
      <div class="overview-header">
        <h2>BTC 永续策略</h2>
        <button class="refresh-btn" @click="$emit('navigate', 'strategy')">管理策略</button>
      </div>
      <div class="overview-table">
        <table class="ui-table">
          <thead>
            <tr><th scope="col">策略</th><th scope="col">进程状态</th><th scope="col">入场订单</th><th scope="col">已平仓</th><th scope="col">净盈亏（USDT）</th></tr>
          </thead>
          <tbody>
            <tr v-for="strategy in strategies" :key="strategy.id">
              <td>{{ strategy.name }}</td>
              <td><span class="status-label" :class="{ running: strategy.process?.running && !store.error }">{{ statusLabel(strategy.process) }}</span></td>
              <td>{{ strategy.stats?.entries ?? '—' }}</td>
              <td>{{ strategy.stats?.closed ?? '—' }}</td>
              <td :class="tone(strategy.stats?.net_pnl)">{{ strategy.stats?.closed ? money(strategy.stats.net_pnl, true) : '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="unmatchedTrades" class="overview-note">{{ unmatchedTrades }} 笔成交待核对，未纳入收益。</p>
      <button class="refresh-btn overview-details" @click="$emit('navigate', 'demo-performance')">查看成交与收益明细</button>
    </section>

    <section class="card">
      <h2>当前 BTCUSDT 持仓</h2>
      <dl v-if="report?.position" class="position-values">
        <div><dt>策略</dt><dd>{{ demoStrategyNames[report.position.strategy] }}</dd></div>
        <div><dt>方向 / 数量</dt><dd>{{ side(report.position.side) }} / {{ report.position.quantity }} BTC</dd></div>
        <div><dt>开仓均价</dt><dd>{{ money(report.position.entry_price) }} USDT</dd></div>
        <div><dt>标记价格</dt><dd>{{ money(report.position.mark_price) }} USDT</dd></div>
      </dl>
      <p v-else class="overview-note">{{ positionMessage }}</p>
    </section>
  </div>
</template>

<script setup>
import axios from 'axios'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import EventContractAccount from './EventContractAccount.vue'
import { date, demoStrategyNames, money, side, tone, useBinanceDemoPerformance } from '../composables/useBinanceDemoPerformance'
import { useBinanceStrategyStore } from '../stores/binanceStrategies'

const emit = defineEmits(['navigate'])

const store = useBinanceStrategyStore()
const { report, error, loading, load } = useBinanceDemoPerformance({ includeAccount: true })
const balanceFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 8 })
const statusLoading = ref(false)
const eventLoading = ref(false)
const eventAccount = ref(null)
const eventError = ref('')
const eventRequest = new AbortController()
const ops = ref(null)
const opsError = ref('')
const opsLoading = ref(false)
const opsSuccessAt = ref(null)
let opsRequest
const strategies = computed(() => Object.entries(demoStrategyNames).map(([id, name]) => ({
  id, name, process: store.strategies[id], stats: report.value?.strategies[id],
})))
const statusKnown = computed(() => !store.error && strategies.value.every(({ process }) => process && !process.identity_unknown))
const running = computed(() => strategies.value.filter(({ process }) => process?.running).length)
const closedTrades = computed(() => report.value ? strategies.value.reduce((total, { stats }) => total + stats.closed, 0) : null)
const unmatchedTrades = computed(() => report.value ? strategies.value.reduce((total, { stats }) => total + stats.unmatched, 0) : 0)
const netPnl = computed(() => {
  if (!closedTrades.value || strategies.value.some(({ stats }) => stats.net_pnl == null)) return null
  return strategies.value.reduce((total, { stats }) => total + Number(stats.net_pnl), 0)
})
const positionMessage = computed(() => {
  if (!report.value) return loading.value ? '正在读取持仓…' : '持仓数据暂不可用。'
  return report.value.unattributed_position ? '模拟盘有 BTCUSDT 持仓，策略归属待核对。' : '当前没有 BTCUSDT 持仓。'
})

function statusLabel(process) {
  if (store.error || !process || process.identity_unknown) return '未知'
  return process.running ? '运行中' : '已停止'
}

// ── 事件合约运营卡 ────────────────────────────────────────
const SYMS = ['BTCUSDT', 'ETHUSDT']
const opsMoney = (value) => value == null ? '—' : Number(value).toFixed(2)
const opAlerts = computed(() => {
  if (!ops.value) return []
  const list = []
  for (const sym of SYMS) {
    const q = ops.value.quotes[sym]
    if (q.status === 'unavailable') list.push({ text: `${sym} 行情不可用${q.failure_code ? '（' + q.failure_code + '）' : ''}`, tone: 'loss' })
    else if (q.status === 'stale') list.push({ text: `${sym} 报价已超过 30 秒`, tone: 'warn' })
  }
  const code = ops.value.process.code
  if (['risk_paused', 'settlement_pending'].includes(code)) list.push({ text: ops.value.process.label, tone: 'loss' })
  if (['stopped', 'unknown'].includes(code)) list.push({ text: ops.value.process.label, tone: 'warn' })
  const delay = ops.value.settlement.oldest_delay_ms
  if (delay != null && delay >= 300000) list.push({ text: `结算积压超过 5 分钟（${delayText(delay)}）`, tone: 'loss' })
  else if (delay != null && delay >= 60000) list.push({ text: `结算积压待处理（${delayText(delay)}）`, tone: 'warn' })
  return list
})
function quoteLabel(q) {
  return { fresh: '新鲜', stale: '待更新', unavailable: '不可用', unknown: '未采集' }[q.status] || q.status
}
function quoteTone(status) { return status === 'fresh' ? 'gain' : status === 'unavailable' ? 'loss' : 'warn' }
function freshLabel(status) { return { fresh: '新鲜', stale: '待更新', missing: '无记录' }[status] ?? status ?? '未知' }
function processTone(code) { return ['ready', 'no_decisions'].includes(code) ? 'gain' : ['risk_paused', 'settlement_pending'].includes(code) ? 'loss' : 'warn' }
function backlogTone(delay) { return delay != null && delay >= 300000 ? 'loss' : delay != null && delay >= 60000 ? 'warn' : '' }
function delayText(ms) {
  if (ms == null) return '无积压'
  if (ms < 60000) return `${Math.round(ms / 1000)} 秒`
  return `${Math.floor(ms / 60000)} 分 ${Math.round((ms % 60000) / 1000)} 秒`
}
function coverageLabel(c) {
  if (!c) return '未知'
  return { complete: '完整', partial: `部分（${(c.gaps || []).length} 段缺口）`, none: '无记录' }[c.status] || c.status
}
function btcEth(field) { return SYMS.reduce((sum, sym) => sum + (ops.value?.symbols[sym][field] || 0), 0) }
function drillDecision(symbol, result) {
  if (!ops.value) return
  emit('navigate', 'event-contracts', {
    kind: 'decisions', symbol, result,
    from_ms: ops.value.utc_day_start_ms, to_ms: ops.value.as_of_ms,
  })
}
function drillOrders(extra) {
  if (!ops.value) return
  const overdue = !!extra.overdue_only
  emit('navigate', 'event-contracts', {
    kind: 'orders',
    // 积压是「当前状态」，包含此前自然日到期的 open 单，不能继承今日开仓时间窗。
    ...(overdue ? {} : { from_ms: ops.value.utc_day_start_ms, to_ms: ops.value.as_of_ms }),
    ...extra,
  })
}
function drillDiagnosis() { emit('navigate', 'event-contracts', { kind: 'diagnosis', evidence: 'error' }) }

async function loadOperations() {
  if (opsLoading.value) return
  opsRequest?.abort()
  const request = new AbortController()
  opsRequest = request
  opsLoading.value = true
  try {
    const { data } = await axios.get('/api/binance/event-contracts/operations', {
      signal: request.signal, timeout: 20000,
    })
    if (opsRequest !== request) return
    if (data?.as_of_ms !== ops.value?.as_of_ms) opsSuccessAt.value = data.as_of_ms
    ops.value = data
    opsError.value = ''
  } catch (exception) {
    if (opsRequest === request && !axios.isCancel(exception)) {
      opsError.value = exception.response?.status === 401
        ? '登录状态已失效，请重新登录；运营数据已清空。'
        : (exception.response?.data?.detail || '运营数据读取失败，请刷新重试')
      if (exception.response?.status === 401) {
        ops.value = null
        opsSuccessAt.value = null
      }
    }
  } finally {
    if (opsRequest === request) opsLoading.value = false
  }
}

async function loadStatus() {
  if (statusLoading.value) return
  statusLoading.value = true
  try {
    await store.loadStrategies()
  } finally {
    statusLoading.value = false
  }
}

function refresh() {
  loadStatus()
  load()
  loadEventAccount()
  loadOperations()
}

async function loadEventAccount() {
  if (eventLoading.value) return
  eventLoading.value = true
  try {
    const { data } = await axios.get('/api/binance/event-contracts/account', {
      signal: eventRequest.signal, timeout: 10000,
    })
    eventAccount.value = data
    eventError.value = ''
  } catch (exception) {
    if (!axios.isCancel(exception)) eventError.value = '事件合约余额加载失败，请刷新重试'
  } finally {
    eventLoading.value = false
  }
}

let statusTimer
function loadOverviewStatus() {
  loadStatus()
  loadEventAccount()
  loadOperations()
}

onMounted(() => {
  loadOverviewStatus()
  statusTimer = setInterval(loadOverviewStatus, 30_000)
  window.addEventListener('event-operations-refreshed', loadOperations)
})
onUnmounted(() => {
  clearInterval(statusTimer)
  window.removeEventListener('event-operations-refreshed', loadOperations)
  eventRequest.abort()
  opsRequest?.abort()
})
</script>

<style scoped>
.overview-header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
.overview-header h2 { margin-bottom: 0; }
.overview-header p { margin: 6px 0 0; }
.overview-note, .data-time { color: #94a3b8; font-size: 13px; }
.data-time { margin: 14px 0 0; }
.overview-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-top: 16px; }
.overview-metrics > div { padding: 12px 14px; background: #0b1424; border: 1px solid #25354b; border-radius: 8px; }
.overview-metrics span, .overview-metrics small, .position-values dt { color: #94a3b8; font-size: 12px; }
.overview-metrics strong { display: block; margin: 5px 0 1px; font-size: 24px; font-variant-numeric: tabular-nums; }
.overview-table { margin-top: 12px; overflow-x: auto; }
.overview-table th, .overview-table td { white-space: nowrap; }
.overview-details { margin-top: 12px; }
.status-label { color: #94a3b8; }
.status-label.running, .gain { color: #5ee1a1; }
.loss { color: #fda4af; }
.position-values { display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 12px; margin: 0; }
.position-values dd { margin: 4px 0 0; }
.event-ops { margin-top: 18px; }
.op-alerts { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0 0; }
.op-alerts span { padding: 5px 10px; border: 1px solid #38506e; border-radius: 14px; font-size: 12px; color: #b5c5dc; }
.op-alerts .loss { border-color: #7f3346; background: #2b1420; }
.op-alerts .warn { border-color: #7a5b1f; background: #241d0d; }
.op-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin: 14px 0 0; }
.op-metrics > div { padding: 12px 14px; background: #0b1424; border: 1px solid #25354b; border-radius: 8px; }
.op-metrics dd { margin: 5px 0 2px; font-size: 18px; font-variant-numeric: tabular-nums; }
.op-metrics small { color: #94a3b8; font-size: 12px; }
.op-links { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
.link-btn { background: none; border: 0; color: #7cb7ff; cursor: pointer; padding: 0; font-size: 13px; }
.link-btn:hover { text-decoration: underline; }
.warn { color: #fbbf24; }
</style>
