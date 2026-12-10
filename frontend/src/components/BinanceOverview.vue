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
        <button class="refresh-btn" @click="$emit('navigate', 'event-contracts')">查看事件合约</button>
      </EventContractAccount>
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

defineEmits(['navigate'])

const store = useBinanceStrategyStore()
const { report, error, loading, load } = useBinanceDemoPerformance({ includeAccount: true })
const balanceFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 8 })
const statusLoading = ref(false)
const eventLoading = ref(false)
const eventAccount = ref(null)
const eventError = ref('')
const eventRequest = new AbortController()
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
}

onMounted(() => {
  loadOverviewStatus()
  statusTimer = setInterval(loadOverviewStatus, 30_000)
})
onUnmounted(() => {
  clearInterval(statusTimer)
  eventRequest.abort()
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
</style>
