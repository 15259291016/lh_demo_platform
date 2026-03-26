<template>
  <section class="card">
    <h2>最近成交</h2>
    <p v-if="trade.tradesError" class="error-tip">{{ trade.tradesError }}</p>
    <table>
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
          <td>{{ formatTime(t.time) }}</td>
          <td :class="t.is_buyer ? 'up' : 'down'">{{ t.is_buyer ? 'BUY' : 'SELL' }}</td>
          <td>{{ t.price }}</td>
          <td>{{ t.qty }}</td>
          <td>{{ t.quote_qty }}</td>
          <td>{{ t.commission }} {{ t.commission_asset }}</td>
        </tr>
        <tr v-if="!trade.trades.length && !trade.tradesError">
          <td colspan="6" style="text-align:center;color:#94a3b8">暂无成交记录</td>
        </tr>
      </tbody>
    </table>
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
