import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })

export const useStatsStore = defineStore('stats', () => {
  // 统计区间
  const days = ref(30)

  // 汇总
  const summary = ref(null)
  const summaryError = ref('')
  const summaryLoading = ref(false)

  // 成交记录
  const trades = ref([])
  const tradesError = ref('')
  const tradesLoading = ref(false)
  const filterStrategy = ref('')
  const filterSide = ref('')

  async function loadSummary() {
    if (summaryLoading.value) return
    summaryError.value = ''
    summaryLoading.value = true
    try {
      const { data } = await api.get('/stats/summary', { params: { days: days.value } })
      summary.value = data
    } catch (e) {
      summary.value = null
      summaryError.value = e?.response?.data?.detail ?? e.message
    } finally {
      summaryLoading.value = false
    }
  }

  async function loadTrades() {
    if (tradesLoading.value) return
    tradesError.value = ''
    tradesLoading.value = true
    try {
      const params = { days: days.value, limit: 200 }
      if (filterStrategy.value) params.strategy = filterStrategy.value
      if (filterSide.value) params.side = filterSide.value
      const { data } = await api.get('/stats/trades', { params })
      trades.value = data.trades || []
    } catch (e) {
      trades.value = []
      tradesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      tradesLoading.value = false
    }
  }

  async function refresh() {
    // 两个请求共用服务端统计缓存；先让汇总触发构建，再并行的成交表读取缓存。
    await loadSummary()
    await loadTrades()
  }

  function setDays(d) {
    days.value = d
    refresh()
  }

  return {
    days,
    summary,
    summaryError,
    summaryLoading,
    trades,
    tradesError,
    tradesLoading,
    filterStrategy,
    filterSide,
    loadSummary,
    loadTrades,
    refresh,
    setDays,
  }
})
