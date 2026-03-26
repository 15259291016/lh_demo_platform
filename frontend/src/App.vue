<template>
  <div class="page">
    <header class="topbar">
      <h1>Binance 现货交易看板</h1>
      <div class="top-actions">
        <label class="mode-select">
          连接模式
          <select v-model="market.mode" @change="onModeChange">
            <option value="testnet">测试网 Testnet</option>
            <option value="mainnet">主网 Mainnet</option>
          </select>
        </label>
        <button class="refresh-btn" @click="refreshAll">刷新数据</button>
      </div>
    </header>

    <section class="grid">
      <AccountCard />
      <ProfitCard />
    </section>

    <KlineChart />

    <TradePanel />

    <TradesTable />
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted } from 'vue'
import AccountCard from './components/AccountCard.vue'
import KlineChart from './components/KlineChart.vue'
import ProfitCard from './components/ProfitCard.vue'
import TradePanel from './components/TradePanel.vue'
import TradesTable from './components/TradesTable.vue'
import { useAccountStore } from './stores/account'
import { useMarketStore } from './stores/market'
import { useTradeStore } from './stores/trade'

const market = useMarketStore()
const account = useAccountStore()
const trade = useTradeStore()

async function refreshAll() {
  await Promise.all([
    account.loadAccount(),
    trade.loadProfit(),
    trade.loadTrades(),
    market.loadLivePrice(),
  ])
}

async function onModeChange() {
  account.disconnect()
  account.resetReconnect()
  await refreshAll()
  account.connect()
}

onMounted(async () => {
  await refreshAll()
  account.connect()
  market.startPricePoll()
})

onBeforeUnmount(() => {
  account.disconnect()
  market.stopPricePoll()
})
</script>
