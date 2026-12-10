<template>
  <section class="card">
    <div class="card-header">
      <h2>Binance 策略管理</h2>
      <div class="actions">
        <button class="refresh-btn" @click="$emit('view-performance')">查看合约模拟收益</button>
        <button class="refresh-btn" @click="store.loadStrategies">刷新状态</button>
      </div>
    </div>
    <p v-if="store.error" class="error-tip">{{ store.error }}</p>
    <table v-if="entries.length" class="ui-table">
      <thead><tr><th>策略</th><th>状态</th><th>PID</th><th>操作</th><th>日志</th></tr></thead>
      <tbody>
        <tr v-for="[name, strategy] in entries" :key="name">
          <td>{{ strategy.name || name }}<span class="name-sub">{{ strategy.qualified_id || name }}</span><span class="name-sub">{{ strategy.description }}</span></td>
          <td :class="strategy.running ? 'up' : 'down'">{{ strategy.running ? '运行中' : '已停止' }}</td>
          <td>{{ strategy.pid || '-' }}</td>
          <td class="actions">
            <button class="refresh-btn" :disabled="strategy.running || store.actionLoading === `start:${name}`" @click="store.startStrategy(name)">启动</button>
            <button class="refresh-btn" :disabled="!strategy.running || store.actionLoading === `stop:${name}`" @click="store.stopStrategy(name)">停止</button>
          </td>
          <td><button class="refresh-btn" @click="store.loadLogs(name)">查看日志</button></td>
        </tr>
      </tbody>
    </table>
    <p v-else-if="!store.error" class="empty-tip">
      当前没有注册 Binance 自动策略。此处只管理 Binance 策略；BTC 与黄金 MT5 策略归 Exness 平台独立管理。
    </p>
    <pre v-for="[name, text] in Object.entries(store.logs)" :key="name" class="strategy-log-box"><b>{{ name }}</b>\n{{ text }}</pre>
  </section>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { useBinanceStrategyStore } from '../stores/binanceStrategies'
defineEmits(['view-performance'])
const store = useBinanceStrategyStore()
const entries = computed(() => (store.catalog || []).map((spec) => [spec.strategy_id, { ...spec, ...(store.strategies?.[spec.strategy_id] || {}) }]))
onMounted(() => store.loadStrategies())
</script>

<style scoped>
.name-sub { display:block; color:#64748b; font-size:11px; margin-top:2px; }
.actions { display:flex; gap:8px; }
.strategy-log-box { margin-top:12px; max-height:300px; overflow:auto; white-space:pre-wrap; background:rgba(15,23,42,.6); padding:10px; border-radius:6px; }
</style>
