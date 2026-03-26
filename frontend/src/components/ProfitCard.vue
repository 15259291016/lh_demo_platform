<template>
  <article class="card">
    <h2>盈利情况（{{ market.symbol }}）</h2>
    <p v-if="trade.profitError" class="error-tip">{{ trade.profitError }}</p>
    <div v-if="trade.profit" class="kv">
      <p><span>交易次数</span><b>{{ trade.profit.trade_count }}</b></p>
      <p><span>累计买入量</span><b>{{ trade.profit.buy_qty }}</b></p>
      <p><span>累计卖出量</span><b>{{ trade.profit.sell_qty }}</b></p>
      <p><span>净仓位</span><b>{{ trade.profit.net_position }}</b></p>
      <p><span>平均买入价</span><b>{{ trade.profit.avg_buy_price }}</b></p>
      <p>
        <span>已实现盈亏(USDT)</span>
        <b :class="trade.profit.realized_pnl >= 0 ? 'up' : 'down'">
          {{ trade.profit.realized_pnl }}
        </b>
      </p>
      <p>
        <span>未实现盈亏估算(USDT)</span>
        <b :class="trade.profit.unrealized_pnl_est >= 0 ? 'up' : 'down'">
          {{ trade.profit.unrealized_pnl_est }}
        </b>
      </p>
      <p><span>最新价格</span><b>{{ trade.profit.last_price }}</b></p>
    </div>
  </article>
</template>

<script setup>
import { useMarketStore } from '../stores/market'
import { useTradeStore } from '../stores/trade'

const market = useMarketStore()
const trade = useTradeStore()
</script>
