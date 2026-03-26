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
      <article class="card">
        <h2>账户信息（{{ modeLabel }}）</h2>

        <p class="ws-tip" :class="accountWsConnected ? 'up' : 'down'">
          实时通道：{{ accountWsConnected ? '已连接' : '未连接（使用手动刷新）' }}
        </p>

        <p v-if="accountError" class="error-tip">{{ accountError }}</p>

        <div v-if="account" class="account-summary">
          <div class="summary-item">
            <span>总币种数</span>
            <b>{{ account.total_asset_count ?? 0 }}</b>
          </div>
          <div class="summary-item">
            <span>非零币种</span>
            <b>{{ account.non_zero_asset_count ?? 0 }}</b>
          </div>
          <div class="summary-item">
            <span>可交易</span>
            <b>{{ account.can_trade ? '是' : '否' }}</b>
          </div>
        </div>

        <div v-if="account" class="kv">
          <p><span>账户类型</span><b>{{ account.account_type || '-' }}</b></p>
          <p><span>Maker 费率</span><b>{{ account.maker_commission }}</b></p>
          <p><span>Taker 费率</span><b>{{ account.taker_commission }}</b></p>
          <p><span>更新时间</span><b>{{ formatTime(account.update_time) }}</b></p>
        </div>

        <div v-if="account?.balances_non_zero?.length" class="asset-table-wrap">
          <table class="asset-table">
            <thead>
              <tr>
                <th>资产</th>
                <th>可用</th>
                <th>冻结</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="b in account.balances_non_zero" :key="b.asset">
                <td>{{ b.asset }}</td>
                <td>{{ b.free }}</td>
                <td>{{ b.locked }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <p v-else-if="account && !accountError" class="empty-tip">当前没有非零资产</p>
      </article>

      <article class="card">
        <h2>盈利情况（{{ symbol }}）</h2>
        <div v-if="profit" class="kv">
          <p><span>交易次数</span><b>{{ profit.trade_count }}</b></p>
          <p><span>累计买入量</span><b>{{ profit.buy_qty }}</b></p>
          <p><span>累计卖出量</span><b>{{ profit.sell_qty }}</b></p>
          <p><span>净仓位</span><b>{{ profit.net_position }}</b></p>
          <p><span>已实现盈亏(USDT)</span><b :class="profit.realized_pnl >= 0 ? 'up' : 'down'">{{ profit.realized_pnl }}</b></p>
          <p><span>未实现盈亏估算(USDT)</span><b :class="profit.unrealized_pnl_est >= 0 ? 'up' : 'down'">{{ profit.unrealized_pnl_est }}</b></p>
          <p><span>最新价格</span><b>{{ profit.last_price }}</b></p>
        </div>
      </article>
    </section>

    <section class="card trade-panel">
      <h2>买入 / 卖出</h2>
      <div class="live-price-row">
        <span>实时价格（{{ symbol }}）</span>
        <b>{{ livePrice !== null ? livePrice : '-' }}</b>
        <small>更新时间：{{ livePriceTime || '-' }}</small>
      </div>
      <div class="trade-form">
        <label>
          交易对
          <input v-model="symbol" type="text" />
        </label>
        <label>
          方向
          <select v-model="side">
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </select>
        </label>
        <label>
          数量
          <input v-model.number="quantity" type="number" step="0.000001" min="0" />
        </label>
        <label class="checkbox-line">
          <input v-model="paper" type="checkbox" />
          仅模拟下单（Paper）
        </label>
        <button @click="submitOrder" :disabled="submitting">{{ submitting ? '提交中...' : '提交订单' }}</button>
      </div>
      <p v-if="tradeResult" class="result">{{ tradeResult }}</p>
    </section>

    <section class="card">
      <h2>最近成交</h2>
      <table>
        <thead>
          <tr>
            <th>时间</th>
            <th>方向</th>
            <th>价格</th>
            <th>数量</th>
            <th>成交额</th>
            <th>手续费</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="t in trades" :key="t.id">
            <td>{{ formatTime(t.time) }}</td>
            <td :class="t.is_buyer ? 'up' : 'down'">{{ t.is_buyer ? 'BUY' : 'SELL' }}</td>
            <td>{{ t.price }}</td>
            <td>{{ t.qty }}</td>
            <td>{{ t.quote_qty }}</td>
            <td>{{ t.commission }} {{ t.commission_asset }}</td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>
</template>

<script setup>
import axios from 'axios'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const api = axios.create({
  baseURL: 'http://127.0.0.1:8000/api'
})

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
const trades = ref([])
const livePrice = ref(null)
const livePriceTime = ref('')
let liveTimer = null
let accountWs = null
const submitting = ref(false)
const tradeResult = ref('')

const modeParams = () => ({ mode: mode.value })

const connectAccountWs = () => {
  if (accountWs) {
    accountWs.close()
    accountWs = null
  }

  accountWsConnected.value = false
  const ws = new WebSocket(`ws://127.0.0.1:8000/ws/account?mode=${mode.value}`)

  ws.onopen = () => {
    accountWsConnected.value = true
    accountError.value = ''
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
    accountError.value = '账户实时通道连接失败，已回退到手动刷新'
  }

  ws.onclose = () => {
    accountWsConnected.value = false
  }

  accountWs = ws
}

const disconnectAccountWs = () => {
  if (accountWs) {
    accountWs.close()
    accountWs = null
  }
  accountWsConnected.value = false
}

const loadAccount = async () => {
  accountError.value = ''
  try {
    const { data } = await api.get('/account', { params: modeParams() })
    account.value = data
  } catch (e) {
    account.value = null
    if (e?.response?.data?.detail) {
      accountError.value = `账户信息加载失败: ${e.response.data.detail}`
    } else if (e?.request) {
      accountError.value = '账户信息加载失败: 后端接口不可达（请确认后端服务在 8000 端口运行）'
    } else {
      accountError.value = `账户信息加载失败: ${e.message}`
    }
  }
}

const loadProfit = async () => {
  const { data } = await api.get('/profit', { params: { symbol: symbol.value, ...modeParams() } })
  profit.value = data
}

const loadTrades = async () => {
  const { data } = await api.get('/trades', { params: { symbol: symbol.value, limit: 20, ...modeParams() } })
  trades.value = data
}

const loadLivePrice = async () => {
  const { data } = await api.get('/price', { params: { symbol: symbol.value, ...modeParams() } })
  livePrice.value = data.price
  livePriceTime.value = new Date().toLocaleTimeString()
}

const refreshAll = async () => {
  await Promise.all([loadAccount(), loadProfit(), loadTrades(), loadLivePrice()])
}

const submitOrder = async () => {
  submitting.value = true
  tradeResult.value = ''
  try {
    const { data } = await api.post(
      '/trade',
      {
        symbol: symbol.value,
        side: side.value,
        quantity: quantity.value
      },
      {
        params: { paper: paper.value, ...modeParams() }
      }
    )
    tradeResult.value = `提交成功: status=${data.status}, mode=${data.mode}, orderId=${data.order_id ?? '-'} `
    await refreshAll()
  } catch (e) {
    tradeResult.value = `提交失败: ${e?.response?.data?.detail || e.message}`
  } finally {
    submitting.value = false
  }
}

const formatTime = (ms) => {
  if (!ms) return '-'
  return new Date(ms).toLocaleString()
}

onMounted(async () => {
  await refreshAll()
  connectAccountWs()
  liveTimer = setInterval(loadLivePrice, 3000)
})

watch(mode, async () => {
  disconnectAccountWs()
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
