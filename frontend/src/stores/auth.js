import axios from 'axios'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

const KEY = 'bidemo_auth_v1'
const api = axios.create({ baseURL: '/api', timeout: 15000 })

export const useAuthStore = defineStore('auth', () => {
  const selectedSystem = ref('exness') // binance | exness（默认 Exness MT5）
  const binance = ref({ username: '', password: '' })
  const exness = ref({ username: '', password: '', server: '' })
  const loggedIn = ref(false)

  function loadFromLocal() {
    try {
      const raw = localStorage.getItem(KEY)
      if (!raw) return
      const data = JSON.parse(raw)
      selectedSystem.value = data.selectedSystem || 'exness'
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

  async function loadServerAuth() {
    try {
      const { data } = await api.get('/auth/status')
      const state = data?.auth || {}
      // 只恢复「与用户本地选择一致」的登录态，绝不覆盖用户选择的平台
      const local = selectedSystem.value
      if (local === 'exness' && state?.exness?.logged_in) {
        exness.value = {
          ...exness.value,
          username: String(state.exness.username || ''),
          server: String(state.exness.server || ''),
        }
        loggedIn.value = true
        persist()
        return true
      }
      if (local === 'binance' && state?.binance?.logged_in) {
        binance.value = {
          ...binance.value,
          username: String(state.binance.username || ''),
        }
        loggedIn.value = true
        persist()
        return true
      }
    } catch {
      // 后端未启动或状态不可用时忽略，回退到手动登录
    }
    return false
  }

  function logout() {
    loggedIn.value = false
    persist()
    api.post('/auth/logout').catch(() => {})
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
    loadServerAuth,
    logout,
  }
})
