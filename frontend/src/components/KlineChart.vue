<template>
  <section class="card kline-card">
    <div class="ui-card-header">
      <h2>K 线图（{{ market.symbol }}）</h2>
      <div class="interval-tabs">
        <button
          v-for="iv in intervals"
          :key="iv"
          :class="{ active: market.klinesInterval === iv }"
          @click="changeInterval(iv)"
        >
          {{ iv }}
        </button>
      </div>
    </div>
    <div class="popular-symbols">
      <span class="popular-title">热门交易对</span>
      <button
        v-for="s in popularSymbols"
        :key="s"
        class="symbol-chip"
        :class="{ active: market.symbol === s }"
        @click="selectSymbol(s)"
      >
        {{ s }}
      </button>
    </div>
    <p v-if="market.klinesError" class="error-tip">{{ market.klinesError }}</p>
    <div v-if="market.klinesLoading" class="kline-loading">加载中…</div>
    <div ref="chartEl" class="kline-container" />
  </section>
</template>

<script setup>
import {
  CandlestickSeries,
  ColorType,
  createChart,
  HistogramSeries,
} from 'lightweight-charts'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useMarketStore } from '../stores/market'
import { useTradeStore } from '../stores/trade'

const market = useMarketStore()
const trade = useTradeStore()
const chartEl = ref(null)
const intervals = ['15m', '1h', '4h', '1d']
const popularSymbols = ['BTCUSDT', 'ETHUSDT', 'BNBUSDT', 'SOLUSDT']

let chart = null
let candleSeries = null
let volumeSeries = null
let rangeInitialized = false

function initChart() {
  if (chart) {
    chart.remove()
    chart = null
  }

  chart = createChart(chartEl.value, {
    layout: {
      background: { type: ColorType.Solid, color: '#0b1220' },
      textColor: '#94a3b8',
    },
    grid: {
      vertLines: { color: 'rgba(148,163,184,0.08)' },
      horzLines: { color: 'rgba(148,163,184,0.08)' },
    },
    crosshair: { mode: 1 },
    rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
    timeScale: {
      borderColor: 'rgba(148,163,184,0.2)',
      timeVisible: true,
      secondsVisible: false,
      rightOffset: 8,
      fixLeftEdge: false,
      fixRightEdge: false,
      lockVisibleTimeRangeOnResize: true,
    },
    handleScroll: {
      mouseWheel: true,
      pressedMouseMove: true,
      horzTouchDrag: true,
      vertTouchDrag: false,
    },
    handleScale: {
      axisPressedMouseMove: true,
      mouseWheel: true,
      pinch: true,
    },
    width: chartEl.value.clientWidth,
    height: 360,
  })

  // 蜡烛图系列
  candleSeries = chart.addSeries(CandlestickSeries, {
    upColor: '#22c55e',
    downColor: '#f43f5e',
    borderUpColor: '#22c55e',
    borderDownColor: '#f43f5e',
    wickUpColor: '#22c55e',
    wickDownColor: '#f43f5e',
  })

  // 成交量系列（叠加在底部 20%）
  volumeSeries = chart.addSeries(HistogramSeries, {
    color: 'rgba(56,189,248,0.25)',
    priceFormat: { type: 'volume' },
    priceScaleId: 'volume',
  })
  chart.priceScale('volume').applyOptions({
    scaleMargins: { top: 0.82, bottom: 0 },
  })

  applyData()

  // 自适应宽度
  const ro = new ResizeObserver(() => {
    chart?.applyOptions({ width: chartEl.value.clientWidth })
  })
  ro.observe(chartEl.value)
}

function applyData() {
  if (!candleSeries || !market.klines.length) return
  candleSeries.setData(
    market.klines.map((k) => ({
      time: k.time,
      open: k.open,
      high: k.high,
      low: k.low,
      close: k.close,
    }))
  )
  volumeSeries.setData(
    market.klines.map((k) => ({
      time: k.time,
      value: k.volume,
      color: k.close >= k.open ? 'rgba(34,197,94,0.3)' : 'rgba(244,63,94,0.3)',
    }))
  )

  // 仅首次加载或周期切换后重置视野，避免用户拖拽后被强制拉回
  if (!rangeInitialized) {
    chart.timeScale().fitContent()
    rangeInitialized = true
  }
}

async function selectSymbol(symbol) {
  if (market.symbol === symbol) return
  market.symbol = symbol
  await Promise.all([market.loadLivePrice(), trade.loadProfit(), trade.loadTrades()])
}

async function changeInterval(iv) {
  market.klinesInterval = iv
  await market.loadKlines()
  applyData()
}

watch(
  () => market.klines,
  () => applyData(),
  { deep: false }
)

watch(
  () => market.symbol,
  async () => {
    await market.loadKlines()
    applyData()
  }
)

onMounted(async () => {
  await market.loadKlines()
  initChart()
})

onBeforeUnmount(() => {
  if (chart) {
    chart.remove()
    chart = null
  }
})
</script>

<style scoped>
.kline-card {
  margin-bottom: 16px;
}
.kline-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}
.kline-header h2 {
  margin: 0;
}
.interval-tabs {
  display: flex;
  gap: 6px;
}
.interval-tabs button {
  padding: 4px 12px;
  font-size: 12px;
  border-radius: 6px;
  border: 1px solid #334155;
  background: #0b1220;
  color: #94a3b8;
  cursor: pointer;
  transition: all 0.15s;
}
.interval-tabs button.active,
.interval-tabs button:hover {
  border-color: #0ea5e9;
  color: #38bdf8;
  background: rgba(14, 165, 233, 0.1);
}
.kline-container {
  width: 100%;
  border-radius: 8px;
  overflow: hidden;
}
.kline-loading {
  text-align: center;
  padding: 40px 0;
  color: #94a3b8;
}
</style>

