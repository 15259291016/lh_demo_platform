<template>
  <section class="card events">
    <div class="header"><h2>10 分钟事件合约 · 模拟</h2><button class="refresh-btn" @click="refresh">刷新</button></div>
    <p class="notice">仅本地模拟，不连接事件合约实盘或真实余额。使用 Binance 现货主网公开成交价，与页面顶部选择的连接模式无关。</p>
    <p class="notice">模拟规则：持有 10 分钟；上涨或下跌判断正确盈利本金的 80%，错误亏损本金，平价退回本金。到期取现货市场到期后的第一笔聚合成交价；仅在本页面刷新时处理结算。实际产品规则可能不同。</p>
    <p v-if="error" class="error-tip">{{ error }}</p>
    <div class="form">
      <label>标的 <select v-model="symbol" @change="refreshQuote"><option>BTCUSDT</option><option>ETHUSDT</option></select></label>
      <label>模拟金额（USDT）<input v-model.number="amount" type="number" min="0.01" max="100000" step="0.01"></label>
      <span>最新成交价：<b>{{ quote?.price || '获取中' }}</b></span>
      <button class="refresh-btn" :disabled="busy" @click="open('UP')">模拟上涨</button>
      <button class="refresh-btn" :disabled="busy" @click="open('DOWN')">模拟下跌</button>
    </div>
    <p v-if="settlementErrors.length" class="error-tip">{{ settlementErrors.length }} 笔到期记录暂未获取结算行情，将在下次刷新时重试。</p>
    <div class="table-wrap"><table class="ui-table"><thead><tr><th>编号</th><th>标的 / 方向</th><th>模拟金额</th><th>开仓价</th><th>到期时间</th><th>状态</th><th>结算价</th><th>模拟盈亏</th></tr></thead>
      <tbody><tr v-for="item in contracts" :key="item.id"><td>{{ item.id }}</td><td>{{ item.symbol }} {{ item.direction === 'UP' ? '上涨' : '下跌' }}</td><td>{{ item.amount }}</td><td>{{ item.entry_price }}</td><td>{{ date(item.expires_at) }}</td><td>{{ statuses[item.status] || item.status }}</td><td>{{ item.settlement_price || '—' }}</td><td>{{ item.profit ?? '—' }}</td></tr></tbody></table></div>
    <p v-if="!contracts.length" class="empty-tip">暂无模拟记录</p>
  </section>
</template>
<script setup>
import axios from 'axios'
import { onMounted, onBeforeUnmount, ref } from 'vue'
const api = axios.create({ baseURL: '/api/binance/event-contracts', timeout: 20000 })
const symbol = ref('BTCUSDT'), amount = ref(10), quote = ref(null), contracts = ref([]), settlementErrors = ref([]), error = ref(''), busy = ref(false)
const statuses = { open: '持有 / 待结算', win: '盈利', loss: '亏损', tie: '平价' }
const date = value => new Date(value).toLocaleString()
async function refreshQuote() { quote.value = null; try { const { data } = await api.get('/quote', { params: { symbol: symbol.value } }); quote.value = data } catch (e) { error.value = e.response?.data?.detail || e.message } }
async function refresh() { try { const { data } = await api.get(''); contracts.value = data.contracts; settlementErrors.value = data.settlement_errors } catch (e) { error.value = e.response?.data?.detail || e.message } }
async function open(direction) { busy.value = true; error.value = ''; try { await api.post('', { symbol: symbol.value, direction, amount: amount.value }); await refresh(); await refreshQuote() } catch (e) { error.value = e.response?.data?.detail || e.message } finally { busy.value = false } }
let timer
onMounted(() => { refresh(); refreshQuote(); timer = setInterval(() => { refresh(); refreshQuote() }, 15000) })
onBeforeUnmount(() => clearInterval(timer))
</script>
<style scoped>
.header,.form { display:flex; align-items:center; gap:16px; flex-wrap:wrap; } .header { justify-content:space-between; } .notice { color:#b5c5dc; line-height:1.6; } label { display:flex; gap:8px; align-items:center; } input,select { padding:8px; border-radius:5px; } .table-wrap { overflow-x:auto; margin-top:18px; } .ui-table { min-width:800px; }
</style>
