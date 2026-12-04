import axios from 'axios'
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { useMarketStore } from './market'

const api = axios.create({ baseURL: '/api', timeout: 15000 })

export const useAccountStore = defineStore('account', () => {
  const account = ref(null)
  const accountError = ref('')
  const wsConnected = ref(false)

  let ws = null
  let reconnectTimer = null
  let reconnectDelay = 2000
  const MAX_DELAY = 30000

  function connect() {
    const market = useMarketStore()
    if (ws) {
      ws.onclose = null
      ws.close()
      ws = null
    }
    clearTimeout(reconnectTimer)
    wsConnected.value = false

    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const host = import.meta.env.DEV ? location.host : '127.0.0.1:8000'
    ws = new WebSocket(`${proto}://${host}/ws/account?mode=${market.mode}`)

    ws.onopen = () => {
      wsConnected.value = true
      accountError.value = ''
      reconnectDelay = 2000
    }

    ws.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data)
        if (payload.type === 'account') {
          account.value = payload.data
          accountError.value = ''
        } else if (payload.type === 'error') {
          accountError.value = payload.message
        }
      } catch {
        accountError.value = '账户实时推送解析失败'
      }
    }

    ws.onerror = () => {
      wsConnected.value = false
    }

    ws.onclose = () => {
      wsConnected.value = false
      accountError.value = `实时通道断开，${reconnectDelay / 1000}s 后自动重连…`
      reconnectTimer = setTimeout(() => {
        reconnectDelay = Math.min(reconnectDelay * 2, MAX_DELAY)
        connect()
      }, reconnectDelay)
    }
  }

  function disconnect() {
    clearTimeout(reconnectTimer)
    if (ws) {
      ws.onclose = null
      ws.close()
      ws = null
    }
    wsConnected.value = false
  }

  async function loadAccount() {
    const market = useMarketStore()
    accountError.value = ''
    try {
      const { data } = await api.get('/account', { params: { mode: market.mode } })
      account.value = data
    } catch (e) {
      account.value = null
      accountError.value =
        e?.response?.data?.detail ??
        (e?.request ? '后端接口不可达（请确认后端服务在 8000 端口运行）' : e.message)
    }
  }

  function resetReconnect() {
    reconnectDelay = 2000
  }

  return {
    account,
    accountError,
    wsConnected,
    connect,
    disconnect,
    loadAccount,
    resetReconnect,
  }
})

