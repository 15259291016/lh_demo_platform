<template>
  <div class="toast-host">
    <transition-group name="toast">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="t.type">
        <span class="toast-ico">{{ t.type === 'ok' ? '✓' : '!' }}</span>
        <span class="toast-text">{{ t.text }}</span>
        <button class="toast-close" @click="dismissToast(t.id)">×</button>
      </div>
    </transition-group>
  </div>
</template>

<script setup>
import { toasts, dismissToast } from '../utils/toast'
</script>

<style scoped>
.toast-host {
  position: fixed;
  top: 18px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 9999;
  display: flex;
  flex-direction: column;
  gap: 8px;
  pointer-events: none;
}
.toast {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 260px;
  max-width: 560px;
  padding: 11px 14px;
  border-radius: 10px;
  font-size: 13px;
  background: rgba(15, 23, 42, 0.96);
  box-shadow: 0 10px 30px rgba(0, 0, 0, 0.45);
  pointer-events: auto;
}
.toast.ok { border: 1px solid rgba(34, 197, 94, 0.6); color: #bbf7d0; }
.toast.fail { border: 1px solid rgba(244, 63, 94, 0.6); color: #fecdd3; }
.toast-ico {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 700;
  flex: none;
}
.toast.ok .toast-ico { background: rgba(34, 197, 94, 0.2); color: #4ade80; }
.toast.fail .toast-ico { background: rgba(244, 63, 94, 0.2); color: #fb7185; }
.toast-text { flex: 1; }
.toast-close {
  border: none;
  background: transparent;
  color: inherit;
  font-size: 16px;
  line-height: 1;
  padding: 0 2px;
  cursor: pointer;
  opacity: 0.7;
}
.toast-enter-active, .toast-leave-active { transition: all 0.2s ease; }
.toast-enter-from, .toast-leave-to { opacity: 0; transform: translateY(-8px); }
</style>
