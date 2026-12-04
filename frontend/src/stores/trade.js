import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { useMarketStore } from './market'

const api = axios.create({ baseURL: '/api', timeout: 15000 })

export const useTradeStore = defineStore('trade', () => {
  const side = ref('BUY')
  const quantity = ref(0.001)
  const paper = ref(true)

  const profit = ref(null)
  const profitError = ref('')

  const trades = ref([])
  const tradesError = ref('')

  const submitting = ref(false)
  const tradeResult = ref('')

  async function loadProfit() {
    const market = useMarketStore()
    profitError.value = ''
    try {
      const { data } = await api.get('/profit', {
        params: { symbol: market.symbol, mode: market.mode },
      })
      profit.value = data
    } catch (e) {
      profit.value = null
      profitError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function loadTrades() {
    const market = useMarketStore()
    tradesError.value = ''
    try {
      const { data } = await api.get('/trades', {
        params: { symbol: market.symbol, limit: 20, mode: market.mode },
      })
      trades.value = data
    } catch (e) {
      trades.value = []
      tradesError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function submitOrder() {
    const market = useMarketStore()
    submitting.value = true
    tradeResult.value = ''
    try {
      const { data } = await api.post(
        '/trade',
        { symbol: market.symbol, side: side.value, quantity: quantity.value },
        { params: { paper: paper.value, mode: market.mode } },
      )
      tradeResult.value = `提交成功: status=${data.status}, mode=${data.mode}, orderId=${data.order_id ?? '-'}`
    } catch (e) {
      tradeResult.value = `提交失败: ${e?.response?.data?.detail ?? e.message}`
    } finally {
      submitting.value = false
    }
  }

  return {
    side,
    quantity,
    paper,
    profit,
    profitError,
    trades,
    tradesError,
    submitting,
    tradeResult,
    loadProfit,
    loadTrades,
    submitOrder,
  }
})

