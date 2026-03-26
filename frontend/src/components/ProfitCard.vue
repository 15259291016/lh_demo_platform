<template>
  <article class="card">
    <h2>盈利情况（{{ symbol }}）</h2>
    <p v-if="error" class="error-tip">{{ error }}</p>
    <div v-if="profit" class="kv">
      <p><span>交易次数</span><b>{{ profit.trade_count }}</b></p>
      <p><span>累计买入量</span><b>{{ profit.buy_qty }}</b></p>
      <p><span>累计卖出量</span><b>{{ profit.sell_qty }}</b></p>
      <p><span>净仓位</span><b>{{ profit.net_position }}</b></p>
      <p><span>平均买入价</span><b>{{ profit.avg_buy_price }}</b></p>
      <p>
        <span>已实现盈亏(USDT)</span>
        <b :class="profit.realized_pnl >= 0 ? 'up' : 'down'">{{ profit.realized_pnl }}</b>
      </p>
      <p>
        <span>未实现盈亏估算(USDT)</span>
        <b :class="profit.unrealized_pnl_est >= 0 ? 'up' : 'down'">{{ profit.unrealized_pnl_est }}</b>
      </p>
      <p><span>最新价格</span><b>{{ profit.last_price }}</b></p>
    </div>
  </article>
</template>

<script setup>
defineProps({
  profit: Object,
  symbol: String,
  error: String,
})
</script>

