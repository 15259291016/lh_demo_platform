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
  let gridRequestPending = false

  // 黄金策略进程管理
  const strategies = ref({})
  const strategiesError = ref('')
  const strategyActionLoading = ref('')
  const strategyLogs = ref({})

  // E3：策略运行状态（连接/心跳/数据/当日锁/持仓保护）
  // 冻结契约 1.3：新字段直接挂在 strategies[id] 上；兼容 recovery 嵌套形态
  const strategyRuntime = ref({})

  // E3：健康状态（/api/health + /api/exness/health）
  const apiHealth = ref(null)
  const mt5Health = ref(null)
  let healthPollTimer = null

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
  // 成交记录表格（可按天/策略筛选），与 K 线 B/S 标记分开，避免筛选影响图表。
  // 独立错误/加载状态：图表轮询成功不能清掉表格的错误提示；失败时禁用 CSV 防导出旧数据。
  const tradeRows = ref([])
  const tradeRowsError = ref('')
  const tradeRowsLoading = ref(false)
  const tradeRowsTotal = ref(0) // 当前筛选的命中总数（后端 count，含未展示部分）
  let tradeRowsSeq = 0 // 请求序号：只有最新一次请求能写入，旧响应返回时丢弃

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

  /**
   * 加载成交表。force=true 跳过后端缓存（手动刷新）。
   * 每次调用自增序号，只有最新序号的响应能写入数据/错误/总数——
   * 解决"连续切换筛选时旧请求后返回覆盖新结果"。后台兜底刷新也走这里，
   * 因此显式换筛选与后台刷新并发时同样以最后一次请求为准。
   */
  async function loadTradeRows(days = 3, strategy = '', force = false) {
    const seq = ++tradeRowsSeq
    tradeRowsLoading.value = true
    tradeRowsError.value = ''
    try {
      const { data } = await api.get('/stats/trades', {
        params: {
          days,
          limit: 500,
          ...(force ? { refresh: 1 } : {}),
          ...(strategy ? { strategy } : {}),
        },
      })
      if (seq !== tradeRowsSeq) return // 旧请求：丢弃
      tradeRows.value = data?.trades || []
      tradeRowsTotal.value = Number(data?.count ?? data?.trades?.length ?? 0)
    } catch (e) {
      if (seq !== tradeRowsSeq) return
      // 失败时保留旧行不清空，但记录错误并禁用导出（前端按钮绑定 tradeRowsError）
      tradeRowsError.value = e?.response?.data?.detail ?? e.message
    } finally {
      if (seq === tradeRowsSeq) tradeRowsLoading.value = false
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
    if (gridRequestPending) return
    gridRequestPending = true
    gridError.value = ''
    gridLoading.value = true
    try {
      const { data } = await api.get('/grid/status')
      applyGridStatus(data)
    } catch (e) {
      gridError.value = e?.response?.data?.detail ?? e.message
    } finally {
      gridRequestPending = false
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

  // 把单个策略的状态归一化为 E3 展示模型，字段缺失一律走 unknown / null / 空，
  // 避免把「上一个进程留下的陈旧状态」误判为当前状态（契约 1.3 PID 守卫）。
  function normalizeRuntime(s = {}) {
    const r = (s && typeof s.recovery === 'object' && s.recovery) ? s.recovery : (s || {})
    const lock = r.daily_lock && typeof r.daily_lock === 'object'
      ? r.daily_lock
      : { locked: !!r.daily_locked, kind: '', at: '' }
    return {
      connection: r.connection ?? 'unknown',
      heartbeat_at: r.heartbeat_at ?? null,
      data_at: r.data_at ?? r.last_data_at ?? null,
      data_age_seconds: r.data_age_seconds ?? null,
      reason: r.reason ?? r.reason_code ?? '',
      daily_lock: {
        locked: !!lock.locked,
        kind: lock.kind ?? '',
        at: lock.at ?? '',
      },
      boot_id: r.boot_id ?? r.run_id ?? '',
      boot_at: r.boot_at ?? null,
      positions_unprotected: Number(r.positions_unprotected ?? 0) || 0,
    }
  }

  async function loadStrategies() {
    strategiesError.value = ''
    try {
      const { data } = await api.get('/strategies/status')
      const map = data?.strategies ?? {}
      strategies.value = map
      const runtime = {}
      for (const [name, s] of Object.entries(map || {})) {
        runtime[name] = normalizeRuntime(s)
      }
      strategyRuntime.value = runtime
    } catch (e) {
      strategiesError.value = e?.response?.data?.detail ?? e.message
    }
  }

  // E3 健康轮询：两个独立接口都要读，任一失败只把对应状态置 unknown，
  // 不清空另一份数据，保证「API 可用性」与「MT5 连接」分别呈现。
  async function loadHealth() {
    try {
      const { data } = await axios.get('/api/health', { timeout: 15000 })
      apiHealth.value = data ?? null
    } catch (e) {
      apiHealth.value = {
        ok: false, api: 'down', mt5: 'unknown',
        reason: e?.response?.data?.detail ?? e.message,
      }
    }
    try {
      const { data } = await axios.get('/api/exness/health', { timeout: 15000 })
      mt5Health.value = data ?? null
    } catch (e) {
      mt5Health.value = {
        ok: false, platform: 'exness', mt5: 'unknown', mt5_available: false,
        reason: e?.response?.data?.detail ?? e.message,
      }
    }
  }

  function startHealthPoll(intervalMs = 12000) {
    stopHealthPoll()
    // refreshAll() 通常已经拉过一次，这里只在确实没有数据时补拉，避免重复请求
    if (!mt5Health.value) loadHealth()
    healthPollTimer = setInterval(loadHealth, intervalMs)
  }

  function stopHealthPoll() {
    if (healthPollTimer) { clearInterval(healthPollTimer); healthPollTimer = null }
  }

  async function startStrategy(name, force = false) {
    strategyActionLoading.value = `start:${name}`
    try {
      await api.post(`/strategies/${name}/start`, null, { params: force ? { force: true } : {} })
      delete strategyStopInfo.value[name]
      await loadStrategies()
    } catch (e) {
      strategiesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      strategyActionLoading.value = ''
    }
  }

  // 停止后按 magic 查到的持仓信息（进程停止 ≠ 持仓清空，独立展示）
  const strategyStopInfo = ref({})

  async function stopStrategy(name) {
    strategyActionLoading.value = `stop:${name}`
    try {
      const { data } = await api.post(`/strategies/${name}/stop`)
      strategyStopInfo.value = {
        ...strategyStopInfo.value,
        [name]: {
          open_positions: data?.open_positions ?? 0,
          unprotected_positions: data?.unprotected_positions ?? 0,
          requires_action: !!data?.requires_action,
        },
      }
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
    await Promise.all([
      loadAccount(), loadKlines(), loadSignal(), loadPositions(),
      loadGridStatus(), loadStrategies(), loadHealth(),
    ])
  }

  return {
    account, accountError, accountLoading,
    klines, klinesError, klinesLoading, klinesSymbol, klinesTimeframe,
    signal, signalError,
    positions, positionsError,
    tradeMarks, tradeMarksError, loadTradeMarks,
    tradeRows, tradeRowsError, tradeRowsLoading, tradeRowsTotal, loadTradeRows,
    tradeSymbol, tradeSide, tradeLot, tradeDryRun, tradeResult, tradeSubmitting,
    gridStatus, gridError, gridLoading,
    strategies, strategiesError, strategyActionLoading, strategyLogs, strategyRuntime,
    strategyStopInfo,
    apiHealth, mt5Health,
    loadAccount, loadKlines, loadSignal, loadPositions, loadGridStatus,
    loadStrategies, startStrategy, stopStrategy, loadStrategyLogs,
    loadHealth, startHealthPoll, stopHealthPoll,
    startGridPoll, stopGridPoll, startGridWs, stopGridWs,
    closePosition, closeAllBySymbol,
    submitOrder, refreshAll,
  }
})

