<template>
  <div class="page">
    <header class="topbar">
      <h1>Binance 现货交易看板</h1>
      <div class="top-actions">
        <label class="mode-select">
          连接模式
          <select v-model="mode">
            <option value="testnet">测试网 Testnet</option>
            <option value="mainnet">主网 Mainnet</option>
          </select>
        </label>
        <button class="refresh-btn" @click="refreshAll">刷新数据</button>
      </div>
    </header>

    <section class="grid">
      <AccountCard
        :account="account"
        :error="accountError"
        :ws-connected="accountWsConnected"
        :mode-label="modeLabel"
      />
      <ProfitCard :profit="profit" :symbol="symbol" :error="profitError" />
    </section>

    <TradePanel
      v-model:symbol="symbol"
      v-model:side="side"
      v-model:quantity="quantity"
      v-model:paper="paper"
      :live-price="livePrice"
      :live-price-time="livePriceTime"
      :price-error="priceError"
      :submitting="submitting"
      :trade-result="tradeResult"
      @submit="submitOrder"
    />

    <TradesTable :trades="trades" :error="tradesError" />
  </div>
</template>

<script setup>
import axios from 'axios'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AccountCard from './components/AccountCard.vue'
import ProfitCard from './components/ProfitCard.vue'
import TradePanel from './components/TradePanel.vue'
import TradesTable from './components/TradesTable.vue'

// Vite 代理：开发时 /api → http://127.0.0.1:8000/api
const api = axios.create({ baseURL: '/api' })

// ── 状态 ────────────────────────────────────────────────────────────
const mode = ref('testnet')
const modeLabel = computed(() => (mode.value === 'mainnet' ? '主网' : '测试网'))

const symbol = ref('BTCUSDT')
const side = ref('BUY')
const quantity = ref(0.001)
const paper = ref(true)

const account = ref(null)
const accountError = ref('')
const accountWsConnected = ref(false)

const profit = ref(null)
const profitError = ref('')

const trades = ref([])
const tradesError = ref('')

const livePrice = ref(null)
const livePriceTime = ref('')
const priceError = ref('')

const submitting = ref(false)
const tradeResult = ref('')

let liveTimer = null
let accountWs = null
let wsReconnectTimer = null
let wsReconnectDelay = 2000  // 初始重连间隔 2s
const WS_MAX_DELAY = 30000   // 最大重连间隔 30s

// ── 工具 ────────────────────────────────────────────────────────────
const modeParams = () => ({ mode: mode.value })

// ── WebSocket（含指数退避重连） ──────────────────────────────────────
const connectAccountWs = () => {
  if (accountWs) {
    accountWs.onclose = null  // 关闭前摘除 onclose，避免触发重连
    accountWs.close()
    accountWs = null
  }
  clearTimeout(wsReconnectTimer)
  accountWsConnected.value = false

  // 开发时走 Vite WS 代理；生产时直连后端
  const wsBase = import.meta.env.DEV ? location.host : '127.0.0.1:8000'
  const wsProtocol = location.protocol === 'https:' ? 'wss' : 'ws'
  const ws = new WebSocket(`${wsProtocol}://${wsBase}/ws/account?mode=${mode.value}`)

  ws.onopen = () => {
    accountWsConnected.value = true
    accountError.value = ''
    wsReconnectDelay = 2000  // 连接成功后重置退避间隔
  }

  ws.onmessage = (event) => {
    try {
      const payload = JSON.parse(event.data)
      if (payload.type === 'account') {
        account.value = payload.data
        accountError.value = ''
      } else if (payload.type === 'error') {
        accountError.value = payload.message
      }
    } catch {
      accountError.value = '账户实时推送解析失败'
    }
  }

  ws.onerror = () => {
    accountWsConnected.value = false
  }

  ws.onclose = () => {
    accountWsConnected.value = false
    accountError.value = `实时通道断开，${wsReconnectDelay / 1000}s 后自动重连…`
    wsReconnectTimer = setTimeout(() => {
      wsReconnectDelay = Math.min(wsReconnectDelay * 2, WS_MAX_DELAY)
      connectAccountWs()
    }, wsReconnectDelay)
  }

  accountWs = ws
}

const disconnectAccountWs = () => {
  clearTimeout(wsReconnectTimer)
  if (accountWs) {
    accountWs.onclose = null
    accountWs.close()
    accountWs = null
  }
  accountWsConnected.value = false
}

// ── 数据加载 ─────────────────────────────────────────────────────────
const loadAccount = async () => {
  accountError.value = ''
  try {
    const { data } = await api.get('/account', { params: modeParams() })
    account.value = data
  } catch (e) {
    account.value = null
    accountError.value =
      e?.response?.data?.detail ??
      (e?.request ? '后端接口不可达（请确认后端服务在 8000 端口运行）' : e.message)
  }
}

const loadProfit = async () => {
  profitError.value = ''
  try {
    const { data } = await api.get('/profit', { params: { symbol: symbol.value, ...modeParams() } })
    profit.value = data
  } catch (e) {
    profit.value = null
    profitError.value = e?.response?.data?.detail ?? e.message
  }
}

const loadTrades = async () => {
  tradesError.value = ''
  try {
    const { data } = await api.get('/trades', { params: { symbol: symbol.value, limit: 20, ...modeParams() } })
    trades.value = data
  } catch (e) {
    trades.value = []
    tradesError.value = e?.response?.data?.detail ?? e.message
  }
}

const loadLivePrice = async () => {
  priceError.value = ''
  try {
    const { data } = await api.get('/price', { params: { symbol: symbol.value, ...modeParams() } })
    livePrice.value = data.price
    livePriceTime.value = new Date().toLocaleTimeString()
  } catch (e) {
    priceError.value = e?.response?.data?.detail ?? e.message
  }
}

const refreshAll = async () => {
  await Promise.all([loadAccount(), loadProfit(), loadTrades(), loadLivePrice()])
}

// ── 下单 ─────────────────────────────────────────────────────────────
const submitOrder = async () => {
  submitting.value = true
  tradeResult.value = ''
  try {
    const { data } = await api.post(
      '/trade',
      { symbol: symbol.value, side: side.value, quantity: quantity.value },
      { params: { paper: paper.value, ...modeParams() } },
    )
    tradeResult.value = `提交成功: status=${data.status}, mode=${data.mode}, orderId=${data.order_id ?? '-'}`
    await refreshAll()
  } catch (e) {
    tradeResult.value = `提交失败: ${e?.response?.data?.detail ?? e.message}`
  } finally {
    submitting.value = false
  }
}

// ── 生命周期 ─────────────────────────────────────────────────────────
onMounted(async () => {
  await refreshAll()
  connectAccountWs()
  liveTimer = setInterval(loadLivePrice, 3000)
})

watch(mode, async () => {
  disconnectAccountWs()
  wsReconnectDelay = 2000
  await refreshAll()
  connectAccountWs()
})

onBeforeUnmount(() => {
  disconnectAccountWs()
  if (liveTimer) {
    clearInterval(liveTimer)
    liveTimer = null
  }
})
</script>
