<template>
  <div class="exness-panel">

    <!-- ══ 网格策略监控面板 ══ -->
    <section class="card grid-monitor">
      <div class="card-header">
        <h2>⚡ 顺势网格策略监控</h2>
        <div style="display:flex;gap:8px;align-items:center">
          <span v-if="exness.gridStatus" class="updated-at">更新: {{ fmtTime(exness.gridStatus.updated_at) }}</span>
          <button class="refresh-btn" @click="exness.loadGridStatus">刷新</button>
        </div>
      </div>
      <p v-if="exness.gridError" class="error-tip">{{ exness.gridError }}</p>

      <div v-if="exness.gridStatus" class="grid-dashboard">
        <!-- 顶部核心指标 -->
        <div class="metrics-row">
          <div class="metric-card" :class="pnlClass(exness.gridStatus.total_pnl)">
            <div class="metric-label">综合盈亏</div>
            <div class="metric-value">{{ fmtPnl(exness.gridStatus.total_pnl) }}</div>
            <div class="metric-sub">今日实现 {{ fmtPnl(exness.gridStatus.today_realized) }}</div>
          </div>
          <div class="metric-card" :class="pnlClass(exness.gridStatus.floating_pnl)">
            <div class="metric-label">浮动盈亏</div>
            <div class="metric-value">{{ fmtPnl(exness.gridStatus.floating_pnl) }}</div>
            <div class="metric-sub">{{ exness.gridStatus.position_count }} 个持仓</div>
          </div>
          <div class="metric-card trend-card" :class="exness.gridStatus.trend">
            <div class="metric-label">主趋势</div>
            <div class="metric-value trend-val">
              {{ trendIcon(exness.gridStatus.trend) }}
            </div>
            <div class="metric-sub">EMA50={{ exness.gridStatus.ema50 }}</div>
          </div>
          <div class="metric-card neutral-card">
            <div class="metric-label">ATR步长</div>
            <div class="metric-value">{{ exness.gridStatus.atr_step_points }}<span class="unit">pts</span></div>
            <div class="metric-sub">挂单 {{ exness.gridStatus.order_count }} 个</div>
          </div>
          <div class="metric-card neutral-card">
            <div class="metric-label">当前价格</div>
            <div class="metric-value price-val">{{ exness.gridStatus.current_price }}</div>
            <div class="metric-sub">{{ exness.gridStatus.symbol }}</div>
          </div>
          <div class="metric-card neutral-card">
            <div class="metric-label">账户净值</div>
            <div class="metric-value">{{ exness.gridStatus.equity }}</div>
            <div class="metric-sub">余额 {{ exness.gridStatus.balance }}</div>
          </div>
        </div>

        <!-- 网格持仓列表 -->
        <div v-if="exness.gridStatus.positions.length" class="grid-section">
          <div class="section-title">网格持仓 ({{ exness.gridStatus.positions.length }})</div>
          <table class="grid-table">
            <thead><tr><th>方向</th><th>手数</th><th>开仓价</th><th>现价</th><th>TP</th><th>SL</th><th>浮盈</th></tr></thead>
            <tbody>
              <tr v-for="p in exness.gridStatus.positions" :key="p.ticket">
                <td><span class="badge" :class="p.type === 'BUY' ? 'badge-buy' : 'badge-sell'">{{ p.type }}</span></td>
                <td>{{ p.volume }}</td>
                <td>{{ p.price_open }}</td>
                <td>{{ p.price_current }}</td>
                <td class="tp">{{ p.tp }}</td>
                <td class="sl">{{ p.sl }}</td>
                <td :class="p.profit >= 0 ? 'up' : 'down'">{{ fmtPnl(p.profit) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 挂单列表 -->
        <div v-if="exness.gridStatus.pending_orders.length" class="grid-section">
          <div class="section-title">网格挂单 ({{ exness.gridStatus.pending_orders.length }})</div>
          <table class="grid-table">
            <thead><tr><th>类型</th><th>手数</th><th>挂单价</th><th>TP</th><th>SL</th></tr></thead>
            <tbody>
              <tr v-for="o in exness.gridStatus.pending_orders" :key="o.ticket">
                <td><span class="badge" :class="o.type === 'BUY_LIMIT' ? 'badge-buy' : 'badge-sell'">{{ o.type }}</span></td>
                <td>{{ o.volume }}</td>
                <td>{{ o.price }}</td>
                <td class="tp">{{ o.tp }}</td>
                <td class="sl">{{ o.sl }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="!exness.gridStatus.positions.length && !exness.gridStatus.pending_orders.length" class="empty-hint">
          策略未运行或暂无持仓/挂单
        </div>
      </div>

      <div v-else-if="!exness.gridError" class="kline-loading">加载网格状态中…</div>
    </section>

    <!-- 账户信息 -->
    <section class="card">
      <div class="card-header">
        <h2>Exness MT5 账户</h2>
        <button class="refresh-btn" @click="exness.refreshAll">刷新</button>
      </div>
      <p v-if="exness.accountError" class="error-tip">{{ exness.accountError }}</p>
      <div v-if="exness.account" class="account-summary">
        <div class="summary-item">
          <span>余额</span>
          <b>{{ exness.account.balance }} {{ exness.account.currency }}</b>
        </div>
        <div class="summary-item">
          <span>净值</span>
          <b>{{ exness.account.equity }} {{ exness.account.currency }}</b>
        </div>
        <div class="summary-item">
          <span>可用保证金</span>
          <b>{{ exness.account.margin_free }}</b>
        </div>
      </div>
      <div v-if="exness.account" class="kv">
        <p><span>账号</span><b>{{ exness.account.login }}</b></p>
        <p><span>姓名</span><b>{{ exness.account.name }}</b></p>
        <p><span>服务器</span><b>{{ exness.account.server }}</b></p>
        <p><span>杠杆</span><b>1:{{ exness.account.leverage }}</b></p>
        <p><span>账户类型</span><b>{{ exness.account.trade_mode === 'demo' ? '模拟盘' : '真实盘' }}</b></p>
        <p><span>MT5 已连接</span><b :class="exness.account.terminal_connected ? 'up' : 'down'">{{ exness.account.terminal_connected ? '是' : '否' }}</b></p>
      </div>
    </section>

    <!-- 信号 + 品种选择 -->
    <section class="card">
      <div class="card-header">
        <h2>均线信号（20 / 50）</h2>
        <div class="interval-tabs">
          <button
            v-for="tf in timeframes"
            :key="tf"
            :class="{ active: exness.klinesTimeframe === tf }"
            @click="changeTimeframe(tf)"
          >{{ tf }}</button>
        </div>
      </div>
      <div class="symbol-row">
        <label>品种<input v-model="exness.klinesSymbol" type="text" @change="exness.refreshAll" /></label>
      </div>
      <p v-if="exness.signalError" class="error-tip">{{ exness.signalError }}</p>
      <div v-if="exness.signal" class="signal-box" :class="exness.signal.signal.toLowerCase()">
        <span class="signal-label">{{ exness.signal.signal }}</span>
        <div class="kv" style="margin-top:10px">
          <p><span>快线(20)</span><b>{{ exness.signal.fast_ma }}</b></p>
          <p><span>慢线(50)</span><b>{{ exness.signal.slow_ma }}</b></p>
          <p><span>最新收盘</span><b>{{ exness.signal.last_close }}</b></p>
        </div>
      </div>
    </section>

    <!-- K 线图 -->
    <section class="card">
      <h2>K 线图（{{ exness.klinesSymbol }} {{ exness.klinesTimeframe }}）</h2>
      <p v-if="exness.klinesError" class="error-tip">{{ exness.klinesError }}</p>
      <div v-if="exness.klinesLoading" class="kline-loading">加载中…</div>
      <div ref="chartEl" class="kline-container" />
    </section>

    <!-- 下单面板 -->
    <section class="card trade-panel">
      <h2>手动下单</h2>
      <div class="trade-form">
        <label>品种<input v-model="exness.tradeSymbol" type="text" /></label>
        <label>方向
          <select v-model="exness.tradeSide">
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </select>
        </label>
        <label>手数<input v-model.number="exness.tradeLot" type="number" step="0.01" min="0.01" /></label>
        <label class="checkbox-line">
          <input v-model="exness.tradeDryRun" type="checkbox" /> 仅模拟（Dry Run）
        </label>
        <button @click="exness.submitOrder" :disabled="exness.tradeSubmitting">
          {{ exness.tradeSubmitting ? '提交中...' : '提交订单' }}
        </button>
      </div>
      <p v-if="exness.tradeResult" class="result">{{ exness.tradeResult }}</p>
    </section>

    <!-- 持仓列表 -->
    <section class="card">
      <h2>当前持仓</h2>
      <p v-if="exness.positionsError" class="error-tip">{{ exness.positionsError }}</p>
      <table>
        <thead><tr><th>品种</th><th>方向</th><th>手数</th><th>开仓价</th><th>现价</th><th>盈亏</th></tr></thead>
        <tbody>
          <tr v-for="p in exness.positions" :key="p.ticket">
            <td>{{ p.symbol }}</td>
            <td :class="p.type === 'BUY' ? 'up' : 'down'">{{ p.type }}</td>
            <td>{{ p.volume }}</td>
            <td>{{ p.price_open }}</td>
            <td>{{ p.price_current }}</td>
            <td :class="p.profit >= 0 ? 'up' : 'down'">{{ p.profit }}</td>
          </tr>
          <tr v-if="!exness.positions.length && !exness.positionsError">
            <td colspan="6" style="text-align:center;color:#94a3b8">暂无持仓</td>
          </tr>
        </tbody>
      </table>
    </section>

  </div>
</template>

<script setup>
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  createChart,
} from 'lightweight-charts'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useExnessStore } from '../stores/exness'

const exness = useExnessStore()
const chartEl = ref(null)
const timeframes = ['M1', 'M5', 'M15', 'H1', 'H4', 'D1']

// ── 辅助函数 ────────────────────────────────────────────────────────
function fmtPnl(v) {
  if (v == null) return '--'
  const s = v >= 0 ? '+' : ''
  return `${s}${Number(v).toFixed(2)} USD`
}
function pnlClass(v) {
  if (v == null) return 'neutral-card'
  return v > 0 ? 'profit-card' : v < 0 ? 'loss-card' : 'neutral-card'
}
function trendIcon(t) {
  return t === 'up' ? '↑ 上涨' : t === 'down' ? '↓ 下跌' : '— 震荡'
}
function fmtTime(iso) {
  if (!iso) return ''
  return new Date(iso).toLocaleTimeString('zh-CN', { hour12: false })
}

// ── 图表 ────────────────────────────────────────────────────────────
let chart = null
let candleSeries = null
let volumeSeries = null

function initChart() {
  if (chart) { chart.remove(); chart = null }
  chart = createChart(chartEl.value, {
    layout: { background: { type: ColorType.Solid, color: '#0b1220' }, textColor: '#94a3b8' },
    grid: { vertLines: { color: 'rgba(148,163,184,0.08)' }, horzLines: { color: 'rgba(148,163,184,0.08)' } },
    rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
    timeScale: { borderColor: 'rgba(148,163,184,0.2)', timeVisible: true },
    width: chartEl.value.clientWidth,
    height: 320,
  })
  candleSeries = chart.addSeries(CandlestickSeries, {
    upColor: '#22c55e', downColor: '#f43f5e',
    borderUpColor: '#22c55e', borderDownColor: '#f43f5e',
    wickUpColor: '#22c55e', wickDownColor: '#f43f5e',
  })
  volumeSeries = chart.addSeries(HistogramSeries, {
    color: 'rgba(56,189,248,0.25)', priceFormat: { type: 'volume' }, priceScaleId: 'vol',
  })
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } })
  applyData()
  const ro = new ResizeObserver(() => chart?.applyOptions({ width: chartEl.value.clientWidth }))
  ro.observe(chartEl.value)
}

function applyData() {
  if (!candleSeries || !exness.klines.length) return
  candleSeries.setData(exness.klines.map(k => ({ time: k.time, open: k.open, high: k.high, low: k.low, close: k.close })))
  volumeSeries.setData(exness.klines.map(k => ({
    time: k.time, value: k.volume,
    color: k.close >= k.open ? 'rgba(34,197,94,0.3)' : 'rgba(244,63,94,0.3)',
  })))
  chart.timeScale().fitContent()
}

async function changeTimeframe(tf) {
  exness.klinesTimeframe = tf
  await exness.loadKlines()
  await exness.loadSignal()
  applyData()
}

watch(() => exness.klines, applyData)

onMounted(async () => {
  await exness.refreshAll()
  initChart()
  exness.startGridPoll(10000)  // 每 10 秒自动刷新网格状态
})

onBeforeUnmount(() => {
  if (chart) { chart.remove(); chart = null }
  exness.stopGridPoll()
})
</script>

<style scoped>
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}
.card-header h2 { margin: 0; }
.symbol-row { margin-bottom: 12px; }
.symbol-row input { margin-left: 8px; width: 120px; }
.interval-tabs { display: flex; gap: 6px; }
.interval-tabs button {
  padding: 4px 10px; font-size: 12px; border-radius: 6px;
  border: 1px solid #334155; background: #0b1220; color: #94a3b8; cursor: pointer;
}
.interval-tabs button.active, .interval-tabs button:hover {
  border-color: #0ea5e9; color: #38bdf8; background: rgba(14,165,233,0.1);
}
.signal-box {
  border-radius: 10px; padding: 14px 16px;
  border: 1px solid #334155; background: rgba(15,23,42,0.5);
}
.signal-box.buy { border-color: rgba(34,197,94,0.5); background: rgba(34,197,94,0.07); }
.signal-box.sell { border-color: rgba(244,63,94,0.5); background: rgba(244,63,94,0.07); }
.signal-label { font-size: 22px; font-weight: 700; letter-spacing: 2px; }
.buy .signal-label { color: #22c55e; }
.sell .signal-label { color: #f43f5e; }
.hold .signal-label { color: #94a3b8; }
.kline-container { width: 100%; border-radius: 8px; overflow: hidden; }
.kline-loading { text-align: center; padding: 40px 0; color: #94a3b8; }
.exness-panel { display: flex; flex-direction: column; gap: 0; }
.updated-at { font-size: 12px; color: #64748b; }

/* ── 网格监控 ── */
.grid-monitor { border: 1px solid rgba(14,165,233,0.25); }
.grid-dashboard { display: flex; flex-direction: column; gap: 16px; }

.metrics-row {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
  gap: 10px;
}
.metric-card {
  border-radius: 10px;
  padding: 14px 16px;
  border: 1px solid #1e293b;
  background: rgba(15,23,42,0.6);
  display: flex; flex-direction: column; gap: 4px;
}
.metric-label { font-size: 11px; color: #64748b; text-transform: uppercase; letter-spacing: .5px; }
.metric-value { font-size: 20px; font-weight: 700; color: #e2e8f0; line-height: 1.2; }
.metric-value .unit { font-size: 12px; color: #64748b; margin-left: 2px; }
.metric-sub { font-size: 11px; color: #64748b; }

.profit-card { border-color: rgba(34,197,94,0.35); background: rgba(34,197,94,0.07); }
.profit-card .metric-value { color: #22c55e; }
.loss-card   { border-color: rgba(244,63,94,0.35); background: rgba(244,63,94,0.07); }
.loss-card   .metric-value { color: #f43f5e; }
.neutral-card { border-color: #1e293b; }

.trend-card.up   { border-color: rgba(34,197,94,0.35); background: rgba(34,197,94,0.07); }
.trend-card.down { border-color: rgba(244,63,94,0.35); background: rgba(244,63,94,0.07); }
.trend-val { font-size: 16px; letter-spacing: 1px; }
.up   .trend-val { color: #22c55e; }
.down .trend-val { color: #f43f5e; }
.neutral .trend-val { color: #94a3b8; }
.price-val { font-size: 17px; color: #38bdf8; }

.grid-section { display: flex; flex-direction: column; gap: 8px; }
.section-title {
  font-size: 12px; font-weight: 600; color: #94a3b8;
  text-transform: uppercase; letter-spacing: .5px;
  padding-bottom: 4px; border-bottom: 1px solid #1e293b;
}
.grid-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.grid-table th {
  text-align: left; padding: 6px 8px;
  color: #64748b; font-weight: 500; font-size: 11px;
  border-bottom: 1px solid #1e293b;
}
.grid-table td { padding: 6px 8px; border-bottom: 1px solid rgba(30,41,59,0.5); }
.grid-table tr:last-child td { border-bottom: none; }

.badge {
  display: inline-block; padding: 2px 8px;
  border-radius: 4px; font-size: 11px; font-weight: 700; letter-spacing: .5px;
}
.badge-buy  { background: rgba(34,197,94,0.15);  color: #22c55e; border: 1px solid rgba(34,197,94,0.3); }
.badge-sell { background: rgba(244,63,94,0.15); color: #f43f5e; border: 1px solid rgba(244,63,94,0.3); }
.tp { color: #22c55e; }
.sl { color: #f43f5e; }
.empty-hint { text-align: center; padding: 24px 0; color: #475569; font-size: 13px; }
</style>

