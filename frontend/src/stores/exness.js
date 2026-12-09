import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })

export const useExnessStore = defineStore('exness', () => {
  // 账户
  const account = ref(null)
  const accountError = ref('')
  const accountLoading = ref(false)

  // K 线
  const klines = ref([])
  const klinesError = ref('')
  const klinesLoading = ref(false)
  const klinesSymbol = ref('XAUUSDm')
  const klinesTimeframe = ref('M5')

  // 信号
  const signal = ref(null)
  const signalError = ref('')

  // 持仓
  const positions = ref([])
  const positionsError = ref('')

  // 下单
  const tradeSymbol = ref('XAUUSDm')
  const tradeSide = ref('BUY')
  const tradeLot = ref(0.01)
  const tradeDryRun = ref(false)
  const tradeResult = ref('')
  const tradeSubmitting = ref(false)

  // 网格策略状态
  const gridStatus = ref(null)
  const gridError = ref('')
  const gridLoading = ref(false)
  let gridPollTimer = null
  let gridWs = null

  // 黄金策略进程管理
  const strategies = ref({})
  const strategiesError = ref('')
  const strategyActionLoading = ref('')
  const strategyLogs = ref({})

  // ── 数据加载 ──────────────────────────────────────────────────────
  async function loadAccount() {
    accountError.value = ''
    accountLoading.value = true
    try {
      const { data } = await api.get('/account')
      account.value = data
    } catch (e) {
      account.value = null
      accountError.value = e?.response?.data?.detail ?? e.message
    } finally {
      accountLoading.value = false
    }
  }

  async function loadKlines(options = {}) {
    const { silent = false } = options
    klinesError.value = ''
    if (!silent) klinesLoading.value = true
    try {
      const { data } = await api.get('/klines', {
        // 拉取更多历史，支持左右拖动查看更早K线
        params: { symbol: klinesSymbol.value, timeframe: klinesTimeframe.value, bars: 200 },
      })
      klines.value = data
    } catch (e) {
      klinesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      if (!silent) klinesLoading.value = false
    }
  }

  async function loadSignal() {
    signalError.value = ''
    try {
      const { data } = await api.get('/signal', {
        params: { symbol: klinesSymbol.value, timeframe: klinesTimeframe.value },
      })
      signal.value = data
    } catch (e) {
      signalError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function loadPositions() {
    positionsError.value = ''
    try {
      const { data } = await api.get('/positions')
      positions.value = data
    } catch (e) {
      positionsError.value = e?.response?.data?.detail ?? e.message
    }
  }

  // 策略成交记录（用于 K 线图上的 B/S 标记）
  const tradeMarks = ref([])
  const tradeMarksError = ref('')
  // 成交记录表格（可按天/策略筛选），与 K 线 B/S 标记分开，避免筛选影响图表
  const tradeRows = ref([])

  async function loadTradeMarks(days = 3, force = false, strategy = '') {
    tradeMarksError.value = ''
    try {
      const { data } = await api.get('/stats/trades', {
        // force=true 绕过后端 15s 缓存：刚开/平仓后要立刻看到记录
        params: {
          days,
          limit: 500,
          ...(force ? { refresh: 1 } : {}),
          ...(strategy ? { strategy } : {}),
        },
      })
      tradeMarks.value = data?.trades || []
    } catch (e) {
      tradeMarksError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function loadTradeRows(days = 3, strategy = '') {
    tradeMarksError.value = ''
    try {
      const { data } = await api.get('/stats/trades', {
        params: { days, limit: 500, ...(strategy ? { strategy } : {}) },
      })
      tradeRows.value = data?.trades || []
    } catch (e) {
      tradeMarksError.value = e?.response?.data?.detail ?? e.message
    }
  }

  // 网格监控唯一写入口：原地更新、保持对象引用稳定，避免整块替换导致面板重挂载。
  // 字段级 diff：只有值真的变化才赋值，减少无谓的响应式触发（100ms 推送下尤其重要）。
  function applyGridStatus(data) {
    if (!data) return
    const cur = gridStatus.value
    if (!cur || typeof cur !== 'object') {
      gridStatus.value = { ...data }
      return
    }
    for (const [key, val] of Object.entries(data)) {
      const old = cur[key]
      if (Array.isArray(val)) {
        if (JSON.stringify(old) !== JSON.stringify(val)) cur[key] = val
      } else if (old !== val) {
        cur[key] = val
      }
    }
  }

  async function loadGridStatus() {
    gridError.value = ''
    gridLoading.value = true
    try {
      const { data } = await api.get('/grid/status')
      applyGridStatus(data)
    } catch (e) {
      gridError.value = e?.response?.data?.detail ?? e.message
    } finally {
      gridLoading.value = false
    }
  }

  function startGridPoll(intervalMs = 10000) {
    stopGridPoll()
    loadGridStatus()
    gridPollTimer = setInterval(loadGridStatus, intervalMs)
  }

  function stopGridPoll() {
    if (gridPollTimer) { clearInterval(gridPollTimer); gridPollTimer = null }
  }

  function startGridWs() {
    stopGridWs()
    gridError.value = ''
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const url = `${proto}://${window.location.host}/ws/exness/grid`
    gridWs = new WebSocket(url)

    gridWs.onopen = () => {
      gridLoading.value = false
    }

    gridWs.onmessage = (evt) => {
      try {
        const payload = JSON.parse(evt.data)
        if (payload?.type === 'grid_status') {
          applyGridStatus(payload.data)
        } else if (payload?.type === 'error') {
          gridError.value = payload.message || '实时推送异常'
        }
      } catch (e) {
        gridError.value = e?.message || '实时数据解析失败'
      }
    }

    gridWs.onerror = () => {
      gridError.value = 'Exness 实时连接失败，已回退轮询模式'
      startGridPoll(3000)
    }

    gridWs.onclose = () => {
      if (!gridPollTimer) {
        startGridPoll(3000)
      }
    }
  }

  function stopGridWs() {
    if (gridWs) {
      gridWs.close()
      gridWs = null
    }
  }

  async function loadStrategies() {
    strategiesError.value = ''
    try {
      const { data } = await api.get('/strategies/status')
      strategies.value = data?.strategies ?? {}
    } catch (e) {
      strategiesError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function startStrategy(name) {
    strategyActionLoading.value = `start:${name}`
    try {
      await api.post(`/strategies/${name}/start`)
      await loadStrategies()
    } catch (e) {
      strategiesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      strategyActionLoading.value = ''
    }
  }

  async function stopStrategy(name) {
    strategyActionLoading.value = `stop:${name}`
    try {
      await api.post(`/strategies/${name}/stop`)
      await loadStrategies()
    } catch (e) {
      strategiesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      strategyActionLoading.value = ''
    }
  }

  async function loadStrategyLogs(name, lines = 80) {
    try {
      const { data } = await api.get(`/strategies/${name}/logs`, { params: { lines } })
      strategyLogs.value = {
        ...strategyLogs.value,
        [name]: (data?.lines ?? []).join('\n'),
      }
    } catch (e) {
      strategiesError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function closePosition(ticket) {
    try {
      await api.post(`/positions/${ticket}/close`)
      await loadPositions()
      await loadAccount()
      await loadGridStatus()
      tradeResult.value = `平仓成功: ticket=${ticket}`
    } catch (e) {
      tradeResult.value = `平仓失败: ${e?.response?.data?.detail ?? e.message}`
    }
  }

  async function closeAllBySymbol(symbol = tradeSymbol.value || klinesSymbol.value) {
    try {
      const { data } = await api.post('/positions/close-all', null, { params: { symbol } })
      await loadPositions()
      await loadAccount()
      await loadGridStatus()

      const closedTickets = Array.isArray(data?.closed_tickets) ? data.closed_tickets : []
      const failedTickets = Array.isArray(data?.failed_tickets) ? data.failed_tickets : []

      let msg = `全平完成: symbol=${symbol}, closed=${closedTickets.length}`
      if (failedTickets.length) {
        const failedPreview = failedTickets
          .map((x) => (typeof x === 'object' ? `${x.ticket}:${x.error || 'error'}` : String(x)))
          .slice(0, 3)
          .join(', ')
        msg += `, failed=${failedTickets.length} [${failedPreview}${failedTickets.length > 3 ? ', ...' : ''}]`
      }
      tradeResult.value = msg
    } catch (e) {
      tradeResult.value = `全平失败: ${e?.response?.data?.detail ?? e.message}`
    }
  }

  async function submitOrder() {
    tradeResult.value = ''
    tradeSubmitting.value = true
    try {
      const { data } = await api.post('/trade', {
        symbol: tradeSymbol.value,
        side: tradeSide.value,
        lot: tradeLot.value,
        dry_run: false,
      })

      if (data?.status === 'OK' || data?.status === 'DRY_RUN') {
        tradeResult.value = `提交成功: status=${data.status}, side=${data.side}, price=${data.price}`
      } else {
        tradeResult.value = `提交失败: status=${data?.status ?? 'UNKNOWN'}, retcode=${data?.retcode ?? '-'}, comment=${data?.comment ?? '-'}`
      }

      await loadPositions()
    } catch (e) {
      tradeResult.value = `提交失败: ${e?.response?.data?.detail ?? e.message}`
    } finally {
      tradeSubmitting.value = false
    }
  }

  async function refreshAll() {
    await Promise.all([loadAccount(), loadKlines(), loadSignal(), loadPositions(), loadGridStatus(), loadStrategies()])
  }

  return {
    account, accountError, accountLoading,
    klines, klinesError, klinesLoading, klinesSymbol, klinesTimeframe,
    signal, signalError,
    positions, positionsError,
    tradeMarks, tradeMarksError, loadTradeMarks, tradeRows, loadTradeRows,
    tradeSymbol, tradeSide, tradeLot, tradeDryRun, tradeResult, tradeSubmitting,
    gridStatus, gridError, gridLoading,
    strategies, strategiesError, strategyActionLoading, strategyLogs,
    loadAccount, loadKlines, loadSignal, loadPositions, loadGridStatus,
    loadStrategies, startStrategy, stopStrategy, loadStrategyLogs,
    startGridPoll, stopGridPoll, startGridWs, stopGridWs,
    closePosition, closeAllBySymbol,
    submitOrder, refreshAll,
  }
})

