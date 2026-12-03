import { ref } from 'vue'

// 轻量全局提示：任意组件调用 showToast('ok'|'fail', '文字')
export const toasts = ref([])
let seq = 0

export function showToast(type, text, ms = 3600) {
  const id = ++seq
  toasts.value.push({ id, type, text })
  if (ms > 0) {
    setTimeout(() => dismissToast(id), ms)
  }
  return id
}

export function dismissToast(id) {
  toasts.value = toasts.value.filter((t) => t.id !== id)
}

// 把 axios / 后端错误整理成可读文案
export function failText(msg) {
  const m = String(msg || '').trim()
  if (!m || /Network Error|timeout|ECONN|socket hang up/i.test(m)) {
    return '无法连接后端服务（网络错误）'
  }
  return m
}
