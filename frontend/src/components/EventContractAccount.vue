<template>
  <div class="event-account">
    <div class="account-header">
      <h2>事件合约模拟账户</h2>
      <slot />
    </div>
    <p class="empty-tip">系统账本 · 模拟 USDT · 手动和策略订单共用余额</p>
    <p v-if="error" class="error-tip" role="alert">{{ error }}<template v-if="account">。以下为上次成功加载的数据。</template></p>
    <dl v-if="account" class="account-metrics">
      <div v-for="[key, label] in fields" :key="key">
        <dt>{{ label }}</dt>
        <dd :class="key === 'realized_pnl' ? tone(account[key]) : ''">{{ format(account[key], key === 'realized_pnl') }}</dd>
      </div>
    </dl>
    <p v-else-if="!error" class="empty-tip" role="status">正在读取事件合约余额…</p>
  </div>
</template>

<script setup>
import { tone } from '../composables/useBinanceDemoPerformance'

defineProps({
  account: { type: Object, default: null },
  error: { type: String, default: '' },
})

const fields = [
  ['available_balance', '可用余额'],
  ['reserved', '待结算本金'],
  ['wallet_balance', '账面余额'],
  ['realized_pnl', '已结算盈亏'],
  ['initial_balance', '初始模拟资金'],
]
const decimals = { minimumFractionDigits: 2, maximumFractionDigits: 2 }
const amounts = new Intl.NumberFormat('zh-CN', decimals)
const pnl = new Intl.NumberFormat('zh-CN', { ...decimals, signDisplay: 'exceptZero' })
const format = (amount, signed) => (signed ? pnl : amounts).format(amount)
</script>

<style scoped>
.account-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.account-header h2 { margin: 0; }
.event-account .empty-tip { margin: 6px 0 0; }
.account-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(125px, 1fr)); gap: 12px; margin: 14px 0 0; }
.account-metrics > div { padding: 12px 14px; background: #0b1424; border: 1px solid #25354b; border-radius: 8px; }
.account-metrics dt { color: #94a3b8; font-size: 12px; }
.account-metrics dd { margin: 5px 0 0; font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.gain { color: #5ee1a1; }
.loss { color: #fda4af; }
</style>
