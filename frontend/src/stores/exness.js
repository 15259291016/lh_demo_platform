import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'

const api = axios.create({ baseURL: '/api/exness' })

export const useExnessStore = defineStore('exness', () => {
  // 账户
  const account = ref(null)
  const accountError = ref('')
  const accountLoading = ref(false)

  // K 线
  const klines = ref([])
  const klinesError = ref('')
  const klinesLoading = ref(false)
  const klinesSymbol = ref('EURUSDm')
  const klinesTimeframe = ref('M5')

  // 信号
  const signal = ref(null)
  const signalError = ref('')

  // 持仓
  const positions = ref([])
  const positionsError = ref('')

  // 下单
  const tradeSymbol = ref('EURUSDm')
  const tradeSide = ref('BUY')
  const tradeLot = ref(0.01)
  const tradeDryRun = ref(true)
  const tradeResult = ref('')
  const tradeSubmitting = ref(false)

  // 网格策略状态
  const gridStatus = ref(null)
  const gridError = ref('')
  const gridLoading = ref(false)
  let gridPollTimer = null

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

  async function loadKlines() {
    klinesError.value = ''
    klinesLoading.value = true
    try {
      const { data } = await api.get('/klines', {
        params: { symbol: klinesSymbol.value, timeframe: klinesTimeframe.value, bars: 200 },
      })
      klines.value = data
    } catch (e) {
      klinesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      klinesLoading.value = false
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
      const { data } = await api.get('/positions', {
        params: { symbol: klinesSymbol.value },
      })
      positions.value = data
    } catch (e) {
      positionsError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function loadGridStatus() {
    gridError.value = ''
    gridLoading.value = true
    try {
      const { data } = await api.get('/grid/status')
      gridStatus.value = data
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

  async function submitOrder() {
    tradeResult.value = ''
    tradeSubmitting.value = true
    try {
      const { data } = await api.post('/trade', {
        symbol: tradeSymbol.value,
        side: tradeSide.value,
        lot: tradeLot.value,
        dry_run: tradeDryRun.value,
      })
      tradeResult.value = `提交成功: status=${data.status}, side=${data.side}, price=${data.price}`
      await loadPositions()
    } catch (e) {
      tradeResult.value = `提交失败: ${e?.response?.data?.detail ?? e.message}`
    } finally {
      tradeSubmitting.value = false
    }
  }

  async function refreshAll() {
    await Promise.all([loadAccount(), loadKlines(), loadSignal(), loadPositions(), loadGridStatus()])
  }

  return {
    account, accountError, accountLoading,
    klines, klinesError, klinesLoading, klinesSymbol, klinesTimeframe,
    signal, signalError,
    positions, positionsError,
    tradeSymbol, tradeSide, tradeLot, tradeDryRun, tradeResult, tradeSubmitting,
    gridStatus, gridError, gridLoading,
    loadAccount, loadKlines, loadSignal, loadPositions, loadGridStatus,
    startGridPoll, stopGridPoll,
    submitOrder, refreshAll,
  }
})

