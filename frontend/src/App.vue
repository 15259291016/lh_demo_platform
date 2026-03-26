<template>
  <div class="page">
    <header class="topbar">
      <h1>量化交易看板</h1>
      <div class="top-actions">
        <!-- 平台 Tab -->
        <div class="platform-tabs">
          <button
            :class="{ active: platform === 'binance' }"
            @click="switchPlatform('binance')"
          >Binance</button>
          <button
            :class="{ active: platform === 'exness' }"
            @click="switchPlatform('exness')"
          >Exness MT5</button>
        </div>

        <!-- Binance 模式选择 -->
        <template v-if="platform === 'binance'">
          <label class="mode-select">
            连接模式
            <select v-model="market.mode" @change="onModeChange">
              <option value="testnet">测试网 Testnet</option>
              <option value="mainnet">主网 Mainnet</option>
            </select>
          </label>
          <button class="refresh-btn" @click="refreshBinance">刷新数据</button>
        </template>

        <template v-else>
          <button class="refresh-btn" @click="exness.refreshAll">刷新数据</button>
        </template>
      </div>
    </header>

    <!-- Binance 面板 -->
    <template v-if="platform === 'binance'">
      <section class="grid">
        <AccountCard />
        <ProfitCard />
      </section>
      <KlineChart />
      <TradePanel />
      <TradesTable />
    </template>

    <!-- Exness 面板 -->
    <template v-else>
      <ExnessPanel />
    </template>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import AccountCard from './components/AccountCard.vue'
import ExnessPanel from './components/ExnessPanel.vue'
import KlineChart from './components/KlineChart.vue'
import ProfitCard from './components/ProfitCard.vue'
import TradePanel from './components/TradePanel.vue'
import TradesTable from './components/TradesTable.vue'
import { useAccountStore } from './stores/account'
import { useExnessStore } from './stores/exness'
import { useMarketStore } from './stores/market'
import { useTradeStore } from './stores/trade'

const platform = ref('binance')
const market = useMarketStore()
const account = useAccountStore()
const trade = useTradeStore()
const exness = useExnessStore()

async function refreshBinance() {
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
  await refreshBinance()
  account.connect()
}

function switchPlatform(p) {
  platform.value = p
}

onMounted(async () => {
  await refreshBinance()
  account.connect()
  market.startPricePoll()
})

onBeforeUnmount(() => {
  account.disconnect()
  market.stopPricePoll()
})
</script>
