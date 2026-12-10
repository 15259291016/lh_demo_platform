<template>
  <div class="page" :class="{ 'with-shell': auth.loggedIn }">
    <template v-if="!auth.loggedIn">
      <section class="card login-card">
        <h1>量化交易平台登录</h1>
        <p class="empty-tip">两个平台均使用本地配置免登录：Binance 用 API 密钥，Exness MT5 用 setting.json 中的账户</p>

        <div class="platform-tabs" style="margin: 10px 0 14px">
          <button :class="{ active: auth.selectedSystem === 'binance' }" @click="selectSystem('binance')">
            Binance
          </button>
          <button :class="{ active: auth.selectedSystem === 'exness' }" @click="selectSystem('exness')">
            Exness MT5
          </button>
        </div>

        <div v-if="auth.selectedSystem === 'binance'" class="key-login-box">
          <p v-if="auth.binanceKeys.any" class="key-ok">
            已检测到 Binance API 密钥（
            <span v-if="auth.binanceKeys.testnet">测试网</span>
            <span v-if="auth.binanceKeys.testnet && auth.binanceKeys.mainnet"> / </span>
            <span v-if="auth.binanceKeys.mainnet">主网</span>
            ），点击即可进入，无需输入账号密码。
          </p>
          <p v-else class="key-missing">
            未检测到密钥。请在项目根目录 <code>setting.json</code> 的 TESTNET / MAINNET 段配置 API_Key 与 Secret_Key，重启后端后即可直接进入。
          </p>
        </div>

        <div v-else class="key-login-box">
          <p v-if="auth.exnessCred.configured" class="key-ok">
            已检测到 Exness 配置（账号 {{ auth.exnessCred.login }} · {{ auth.exnessCred.server }}），点击即可进入，无需输入账号密码。
          </p>
          <p v-else class="key-missing">
            未检测到配置。请在项目根目录 <code>setting.json</code> 的 EXNESS 段配置 login / password / server，重启后端后即可直接进入。
          </p>
        </div>

        <div style="margin-top: 14px; display:flex; gap:10px; align-items:center">
          <button class="refresh-btn" :disabled="auth.selectedSystem === 'exness' && !auth.canLogin" @click="doLogin">登录并进入</button>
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
              v-else-if="platform === 'exness' && m.key === 'strategy' && (runningCount || staleCount)"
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
            <template v-else-if="page !== 'demo-performance' && page !== 'binance-overview'">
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
          <BinanceStrategyPanel v-if="page === 'strategy'" @view-performance="go('demo-performance')" />
          <BinanceEventContracts v-else-if="page === 'event-contracts'" :drilldown="eventDrilldown" />
          <BinanceDemoPerformance v-else-if="page === 'demo-performance'" />
          <BinanceAiAdvisor v-else-if="page === 'ai-advisor'" />
          <BinanceOverview v-else-if="page === 'binance-overview'" @navigate="goFromOverview" />
          <template v-else>
            <section class="card binance-dashboard-intro">
              <div>
                <h2>Binance 现货交易看板</h2>
                <p>查看现货账户、行情、盈亏和成交记录，并管理现货订单。</p>
              </div>
              <button class="refresh-btn" @click="go('event-contracts')">查看事件合约模拟</button>
            </section>
            <section class="grid">
              <AccountCard />
              <ProfitCard />
            </section>
            <KlineChart />
            <TradePanel />
            <TradesTable />
          </template>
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
import axios from 'axios'
import { refreshStrategyLabels } from './utils/strategyLabels'

// 按平台懒加载：选 Binance 不会下载 ExnessPanel（含图表库），反之亦然
const ExnessPanel = defineAsyncComponent(() => import('./components/ExnessPanel.vue'))
const AccountCard = defineAsyncComponent(() => import('./components/AccountCard.vue'))
const ProfitCard = defineAsyncComponent(() => import('./components/ProfitCard.vue'))
const KlineChart = defineAsyncComponent(() => import('./components/KlineChart.vue'))
const TradePanel = defineAsyncComponent(() => import('./components/TradePanel.vue'))
const TradesTable = defineAsyncComponent(() => import('./components/TradesTable.vue'))
const BinanceStrategyPanel = defineAsyncComponent(() => import('./components/BinanceStrategyPanel.vue'))
const BinanceEventContracts = defineAsyncComponent(() => import('./components/BinanceEventContracts.vue'))
const BinanceDemoPerformance = defineAsyncComponent(() => import('./components/BinanceDemoPerformance.vue'))
const BinanceAiAdvisor = defineAsyncComponent(() => import('./components/BinanceAiAdvisor.vue'))
const BinanceOverview = defineAsyncComponent(() => import('./components/BinanceOverview.vue'))

const auth = useAuthStore()
// 先恢复本地选择，再定平台初值，避免读到的还是默认值
auth.loadFromLocal()
const platform = ref(auth.selectedSystem === 'exness' ? 'exness' : 'binance')
const market = useMarketStore()
const account = useAccountStore()
const trade = useTradeStore()
const exness = useExnessStore()
const loginError = ref('')
const eventDrilldown = ref(null)

const exnessMenus = [
  { key: 'overview', label: '总览', icon: '◎', desc: '账户余额、净值与仓位概况' },
  { key: 'market', label: '行情', icon: '▤', desc: 'K 线、指标与买卖信号' },
  { key: 'trade', label: '交易', icon: '⇄', desc: '手动下单与持仓管理' },
  { key: 'risk', label: '风控', icon: '⛨', desc: '单日 / 单笔止盈止损' },
  { key: 'strategy', label: '策略', icon: '⚙', desc: '策略启停、盈亏统计与运行日志' },
]
const binanceMenus = [
  { key: 'binance-overview', label: '总览', icon: '◎', desc: '永续模拟盘收益、策略状态与持仓' },
  { key: 'binance', label: '交易看板', icon: '▤', desc: 'Binance 现货账户、行情与交易' },
  { key: 'event-contracts', label: '事件合约', icon: '◷', desc: 'BTC / ETH 10 分钟模拟事件合约' },
  { key: 'strategy', label: '策略', icon: '⚙', desc: 'Binance 自动策略状态与管理' },
  { key: 'demo-performance', label: '合约模拟收益', icon: '↗', desc: 'BTC 永续策略的模拟盘成交、净盈亏和持仓' },
  { key: 'ai-advisor', label: 'AI 研判', icon: '✻', desc: '本地大模型盘前研判：行情状态、方向倾向与风险点' },
]

const menus = computed(() => (platform.value === 'exness' ? exnessMenus : binanceMenus))
const savedPage = localStorage.getItem('dash_page')
const page = ref(menus.value.some((menu) => menu.key === savedPage) ? savedPage : menus.value[0].key)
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
  if (key !== 'event-contracts') eventDrilldown.value = null
  localStorage.setItem('dash_page', key)
}

function goFromOverview(target, payload = null) {
  go(target)
  if (target === 'event-contracts') eventDrilldown.value = payload
}

function selectSystem(system) {
  auth.selectedSystem = system
  auth.persist()
}

async function doLogin() {
  loginError.value = ''
  if (auth.selectedSystem === 'binance') {
    const keys = await auth.detectBinanceKeys()
    if (!keys.any) {
      loginError.value = '未检测到 Binance 密钥，请在项目根目录 setting.json 配置 TESTNET 或 MAINNET 的 API_Key 与 Secret_Key'
      return
    }
  } else if (!auth.canLogin) {
    loginError.value = '未检测到 Exness 配置，请在 setting.json 的 EXNESS 段配置账号后重启后端'
    return
  }
  try {
    if (auth.selectedSystem === 'exness') {
      await enterExness()
    } else {
      await auth.autoLoginBinance()
      platform.value = 'binance'
      go('binance-overview')
      await refreshBinance()
      account.connect()
      market.startPricePoll()
    }
  } catch (e) {
    loginError.value = e?.response?.data?.detail || e?.message || '登录失败'
  }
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

async function enterExness() {
  // 两个入口（登录页、侧边栏切换）共用：后端已登录则直接进入，否则用 setting.json 配置免登录
  const ok = await auth.checkExnessLogin()
  await auth.autoLoginExness(ok)
  platform.value = 'exness'
  page.value = localStorage.getItem('dash_page') || 'overview'
  if (!exnessMenus.some((m) => m.key === page.value)) page.value = 'overview'
  await exness.refreshAll()
  await pollStatus()
  if (!statusTimer) statusTimer = setInterval(pollStatus, 15000)
}

async function switchPlatform(p) {
  if (p === 'exness') {
    // Exness 免登录：有配置凭证就用配置连 MT5；无配置才回登录页提示
    if (!auth.exnessCred.configured) {
      auth.logout()
      auth.selectedSystem = 'exness'
      auth.persist()
      return
    }
    try {
      await enterExness()
    } catch (e) {
      loginError.value = e?.response?.data?.detail || e?.message || 'Exness 免登录失败'
      auth.logout()
      auth.selectedSystem = 'exness'
      auth.persist()
    }
    return
  }
  // 收益和策略接口需要 Binance 登录态。
  if (auth.binanceKeys.any) await auth.autoLoginBinance()
  platform.value = 'binance'
  go('binance-overview')
  await refreshBinance()
  account.connect()
  market.startPricePoll()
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

// 平台注册策略的显示名：注册表 API 无需 MT5 登录，启动时注入一次即可
// 注册/编辑/注销后的即时刷新由 StrategyRegistryPanel 自己调用 refreshStrategyLabels
async function loadRegisteredLabels() {
  await refreshStrategyLabels()
}

onMounted(async () => {
  // 本地选择已在 setup 阶段恢复
  auth.loadFromLocal()
  loadRegisteredLabels()

  // 同时探测两个平台的配置状态（都只返回布尔/展示信息，不含密钥或密码）
  const [keys] = await Promise.all([auth.detectBinanceKeys(), auth.detectExnessCred()])
  if (keys.default) market.mode = keys.default

  const wantExness = auth.selectedSystem === 'exness'
  // 两个平台都免登录：按用户上次选择的平台进入；所选平台无配置时回退到另一个已配置的平台
  if (wantExness && auth.exnessCred.configured) {
    try {
      await enterExness()
      return
    } catch (e) {
      // 配了凭证但登录失败（如账户失效）：停登录页显示明确错误，不静默跳到别的平台
      loginError.value = e?.response?.data?.detail || e?.message || 'Exness 免登录失败'
      platform.value = 'exness'
      auth.logout()
      return
    }
  } else if (!wantExness && keys.any) {
    await auth.autoLoginBinance()
    platform.value = 'binance'
    if (!binanceMenus.some((menu) => menu.key === page.value)) page.value = 'binance-overview'
    await refreshBinance()
    account.connect()
    market.startPricePoll()
    return
  }

  // 所选平台无配置：尝试另一个已配置的平台，否则停在登录页
  if (!wantExness && auth.exnessCred.configured) {
    try {
      await enterExness()
      return
    } catch (e) {
      loginError.value = e?.response?.data?.detail || e?.message || 'Exness 免登录失败'
      auth.logout()
    }
  } else if (wantExness && keys.any) {
    await auth.autoLoginBinance()
    platform.value = 'binance'
    page.value = 'binance-overview'
    await refreshBinance()
    account.connect()
    market.startPricePoll()
    return
  }

  // 两边都没有可用配置：恢复后端登录态，未登录则停在登录页
  await auth.loadServerAuth()
  platform.value = auth.selectedSystem === 'exness' ? 'exness' : 'binance'
  if (!auth.loggedIn) return
  if (platform.value === 'exness') {
    if (!exnessMenus.some((m) => m.key === page.value)) page.value = 'overview'
    await exness.refreshAll()
    await pollStatus()
    statusTimer = setInterval(pollStatus, 15000)
  } else {
    if (!binanceMenus.some((menu) => menu.key === page.value)) page.value = 'binance-overview'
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

<style scoped>
.binance-dashboard-intro { display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.binance-dashboard-intro h2 { margin: 0 0 6px; }
.binance-dashboard-intro p { margin: 0; color: #94a3b8; }
</style>
