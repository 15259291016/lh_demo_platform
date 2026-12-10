import axios from 'axios'
import { onMounted, onUnmounted, ref } from 'vue'

export const demoStrategyNames = {
  btc_perpetual: 'BTC 永续合约快攻',
  btc_range: 'BTC 永续布林带回归',
}

const calendar = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
})
const moneyFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
const signedFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4, signDisplay: 'exceptZero' })

export const date = (value) => value == null ? '—' : calendar.format(value)
export const money = (value, signed = false) => value == null ? '—' : (signed ? signedFormat : moneyFormat).format(value)
export const side = (value) => value === 'BUY' ? '做多' : '做空'
export const tone = (value) => value > 0 ? 'gain' : value < 0 ? 'loss' : ''

export function useBinanceDemoPerformance({ includeAccount = false } = {}) {
  const days = ref(7)
  const report = ref(null)
  const error = ref('')
  const loading = ref(false)
  let request
  let timer

  async function load(keepPrevious = true) {
    request?.abort()
    if (!keepPrevious) report.value = null
    const current = new AbortController()
    request = current
    loading.value = true
    error.value = ''
    try {
      const { data } = await axios.get('/api/binance/strategies/demo-performance', {
        params: { days: days.value, include_account: includeAccount }, signal: current.signal, timeout: 30000,
      })
      if (request === current) report.value = data
    } catch (exception) {
      if (request === current && !axios.isCancel(exception)) {
        error.value = exception.response?.data?.detail || '加载收益失败，请刷新重试'
      }
    } finally {
      if (request === current) loading.value = false
    }
  }

  onMounted(() => {
    load()
    timer = setInterval(() => { if (!loading.value) load() }, 60_000)
  })
  onUnmounted(() => {
    request?.abort()
    clearInterval(timer)
  })

  return { days, report, error, loading, load }
}
