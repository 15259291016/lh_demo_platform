<template>
  <div class="page">
    <template v-if="!auth.loggedIn">
      <section class="card login-card">
        <h1>量化交易平台登录</h1>
        <p class="empty-tip">请选择要进入的系统，并填写对应登录信息</p>

        <div class="platform-tabs" style="margin: 10px 0 14px">
          <button :class="{ active: auth.selectedSystem === 'binance' }" @click="selectSystem('binance')">
            Binance
          </button>
          <button :class="{ active: auth.selectedSystem === 'exness' }" @click="selectSystem('exness')">
            Exness MT5
          </button>
        </div>

        <div v-if="auth.selectedSystem === 'binance'" class="trade-form" style="grid-template-columns: 1fr 1fr">
          <label>用户名
            <input v-model="auth.binance.username" type="text" placeholder="请输入 Binance 用户名" @input="auth.persist" />
          </label>
          <label>密码
            <input v-model="auth.binance.password" type="password" placeholder="请输入 Binance 密码" @input="auth.persist" />
          </label>
        </div>

        <div v-else class="trade-form" style="grid-template-columns: 1fr 1fr 1fr">
          <label>Exness 用户名
            <input v-model="auth.exness.username" type="text" placeholder="请输入 Exness 用户名" @input="auth.persist" />
          </label>
          <label>Exness 密码
            <input v-model="auth.exness.password" type="password" placeholder="请输入 Exness 密码" @input="auth.persist" />
          </label>
          <label>服务器地址
            <input v-model="auth.exness.server" type="text" placeholder="例如 Exness-MT5Trial6" @input="auth.persist" />
          </label>
        </div>

        <div style="margin-top: 14px; display:flex; gap:10px; align-items:center">
          <button class="refresh-btn" :disabled="!auth.canLogin" @click="doLogin">登录并进入</button>
          <span v-if="loginError" class="error-tip" style="margin:0">{{ loginError }}</span>
        </div>
      </section>
    </template>

    <template v-else>
      <header class="topbar">
        <h1>量化交易看板</h1>
        <div class="top-actions">
          <div class="platform-tabs">
            <button :class="{ active: platform === 'binance' }" @click="switchPlatform('binance')">Binance</button>
            <button :class="{ active: platform === 'exness' }" @click="switchPlatform('exness')">Exness MT5</button>
          </div>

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

          <button class="refresh-btn" @click="logout">退出登录</button>
        </div>
      </header>

      <template v-if="platform === 'binance'">
        <section class="grid">
          <AccountCard />
          <ProfitCard />
        </section>
        <KlineChart />
        <TradePanel />
        <TradesTable />
      </template>

      <template v-else>
        <ExnessPanel />
      </template>
    </template>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AccountCard from './components/AccountCard.vue'
import ExnessPanel from './components/ExnessPanel.vue'
import KlineChart from './components/KlineChart.vue'
import ProfitCard from './components/ProfitCard.vue'
import TradePanel from './components/TradePanel.vue'
import TradesTable from './components/TradesTable.vue'
import { useAccountStore } from './stores/account'
import { useAuthStore } from './stores/auth'
import { useExnessStore } from './stores/exness'
import { useMarketStore } from './stores/market'
import { useTradeStore } from './stores/trade'

const auth = useAuthStore()
const platform = ref('exness')
const market = useMarketStore()
const account = useAccountStore()
const trade = useTradeStore()
const exness = useExnessStore()
const loginError = ref('')

function selectSystem(system) {
  auth.selectedSystem = system
  auth.persist()
}

async function doLogin() {
  loginError.value = ''
  const res = await auth.login()
  if (!res.ok) {
    loginError.value = res.message || '登录失败'
    return
  }
  platform.value = auth.selectedSystem === 'exness' ? 'exness' : 'binance'
}

function logout() {
  auth.logout()
  account.disconnect()
  account.resetReconnect()
}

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

watch(
  () => auth.loggedIn,
  async (v) => {
    if (!v) return
    if (platform.value === 'binance') {
      await refreshBinance()
      account.connect()
      market.startPricePoll()
    } else {
      await exness.refreshAll()
    }
  },
)

onMounted(async () => {
  auth.loadFromLocal()
  // 后端已用 setting.json 中的 Exness 账号自动登录时，直接进入 Exness 看板
  await auth.loadServerAuth()
  platform.value = auth.selectedSystem === 'exness' ? 'exness' : 'binance'
  if (!auth.loggedIn) return
  if (platform.value === 'binance') {
    await refreshBinance()
    account.connect()
    market.startPricePoll()
  } else {
    await exness.refreshAll()
  }
})

onBeforeUnmount(() => {
  account.disconnect()
  market.stopPricePoll()
})
</script>
