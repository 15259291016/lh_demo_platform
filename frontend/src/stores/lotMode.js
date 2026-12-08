import axios from 'axios'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })

export const useLotModeStore = defineStore('lotMode', () => {
  const view = ref(null)
  const error = ref('')
  const loading = ref(false)
  const saving = ref(false)
  const savedTip = ref('')

  // 按策略的草稿：{ [name]: { mode, fixed_lot } }
  const draft = ref({})

  const dirty = computed(() => {
    const rows = view.value?.strategies || []
    if (!rows.length) return false
    return rows.some((s) => {
      const d = draft.value[s.name]
      if (!d) return false
      if (String(d.mode) !== String(s.mode)) return true
      // 连胜倍率上限（仅黄金快攻自动模式有值）
      if (s.max_momentum_mult != null && Number(d.max_momentum_mult) !== Number(s.max_momentum_mult)) return true
      // 自动计算模式下输入框是空的，不拿空值和服务端保留的备用手数比较
      if (String(d.mode) === 'auto' || String(s.mode) === 'auto') return false
      return Number(d.fixed_lot) !== Number(s.fixed_lot)
    })
  })

  function syncDraft() {
    const next = {}
    for (const s of view.value?.strategies || []) {
      const mode = s.mode || 'fixed'
      next[s.name] = {
        mode,
        fixed_lot: mode === 'auto' ? null : Number(s.fixed_lot ?? 0.01),
        ...(s.max_momentum_mult != null
          ? { max_momentum_mult: Number(s.max_momentum_mult) }
          : {}),
      }
    }
    draft.value = next
  }

  async function load(silent = false) {
    if (!silent) loading.value = true
    error.value = ''
    // editing 必须在赋值 view 之前取，否则 dirty 会因为草稿还是默认值而变 true
    const editing = dirty.value
    try {
      const { data } = await api.get('/lot')
      view.value = data
      if (!saving.value && !editing) syncDraft()
    } catch (e) {
      error.value = e?.response?.data?.detail ?? e.message
    } finally {
      if (!silent) loading.value = false
    }
  }

  async function save() {
    saving.value = true
    error.value = ''
    try {
      const payload = {}
      for (const [name, d] of Object.entries(draft.value)) {
        const cap = d.max_momentum_mult != null
          ? { max_momentum_mult: Number(d.max_momentum_mult) }
          : {}
        payload[name] = d.mode === 'auto'
          ? { mode: 'auto', ...cap }
          : { mode: d.mode, fixed_lot: Number(d.fixed_lot) || 0.01, ...cap }
      }
      const { data } = await api.post('/lot', { strategies: payload })
      view.value = data
      syncDraft()
      return true
    } catch (e) {
      // 区分「后端返回了错误」和「根本没连上后端」，提示更可读
      error.value = e?.response?.data?.detail
        ?? (e?.response ? e.message : '无法连接后端服务（网络错误）')
      return false
    } finally {
      saving.value = false
    }
  }

  return { view, draft, dirty, loading, saving, error, savedTip, load, save, syncDraft }
})
