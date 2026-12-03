<template>
  <div class="page" :class="{ 'with-shell': auth.loggedIn }">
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
      <!-- ── 左侧菜单 ─────────────────────────────────────────── -->
      <aside class="sidebar">
        <div class="brand">
          <span class="brand-dot" />
          <div>
            <b>量化交易看板</b>
            <em>{{ platform === 'exness' ? 'Exness MT5' : 'Binance' }}</em>
          </div>
        </div>

        <nav class="nav">
          <button
            v-for="m in menus"
            :key="m.key"
            class="nav-item"
            :class="{ active: page === m.key }"
            @click="go(m.key)"
          >
            <span class="nav-ico">{{ m.icon }}</span>
            <span class="nav-label">{{ m.label }}</span>
            <span v-if="m.key === 'trade' && exness.positions?.length" class="nav-badge">
              {{ exness.positions.length }}
            </span>
            <span v-else-if="m.key === 'strategy' && runningCount" class="nav-badge run">
              {{ runningCount }}
            </span>
          </button>
        </nav>

        <div class="sidebar-foot">
          <div class="platform-tabs full">
            <button :class="{ active: platform === 'binance' }" @click="switchPlatform('binance')">Binance</button>
            <button :class="{ active: platform === 'exness' }" @click="switchPlatform('exness')">Exness</button>
          </div>
          <button class="nav-item ghost" @click="logout">
            <span class="nav-ico">⏻</span><span class="nav-label">退出登录</span>
          </button>
        </div>
      </aside>

      <!-- ── 右侧内容 ─────────────────────────────────────────── -->
      <main class="content">
        <header class="content-head">
          <div class="head-title">
            <h1>{{ currentMenu.label }}</h1>
            <p class="sub">{{ currentMenu.desc }}</p>
          </div>
          <div class="head-actions">
            <template v-if="platform === 'exness'">
              <span v-if="exness.account" class="pill">
                余额 <b>{{ exness.account.balance }}</b>
                <span class="dot">·</span>净值 <b>{{ exness.account.equity }}</b>
              </span>
              <button class="refresh-btn" @click="exness.refreshAll">刷新数据</button>
            </template>
            <template v-else>
              <label class="mode-select">
                连接模式
                <select v-model="market.mode" @change="onModeChange">
                  <option value="testnet">测试网 Testnet</option>
                  <option value="mainnet">主网 Mainnet</option>
                </select>
              </label>
              <button class="refresh-btn" @click="refreshBinance">刷新数据</button>
            </template>
          </div>
        </header>

        <template v-if="platform === 'exness'">
          <ExnessPanel :section="page" />
        </template>

        <template v-else>
          <section class="grid">
            <AccountCard />
            <ProfitCard />
          </section>
          <KlineChart />
          <TradePanel />
          <TradesTable />
        </template>
      </main>
    </template>

    <ToastHost v-if="auth.loggedIn" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import AccountCard from './components/AccountCard.vue'
import ExnessPanel from './components/ExnessPanel.vue'
import KlineChart from './components/KlineChart.vue'
import ProfitCard from './components/ProfitCard.vue'
import TradePanel from './components/TradePanel.vue'
import TradesTable from './components/TradesTable.vue'
import ToastHost from './components/ToastHost.vue'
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

const exnessMenus = [
  { key: 'overview', label: '总览', icon: '◎', desc: '账户余额、净值与仓位概况' },
  { key: 'market', label: '行情', icon: '▤', desc: 'K 线、指标与买卖信号' },
  { key: 'trade', label: '交易', icon: '⇄', desc: '手动下单与持仓管理' },
  { key: 'risk', label: '风控', icon: '⛨', desc: '单日 / 单笔止盈止损' },
  { key: 'strategy', label: '策略', icon: '⚙', desc: '策略启停、盈亏统计与运行日志' },
]
const binanceMenus = [
  { key: 'binance', label: '币安看板', icon: '◎', desc: '账户、行情与现货交易' },
]

const menus = computed(() => (platform.value === 'exness' ? exnessMenus : binanceMenus))
const page = ref(localStorage.getItem('dash_page') || 'overview')
const currentMenu = computed(
  () => menus.value.find((m) => m.key === page.value) || menus.value[0],
)
const runningCount = computed(
  () => Object.values(exness.strategies || {}).filter((s) => s && s.running).length,
)

function go(key) {
  page.value = key
  localStorage.setItem('dash_page', key)
}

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
  go(platform.value === 'exness' ? page.value : 'binance')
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
  go(p === 'exness' ? (localStorage.getItem('dash_page') || 'overview') : 'binance')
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
  if (platform.value === 'exness') {
    if (!exnessMenus.some((m) => m.key === page.value)) page.value = 'overview'
    await exness.refreshAll()
  } else {
    page.value = 'binance'
    await refreshBinance()
    account.connect()
    market.startPricePoll()
  }
})

onBeforeUnmount(() => {
  account.disconnect()
  market.stopPricePoll()
})
</script>
