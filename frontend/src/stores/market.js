import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'

const api = axios.create({ baseURL: '/api', timeout: 15000 })

export const useMarketStore = defineStore('market', () => {
  const symbol = ref('BTCUSDT')
  const mode = ref('testnet')

  const livePrice = ref(null)
  const livePriceTime = ref('')
  const priceError = ref('')

  const klines = ref([])
  const klinesInterval = ref('1h')
  const klinesError = ref('')
  const klinesLoading = ref(false)

  let priceTimer = null

  const modeParams = () => ({ mode: mode.value })

  async function loadLivePrice() {
    priceError.value = ''
    try {
      const { data } = await api.get('/price', {
        params: { symbol: symbol.value, ...modeParams() },
      })
      livePrice.value = data.price
      livePriceTime.value = new Date().toLocaleTimeString()
    } catch (e) {
      priceError.value = e?.response?.data?.detail ?? e.message
    }
  }

  async function loadKlines() {
    klinesError.value = ''
    klinesLoading.value = true
    try {
      const { data } = await api.get('/klines', {
        params: {
          symbol: symbol.value,
          interval: klinesInterval.value,
          limit: 200,
          ...modeParams(),
        },
      })
      klines.value = data
    } catch (e) {
      klinesError.value = e?.response?.data?.detail ?? e.message
    } finally {
      klinesLoading.value = false
    }
  }

  function startPricePoll() {
    stopPricePoll()
    priceTimer = setInterval(loadLivePrice, 3000)
  }

  function stopPricePoll() {
    if (priceTimer) {
      clearInterval(priceTimer)
      priceTimer = null
    }
  }

  return {
    symbol,
    mode,
    livePrice,
    livePriceTime,
    priceError,
    klines,
    klinesInterval,
    klinesError,
    klinesLoading,
    loadLivePrice,
    loadKlines,
    startPricePoll,
    stopPricePoll,
  }
})

