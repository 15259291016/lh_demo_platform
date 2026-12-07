<template>
  <article class="card">
    <div class="ui-card-header">
      <h2>盈利情况（{{ market.symbol }}）</h2>
      <span class="ui-updated">基于最近 500 笔成交</span>
    </div>
    <p v-if="trade.profitError" class="error-tip">{{ trade.profitError }}</p>
    <div v-if="trade.profit" class="ui-metrics four">
      <div class="ui-metric">
        <span class="ui-metric-label">交易次数</span>
        <span class="ui-metric-value ui-mono">{{ trade.profit.trade_count }}</span>
        <span class="ui-metric-sub">净仓位 {{ trade.profit.net_position }}</span>
      </div>
      <div class="ui-metric accent">
        <span class="ui-metric-label">最新价格</span>
        <span class="ui-metric-value ui-mono">{{ trade.profit.last_price }}</span>
        <span class="ui-metric-sub">{{ market.symbol }}</span>
      </div>
      <div class="ui-metric" :class="trade.profit.realized_pnl >= 0 ? 'profit' : 'loss'">
        <span class="ui-metric-label">已实现盈亏</span>
        <span class="ui-metric-value ui-mono">{{ trade.profit.realized_pnl }}</span>
        <span class="ui-metric-sub">USDT</span>
      </div>
      <div class="ui-metric" :class="trade.profit.unrealized_pnl_est >= 0 ? 'profit' : 'loss'">
        <span class="ui-metric-label">未实现盈亏估算</span>
        <span class="ui-metric-value ui-mono">{{ trade.profit.unrealized_pnl_est }}</span>
        <span class="ui-metric-sub">USDT</span>
      </div>
    </div>
    <div v-if="trade.profit" class="kv">
      <p><span>累计买入量</span><b class="ui-mono">{{ trade.profit.buy_qty }}</b></p>
      <p><span>累计卖出量</span><b class="ui-mono">{{ trade.profit.sell_qty }}</b></p>
      <p><span>净仓位</span><b class="ui-mono">{{ trade.profit.net_position }}</b></p>
      <p><span>平均买入价</span><b class="ui-mono">{{ trade.profit.avg_buy_price }}</b></p>
      <p><span>买入成本</span><b class="ui-mono">{{ trade.profit.buy_cost }}</b></p>
      <p><span>卖出收入</span><b class="ui-mono">{{ trade.profit.sell_income }}</b></p>
    </div>
  </article>
</template>

<script setup>
import { useMarketStore } from '../stores/market'
import { useTradeStore } from '../stores/trade'

const market = useMarketStore()
const trade = useTradeStore()
</script>
