import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'

const api = axios.create({ baseURL: '/api', timeout: 15000 })

export const useBinanceStrategyStore = defineStore('binanceStrategies', () => {
  const catalog = ref([])
  const strategies = ref({})
  const error = ref('')
  const actionLoading = ref('')
  const logs = ref({})

  async function loadStrategies() {
    error.value = ''
    try {
      const [catalogResponse, statusResponse] = await Promise.all([
        api.get('/binance/strategies'),
        api.get('/binance/strategies/status'),
      ])
      catalog.value = catalogResponse.data?.strategies ?? []
      strategies.value = statusResponse.data?.strategies ?? {}
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function startStrategy(name) {
    actionLoading.value = `start:${name}`
    try {
      await api.post(`/binance/strategies/${encodeURIComponent(name)}/start`)
      await loadStrategies()
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
    } finally { actionLoading.value = '' }
  }

  async function stopStrategy(name) {
    actionLoading.value = `stop:${name}`
    try {
      await api.post(`/binance/strategies/${encodeURIComponent(name)}/stop`)
      await loadStrategies()
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
    } finally { actionLoading.value = '' }
  }

  async function validateConfig(name, config) {
    try {
      const { data } = await api.post(`/binance/strategies/${encodeURIComponent(name)}/validate`, config)
      return { ok: true, config: data?.config ?? {} }
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
      return { ok: false, error: error.value }
    }
  }

  async function loadLogs(name, lines = 120) {
    try {
      const { data } = await api.get(`/binance/strategies/${encodeURIComponent(name)}/logs`, { params: { lines } })
      logs.value = { ...logs.value, [name]: (data?.lines ?? []).join('\n') }
    } catch (e) { error.value = e?.response?.data?.detail ?? e.message }
  }

  return { catalog, strategies, error, actionLoading, logs, loadStrategies, startStrategy, stopStrategy, validateConfig, loadLogs }
})
