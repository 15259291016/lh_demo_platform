<template>
  <section class="card">
    <div class="ui-card-header">
      <h2>最近成交</h2>
      <span class="ui-updated">最近 20 笔 · 当前交易对</span>
    </div>
    <p v-if="trade.tradesError" class="error-tip">{{ trade.tradesError }}</p>
    <table class="ui-table">
      <thead>
        <tr>
          <th>时间</th>
          <th>方向</th>
          <th>价格</th>
          <th>数量</th>
          <th>成交额</th>
          <th>手续费</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="t in trade.trades" :key="t.id">
          <td class="ui-mono">{{ formatTime(t.time) }}</td>
          <td><span class="ui-badge" :class="t.is_buyer ? 'buy' : 'sell'">{{ t.is_buyer ? 'BUY' : 'SELL' }}</span></td>
          <td class="ui-mono">{{ t.price }}</td>
          <td class="ui-mono">{{ t.qty }}</td>
          <td class="ui-mono">{{ t.quote_qty }}</td>
          <td class="ui-mono">{{ t.commission }} {{ t.commission_asset }}</td>
        </tr>
      </tbody>
    </table>
    <p v-if="!trade.trades.length && !trade.tradesError" class="ui-empty">
      暂无成交记录
    </p>
  </section>
</template>

<script setup>
import { useTradeStore } from '../stores/trade'

const trade = useTradeStore()

const formatTime = (ms) => {
  if (!ms) return '-'
  return new Date(ms).toLocaleString()
}
</script>
