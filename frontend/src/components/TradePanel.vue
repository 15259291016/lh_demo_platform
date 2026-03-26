<template>
  <section class="card trade-panel">
    <h2>买入 / 卖出</h2>

    <div class="live-price-row">
      <span>实时价格（{{ symbol }}）</span>
      <b>{{ livePrice !== null ? livePrice : '-' }}</b>
      <small>更新时间：{{ livePriceTime || '-' }}</small>
      <span v-if="priceError" class="error-tip" style="margin:0">{{ priceError }}</span>
    </div>

    <div class="trade-form">
      <label>
        交易对
        <input :value="symbol" @input="$emit('update:symbol', $event.target.value)" type="text" />
      </label>
      <label>
        方向
        <select :value="side" @change="$emit('update:side', $event.target.value)">
          <option value="BUY">BUY</option>
          <option value="SELL">SELL</option>
        </select>
      </label>
      <label>
        数量
        <input
          :value="quantity"
          @input="$emit('update:quantity', parseFloat($event.target.value))"
          type="number"
          step="0.000001"
          min="0"
        />
      </label>
      <label class="checkbox-line">
        <input
          :checked="paper"
          @change="$emit('update:paper', $event.target.checked)"
          type="checkbox"
        />
        仅模拟下单（Paper）
      </label>
      <button @click="$emit('submit')" :disabled="submitting">
        {{ submitting ? '提交中...' : '提交订单' }}
      </button>
    </div>

    <p v-if="tradeResult" class="result">{{ tradeResult }}</p>
  </section>
</template>

<script setup>
defineProps({
  symbol: String,
  side: String,
  quantity: Number,
  paper: Boolean,
  livePrice: [Number, null],
  livePriceTime: String,
  priceError: String,
  submitting: Boolean,
  tradeResult: String,
})
defineEmits(['update:symbol', 'update:side', 'update:quantity', 'update:paper', 'submit'])
</script>

