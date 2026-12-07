<template>
  <section class="card">
    <div class="ui-card-header">
      <h2>买入 / 卖出</h2>
      <span class="ui-updated">市价单 · {{ market.mode === 'mainnet' ? '主网' : '测试网' }}</span>
    </div>

    <div class="live-price-row">
      <span>实时价格（{{ market.symbol }}）</span>
      <b>{{ market.livePrice !== null ? market.livePrice : '-' }}</b>
      <small>更新时间：{{ market.livePriceTime || '-' }}</small>
      <span v-if="market.priceError" class="error-tip" style="margin:0">{{ market.priceError }}</span>
    </div>

    <div class="ui-section-title">下单参数</div>
    <div class="trade-form">
      <label>
        交易对
        <input v-model="market.symbol" type="text" />
      </label>
      <label>
        方向
        <select v-model="trade.side">
          <option value="BUY">BUY</option>
          <option value="SELL">SELL</option>
        </select>
      </label>
      <label>
        数量
        <input v-model.number="trade.quantity" type="number" step="0.000001" min="0" />
      </label>
      <label class="checkbox-line">
        <input v-model="trade.paper" type="checkbox" />
        仅模拟下单（Paper）
      </label>
      <button @click="handleSubmit" :disabled="trade.submitting">
        {{ trade.submitting ? '提交中...' : '提交订单' }}
      </button>
    </div>

    <p v-if="trade.tradeResult" class="result">{{ trade.tradeResult }}</p>
  </section>
</template>

<script setup>
import { useMarketStore } from '../stores/market'
import { useTradeStore } from '../stores/trade'

const market = useMarketStore()
const trade = useTradeStore()

async function handleSubmit() {
  await trade.submitOrder()
  // 下单后刷新盈亏和成交记录
  await Promise.all([trade.loadProfit(), trade.loadTrades()])
}
</script>
