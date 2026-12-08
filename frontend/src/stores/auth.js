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
  // Binance 密钥状态（仅布尔值，密钥内容始终留在后端 setting.json）
  const binanceKeys = ref({ testnet: false, mainnet: false, default: 'testnet', any: false })
  // Exness 凭证状态（仅账号/服务器展示信息 + 布尔，密码始终留在后端 setting.json）
  const exnessCred = ref({ configured: false, login: '', server: '' })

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
      // Binance 用密钥登录：只要后端检测到任一模式配置密钥即可进入
      return Boolean(binanceKeys.value.any)
    }
    // Exness 也改为密钥/配置登录：后端检测到配置凭证即可进入，前端不再收集密码
    return Boolean(exnessCred.value.configured)
  })

  async function login() {
    if (!canLogin.value) {
      return selectedSystem.value === 'binance'
        ? { ok: false, message: '未检测到 Binance 密钥，请在 setting.json 配置后重启后端' }
        : { ok: false, message: '未检测到 Exness 配置，请在 setting.json 的 EXNESS 段配置账号后重启后端' }
    }

    try {
      if (selectedSystem.value === 'binance') {
        // 密钥即凭证，无需用户名密码
        await autoLoginBinance()
      } else {
        await autoLoginExness()
      }
      return { ok: true }
    } catch (e) {
      return { ok: false, message: e?.response?.data?.detail ?? e.message }
    }
  }

  // 探测后端是否已配置 Binance 密钥；只拿布尔结果，不接触密钥值
  async function detectBinanceKeys() {
    try {
      const { data } = await api.get('/binance/key-status')
      binanceKeys.value = data?.keys || binanceKeys.value
      return binanceKeys.value
    } catch {
      return binanceKeys.value
    }
  }

  // 探测后端是否已配置 Exness 凭证；只拿账号/服务器展示信息与布尔，不接触密码
  async function detectExnessCred() {
    try {
      const { data } = await api.get('/auth/exness/credential-status')
      exnessCred.value = data?.credentials || exnessCred.value
      // 同步展示信息到本地 exness 对象（server 供界面显示，password 永远不落前端）
      exness.value = {
        username: exnessCred.value.login || '',
        server: exnessCred.value.server || '',
        password: '',
      }
      return exnessCred.value
    } catch {
      return exnessCred.value
    }
  }

  // 轻量检查后端 Exness 是否已登录（不改平台、不改本地状态）
  async function checkExnessLogin() {
    try {
      const { data } = await api.get('/auth/status')
      return Boolean(data?.auth?.exness?.logged_in)
    } catch {
      return false
    }
  }

  // Exness 免登录：后端用 setting.json 配置连接 MT5，前端不收集账号密码
  async function autoLoginExness(alreadyConnected = false) {
    if (!alreadyConnected) await api.post('/auth/exness/auto-login', null, { timeout: 70000 })
    exness.value = {
      username: exnessCred.value.login || '',
      server: exnessCred.value.server || '',
      password: '',
    }
    selectedSystem.value = 'exness'
    loggedIn.value = true
    persist()
  }

  // Binance 免登录：密钥即凭证，后端登记演示登录态以保持一致，前端不收集用户名密码
  async function autoLoginBinance() {
    try {
      await api.post('/auth/binance/login', { username: 'api-key-user', password: 'configured' })
    } catch {
      // 后端未就绪时不影响前端进入看板，数据接口自身会校验密钥
    }
    binance.value = { ...binance.value, username: 'API Key 已配置' }
    selectedSystem.value = 'binance'
    loggedIn.value = true
    persist()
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
    // 后端对应平台未登录：清掉本地残留的登录态，避免 onMounted 误走该平台
    // 的 refreshAll（Exness 分支会请求 /api/exness/* 并拉起 MT5 终端）
    loggedIn.value = false
    persist()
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
    binanceKeys,
    detectBinanceKeys,
    exnessCred,
    detectExnessCred,
    checkExnessLogin,
    autoLoginBinance,
    autoLoginExness,
    loadServerAuth,
    logout,
  }
})
