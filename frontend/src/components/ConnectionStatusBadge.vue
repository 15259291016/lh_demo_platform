<template>
  <span class="conn-badge" :class="cls" :title="fullTitle">
    <i class="conn-dot" />
    {{ label }}
  </span>
</template>

<script setup>
import { computed } from 'vue'

// 连接状态徽标：只表达连接/数据维度，统一用中性色（青/琥珀/灰/紫），
// 不复用 .up/.down 的涨跌红绿，避免用户把连接状态误读成盈亏方向。
const props = defineProps({
  state: { type: String, default: 'unknown' },
  reason: { type: String, default: '' },
})

const MAP = {
  connected:       { label: '已连接',     cls: 'ok' },
  degraded:        { label: '数据降级',   cls: 'warn' },
  reconnecting:    { label: '恢复中',     cls: 'warn' },
  recovering:      { label: '恢复中',     cls: 'warn' },
  offline:         { label: '终端离线',   cls: 'idle' },
  not_logged_in:   { label: '未登录',     cls: 'idle' },
  account_mismatch:{ label: '账户不匹配', cls: 'alert' },
  unknown:         { label: '状态未知',   cls: 'idle' },
}

const meta = computed(() => MAP[props.state] || MAP.unknown)
const label = computed(() => meta.value.label)
const cls = computed(() => meta.value.cls)
const fullTitle = computed(() => {
  const base = `连接状态：${label.value}`
  return props.reason ? `${base} · ${props.reason}` : base
})
</script>

<style scoped>
.conn-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 1.6;
  border: 1px solid rgba(148, 163, 184, 0.35);
  color: #cbd5e1;
  background: rgba(148, 163, 184, 0.08);
  white-space: nowrap;
}
.conn-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}
.conn-badge.ok    { color: #7dd3fc; border-color: rgba(56, 189, 248, 0.5);  background: rgba(56, 189, 248, 0.10); }
.conn-badge.warn  { color: #fcd34d; border-color: rgba(245, 158, 11, 0.5);  background: rgba(245, 158, 11, 0.10); }
.conn-badge.idle  { color: #94a3b8; border-color: rgba(148, 163, 184, 0.35); background: rgba(148, 163, 184, 0.08); }
.conn-badge.alert { color: #c4b5fd; border-color: rgba(167, 139, 250, 0.5); background: rgba(167, 139, 250, 0.10); }
</style>
