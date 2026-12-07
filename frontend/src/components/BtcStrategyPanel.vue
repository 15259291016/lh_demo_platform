<template>
  <div class="btc-panel">
    <section class="card">
      <div class="card-header">
        <h2>BTC 策略控制</h2>
        <button class="refresh-btn" @click="exness.loadStrategies">刷新状态</button>
      </div>
      <p class="btc-tip">
        两个策略读取 <code>setting.json</code> 中的 <code>EXNESS_BTC</code> / <code>EXNESS_BTC_SCALP</code> 配置，
        交易品种 <b>BTCUSDm</b>。策略运行于 Exness MT5，与当前币安账户无关；启动前请确认 MT5 账户可用、手数 / 风控 / dry_run 已按预期设置。
      </p>
      <p v-if="exness.strategiesError" class="error-tip">{{ exness.strategiesError }}</p>
      <table>
        <thead><tr><th>策略</th><th>周期</th><th>状态</th><th>PID</th><th>操作</th><th>日志</th></tr></thead>
        <tbody>
          <tr v-for="meta in btcStrategyMeta" :key="meta.key">
            <td>
              <b>{{ meta.label }}</b>
              <span class="name-sub">{{ meta.key }}</span>
              <div class="btc-magic">magic {{ meta.magic }}</div>
            </td>
            <td>{{ meta.tf }}</td>
            <td :class="exness.strategies[meta.key]?.running ? 'up' : 'down'">
              {{ exness.strategies[meta.key]?.running ? '运行中' : '已停止' }}
            </td>
            <td>{{ exness.strategies[meta.key]?.pid || '-' }}</td>
            <td style="display:flex;gap:8px">
              <button class="refresh-btn"
                      @click="exness.startStrategy(meta.key)"
                      :disabled="exness.strategyActionLoading === `start:${meta.key}` || exness.strategies[meta.key]?.running">
                启动
              </button>
              <button class="refresh-btn"
                      @click="exness.stopStrategy(meta.key)"
                      :disabled="exness.strategyActionLoading === `stop:${meta.key}` || !exness.strategies[meta.key]?.running">
                停止
              </button>
            </td>
            <td>
              <button class="refresh-btn" @click="openStrategyLogs(meta.key)">查看日志</button>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="card" v-if="strategyLogsVisible && Object.keys(exness.strategyLogs || {}).length">
      <div class="card-header">
        <h2>策略日志</h2>
        <button class="refresh-btn" @click="closeStrategyLogs">折叠</button>
      </div>
      <div v-for="(txt, name) in exness.strategyLogs" :key="`log-${name}`" style="margin-bottom:10px">
        <div style="font-size:12px;color:#94a3b8;margin-bottom:6px">{{ name }}</div>
        <pre class="strategy-log-box">{{ txt }}</pre>
      </div>
    </section>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useExnessStore } from '../stores/exness'

const exness = useExnessStore()

const btcStrategyMeta = [
  { key: 'btc_trade', label: 'BTC 主策略', tf: 'H1', magic: 20260329 },
  { key: 'btc_scalp', label: 'BTC 剥头皮', tf: 'M5', magic: 20260330 },
]

const strategyLogsVisible = ref(false)
let logsTimer = null
let statusTimer = null

function stopLogsPoll() {
  if (logsTimer) {
    clearInterval(logsTimer)
    logsTimer = null
  }
}

async function openStrategyLogs(name) {
  await exness.loadStrategyLogs(name, 120)
  strategyLogsVisible.value = true
  stopLogsPoll()
  logsTimer = setInterval(() => { exness.loadStrategyLogs(name, 120) }, 5000)
}

function closeStrategyLogs() {
  strategyLogsVisible.value = false
  stopLogsPoll()
}

onMounted(async () => {
  await exness.loadStrategies()
  statusTimer = setInterval(() => { exness.loadStrategies() }, 15000)
})

onBeforeUnmount(() => {
  stopLogsPoll()
  if (statusTimer) {
    clearInterval(statusTimer)
    statusTimer = null
  }
})
</script>

<style scoped>
.btc-tip { font-size: 12px; color: #94a3b8; line-height: 1.7; margin: 0 0 12px; }
.btc-tip code { color: #cbd5e1; background: rgba(148,163,184,0.12); padding: 1px 5px; border-radius: 4px; }
.btc-tip b { color: #fbbf24; font-weight: 600; }
.btc-magic { font-size: 11px; color: #64748b; margin-top: 2px; }
.name-sub { display: block; font-size: 11px; color: #64748b; margin-top: 2px; }
.strategy-log-box {
  background: rgba(15,23,42,0.6); color: #cbd5e1; border: 1px solid rgba(148,163,184,0.18);
  border-radius: 6px; padding: 10px; font-size: 12px; line-height: 1.6;
  max-height: 320px; overflow: auto; white-space: pre-wrap; word-break: break-all;
}
</style>
