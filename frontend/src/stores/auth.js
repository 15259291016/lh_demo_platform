import axios from 'axios'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

const KEY = 'bidemo_auth_v1'
const api = axios.create({ baseURL: '/api' })

export const useAuthStore = defineStore('auth', () => {
  const selectedSystem = ref('binance') // binance | exness
  const binance = ref({ username: '', password: '' })
  const exness = ref({ username: '', password: '', server: '' })
  const loggedIn = ref(false)

  function loadFromLocal() {
    try {
      const raw = localStorage.getItem(KEY)
      if (!raw) return
      const data = JSON.parse(raw)
      selectedSystem.value = data.selectedSystem || 'binance'
      binance.value = { ...(data.binance || binance.value) }
      exness.value = { ...(data.exness || exness.value) }
      loggedIn.value = Boolean(data.loggedIn)
    } catch {
      // ignore
    }
  }

  function persist() {
    localStorage.setItem(
      KEY,
      JSON.stringify({
        selectedSystem: selectedSystem.value,
        binance: binance.value,
        exness: exness.value,
        loggedIn: loggedIn.value,
      }),
    )
  }

  const canLogin = computed(() => {
    if (selectedSystem.value === 'binance') {
      return Boolean(binance.value.username && binance.value.password)
    }
    return Boolean(exness.value.username && exness.value.password && exness.value.server)
  })

  async function login() {
    if (!canLogin.value) return { ok: false, message: '请完整填写登录信息' }

    try {
      if (selectedSystem.value === 'binance') {
        await api.post('/auth/binance/login', {
          username: binance.value.username,
          password: binance.value.password,
        })
      } else {
        await api.post('/auth/exness/login', {
          username: exness.value.username,
          password: exness.value.password,
          server: exness.value.server,
        })
      }
      loggedIn.value = true
      persist()
      return { ok: true }
    } catch (e) {
      return { ok: false, message: e?.response?.data?.detail ?? e.message }
    }
  }

  function logout() {
    loggedIn.value = false
    persist()
  }

  return {
    selectedSystem,
    binance,
    exness,
    loggedIn,
    canLogin,
    loadFromLocal,
    persist,
    login,
    logout,
  }
})
