import axios from 'axios'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })

export const useDailyRiskStore = defineStore('dailyRisk', () => {
  const view = ref(null)
  const error = ref('')
  const loading = ref(false)
  const saving = ref(false)

  // 本地编辑态：{ name: { enabled, mode, target, stop } }
  const draft = ref({})

  function syncDraft() {
    const next = {}
    for (const s of view.value?.strategies || []) {
      next[s.name] = {
        enabled: !!s.enabled,
        mode: s.mode || 'usd',
        target: Number(s.target ?? 0),
        stop: Number(s.stop ?? 0),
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
    // 请求前先记下当前是否「有未保存改动」。
    // 刷新回来的数据只能用来更新展示（盈亏、锁定状态等），不能无条件重建草稿：
    // 否则用户正在输入的数字会被静默抹回旧值，dirty 变 false，
    // 保存按钮回退成「已保存」并置灰点不动 —— 表现就是「改了但保存不了」。
    const editing = dirty.value
    try {
      const { data } = await api.get('/risk/daily')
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
      const { data } = await api.post('/risk/daily', { strategies: draft.value })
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

  async function resume(name) {
    error.value = ''
    try {
      await api.post('/risk/daily/resume', null, { params: { name } })
      await load()
      // 解除后立即复核：若当日盈亏仍超过阈值，策略会在下一轮扫描再次锁定
      return !row(name)?.locked
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
      return false
    }
  }

  // 按当前模式把输入值换算成 USD（用于界面提示）
  function toUsd(name, key) {
    const d = draft.value[name]
    if (!d) return 0
    const raw = Number(d[key] || 0)
    if (d.mode === 'principal_pct') {
      const principal = Number(view.value?.principal || 0)
      return principal > 0 ? +(principal * raw / 100).toFixed(2) : 0
    }
    return +raw.toFixed(2)
  }

  const dirty = computed(() => {
    const rows = view.value?.strategies || []
    if (!rows.length) return false
    return rows.some((s) => {
      const d = draft.value[s.name]
      if (!d) return false
      return d.enabled !== !!s.enabled
        || d.mode !== (s.mode || 'usd')
        || Number(d.target) !== Number(s.target ?? 0)
        || Number(d.stop) !== Number(s.stop ?? 0)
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
    resume,
    row,
    toUsd,
  }
})
