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
            <span
              v-else-if="m.key === 'strategy' && (runningCount || staleCount)"
              class="nav-badge"
              :class="staleCount ? 'warn' : 'run'"
            >
              {{ staleCount ? '!' : runningCount }}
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
              <span class="pill health" :class="health.level" :title="health.title">
                <i class="health-dot" />{{ health.text }}
              </span>
              <button class="refresh-btn" @click="exness.refreshAll">刷新数据</button>
            </template>
            <template v-else>
              <span class="pill health" :class="account.wsConnected ? 'ok' : 'bad'">
                <i class="health-dot" />{{ account.wsConnected ? '账户实时通道已连接' : '账户实时通道未连接' }}
              </span>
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
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ToastHost from './components/ToastHost.vue'
import { useAccountStore } from './stores/account'
import { useAuthStore } from './stores/auth'
import { useExnessStore } from './stores/exness'
import { useMarketStore } from './stores/market'
import { useTradeStore } from './stores/trade'

// 按平台懒加载：选 Binance 不会下载 ExnessPanel（含图表库），反之亦然
const ExnessPanel = defineAsyncComponent(() => import('./components/ExnessPanel.vue'))
const AccountCard = defineAsyncComponent(() => import('./components/AccountCard.vue'))
const ProfitCard = defineAsyncComponent(() => import('./components/ProfitCard.vue'))
const KlineChart = defineAsyncComponent(() => import('./components/KlineChart.vue'))
const TradePanel = defineAsyncComponent(() => import('./components/TradePanel.vue'))
const TradesTable = defineAsyncComponent(() => import('./components/TradesTable.vue'))

const auth = useAuthStore()
// 先恢复本地选择，再定平台初值，避免读到的还是默认值
auth.loadFromLocal()
const platform = ref(auth.selectedSystem === 'exness' ? 'exness' : 'binance')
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
const strategyList = computed(() => Object.values(exness.strategies || {}).filter(Boolean))
const runningCount = computed(() => strategyList.value.filter((s) => s.running).length)
const staleCount = computed(() => strategyList.value.filter((s) => s.running && s.stale).length)

const health = computed(() => {
  const list = strategyList.value
  if (!list.length) return { level: 'off', text: '策略状态未知', title: '尚未获取策略状态' }
  const total = list.length
  const running = list.filter((s) => s.running).length
  const stale = list.filter((s) => s.running && s.stale)
  const lastLog = list
    .map((s) => s.last_log_at || '')
    .filter(Boolean)
    .sort()
    .pop()

  if (stale.length) {
    const secs = Math.max(...stale.map((s) => Number(s.stale_seconds || 0)))
    const mins = Math.max(1, Math.round(secs / 60))
    return {
      level: 'warn',
      text: `${stale.length} 个策略已 ${mins} 分钟无响应`,
      title: stale.map((s) => s.name).join(', ') + ' 可能卡住，建议查看日志',
    }
  }
  if (running < total) {
    const stopped = list.filter((s) => !s.running).map((s) => s.name)
    return { level: 'bad', text: `${stopped.length} 个策略已停止`, title: stopped.join(', ') + ' 未运行' }
  }
  return {
    level: 'ok',
    text: `${running}/${total} 策略运行中`,
    title: lastLog ? `最近活动 ${lastLog.slice(11, 19)}` : '最近活动时间未知',
  }
})

let statusTimer = null
async function pollStatus() {
  if (platform.value !== 'exness') return
  try {
    await exness.loadStrategies()
  } catch {
    // 忽略轮询失败，下一轮重试
  }
}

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
  // 本地选择已在 setup 阶段恢复；这里只恢复与用户选择一致的登录态，不覆盖平台
  await auth.loadServerAuth()
  platform.value = auth.selectedSystem === 'exness' ? 'exness' : 'binance'
  if (!auth.loggedIn) return
  if (platform.value === 'exness') {
    if (!exnessMenus.some((m) => m.key === page.value)) page.value = 'overview'
    await exness.refreshAll()
    await pollStatus()
    statusTimer = setInterval(pollStatus, 15000)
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
  if (statusTimer) {
    clearInterval(statusTimer)
    statusTimer = null
  }
})
</script>
