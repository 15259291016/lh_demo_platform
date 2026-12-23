import axios from 'axios'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })

export const useTradeSlTpStore = defineStore('tradeSlTp', () => {
  const view = ref(null)
  const error = ref('')
  const loading = ref(false)
  const saving = ref(false)

  // 本地编辑态：{ name: { enabled, mode, stop, target, server_sl_tp } }
  const draft = ref({})

  function syncDraft() {
    const next = {}
    for (const s of view.value?.strategies || []) {
      next[s.name] = {
        enabled: !!s.enabled,
        mode: s.mode || 'usd',
        stop: Number(s.stop ?? 0),
        target: Number(s.target ?? 0),
        server_sl_tp: !!s.server_sl_tp,
      }
    }
    draft.value = next
  }

  function row(name) {
    return (view.value?.strategies || []).find((s) => s.name === name) || null
  }

  async function load(silent = false) {
    if (loading.value || saving.value) return
    if (!silent) loading.value = true
    error.value = ''
    // 同 dailyRisk：有未保存改动时不要用刷新结果重建草稿，
    // 否则用户正在填的数字会被抹掉、保存按钮变回「已保存」且点不动
    const editing = dirty.value
    try {
      const { data } = await api.get('/risk/trade')
      view.value = data
      if (!saving.value && !editing && !dirty.value) syncDraft()
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
    } finally {
      loading.value = false
    }
  }

  async function save() {
    saving.value = true
    error.value = ''
    try {
      const { data } = await api.post('/risk/trade', { strategies: draft.value })
      view.value = data
      syncDraft()
      return true
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
      return false
    } finally {
      saving.value = false
    }
  }

  function unitOf(name) {
    return draft.value[name]?.mode === 'price' ? '价差' : 'USD'
  }

  // usd 口径下，按某手数把金额换算成价格距离（后端已按最小手数算好一份）
  function priceAtMin(name, key) {
    const s = row(name)
    if (!s) return 0
    return Number(key === 'stop' ? s.stop_price_at_min : s.target_price_at_min) || 0
  }

  const dirty = computed(() => {
    const rows = view.value?.strategies || []
    if (!rows.length) return false
    return rows.some((s) => {
      const d = draft.value[s.name]
      if (!d) return false
      return d.enabled !== !!s.enabled
        || d.mode !== (s.mode || 'usd')
        || Number(d.stop) !== Number(s.stop ?? 0)
        || Number(d.target) !== Number(s.target ?? 0)
        || !!d.server_sl_tp !== !!s.server_sl_tp
    })
  })

  return {
    view,
    draft,
    error,
    loading,
    saving,
    dirty,
    load,
    save,
    row,
    unitOf,
    priceAtMin,
  }
})
