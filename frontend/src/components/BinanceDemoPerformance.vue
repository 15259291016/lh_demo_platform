<template>
  <div class="demo-performance">
    <section class="card">
      <div class="card-header performance-header">
        <div>
          <h2>BTCUSDT 永续合约模拟收益</h2>
          <p class="empty-tip">Binance Demo 模拟盘 · 净盈亏已扣 USDT 手续费，未计入资金费。</p>
        </div>
        <div class="performance-actions">
          <label>统计区间
            <select v-model.number="days" @change="load(false)">
              <option :value="1">近 24 小时</option>
              <option :value="3">近 3 天</option>
              <option :value="7">近 7 天</option>
            </select>
          </label>
          <button class="refresh-btn" :disabled="loading" @click="load()">{{ loading ? '刷新中…' : '刷新收益' }}</button>
        </div>
      </div>
      <p v-if="error" class="error-tip" role="alert">{{ error }}<template v-if="report">。下方保留上次成功加载的数据。</template></p>
      <p v-if="report" class="empty-tip">数据截至 {{ date(report.as_of) }}（北京时间）</p>
      <p v-else-if="loading" class="empty-tip" role="status">正在读取模拟盘成交…</p>
    </section>

    <template v-if="report">
      <div class="performance-grid">
        <section v-for="(stats, id) in report.strategies" :key="id" class="card strategy-summary">
          <h2>{{ names[id] }}</h2>
          <p class="pnl" :class="tone(stats.net_pnl)">{{ stats.closed ? money(stats.net_pnl, true) : '—' }} <small v-if="stats.closed && stats.net_pnl != null">USDT</small></p>
          <dl class="summary-values">
            <div><dt>入场订单</dt><dd>{{ stats.entries }}</dd></div>
            <div><dt>已平仓</dt><dd>{{ stats.closed }}</dd></div>
            <div><dt>盈利笔数</dt><dd>{{ stats.wins ?? '—' }}</dd></div>
            <div><dt>平仓交易手续费</dt><dd>{{ money(stats.commission_usdt) }} U</dd></div>
          </dl>
          <p v-if="stats.unmatched" class="empty-tip">{{ stats.unmatched }} 笔成交待核对，未纳入收益。</p>
        </section>
      </div>

      <section class="card">
        <h2>当前持仓</h2>
        <template v-if="report.position">
          <dl class="summary-values position-values">
            <div><dt>策略</dt><dd>{{ names[report.position.strategy] }}</dd></div>
            <div><dt>方向 / 数量</dt><dd>{{ side(report.position.side) }} / {{ report.position.quantity }} BTC</dd></div>
            <div><dt>入场价</dt><dd>{{ money(report.position.entry_price) }}</dd></div>
            <div><dt>标记价</dt><dd>{{ money(report.position.mark_price) }}</dd></div>
            <div><dt>浮动盈亏</dt><dd :class="tone(report.position.unrealized_pnl)">{{ money(report.position.unrealized_pnl, true) }} U</dd></div>
          </dl>
        </template>
        <p v-else class="empty-tip">{{ report.unattributed_position ? '模拟盘有 BTCUSDT 持仓，暂无法归属到这两个策略。' : '当前没有 BTCUSDT 持仓。' }}</p>
      </section>

      <section class="card">
        <h2>策略订单与成交</h2>
        <div v-if="report.trades.length" class="trade-scroll">
          <table class="ui-table">
            <thead><tr>
              <th scope="col">策略 / 方向</th><th scope="col">状态</th><th scope="col">开仓时间</th>
              <th scope="col">平仓时间</th><th scope="col">数量（BTC）</th>
              <th scope="col">开仓均价</th><th scope="col">平仓均价</th>
              <th scope="col">手续费（U）</th><th scope="col">净盈亏（U）</th>
            </tr></thead>
            <tbody>
              <tr v-for="trade in report.trades" :key="trade.id">
                <td>{{ names[trade.strategy] }} <span class="side-label">{{ side(trade.side) }}</span></td>
                <td>{{ (trade.state === 'closed' && reasons[trade.exit_reason]) || states[trade.state] }}<small v-if="trade.state === 'unfilled'" class="order-status">{{ orderStates[trade.order_status] ?? trade.order_status }}</small></td>
                <td>{{ date(trade.opened_at) }}</td>
                <td>{{ date(trade.last_exit_at) }}</td>
                <td>{{ trade.quantity }}</td>
                <td>{{ money(trade.entry_price) }}</td>
                <td>{{ money(trade.exit_price) }}</td>
                <td>{{ money(trade.commission_usdt) }}</td>
                <td :class="tone(trade.net_pnl)">{{ money(trade.net_pnl, true) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-else class="empty-tip">该区间还没有这两个策略的模拟盘订单。</p>
      </section>
    </template>
  </div>
</template>

<script setup>
import { date, demoStrategyNames as names, money, side, tone, useBinanceDemoPerformance } from '../composables/useBinanceDemoPerformance'

const reasons = { stop: '止损平仓', target: '止盈平仓', timeout: '超时平仓' }
const states = { open: '持仓中', closed: '已平仓', unfilled: '未成交', unmatched: '待核对' }
const orderStates = { NEW: '待成交', CANCELED: '已取消', REJECTED: '已拒绝', EXPIRED: '已过期', EXPIRED_IN_MATCH: '已过期' }
const { days, report, error, loading, load } = useBinanceDemoPerformance()
</script>

<style scoped>
.performance-header, .performance-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.performance-header { justify-content: space-between; }
.performance-header h2 { margin-bottom: 4px; }
.performance-header p { margin: 0; }
.performance-actions label { display: flex; align-items: center; gap: 8px; }
.performance-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 280px), 1fr)); gap: 16px; }
.strategy-summary h2 { font-size: 16px; }
.pnl { font-size: 28px; font-weight: 650; margin: 6px 0 16px; font-variant-numeric: tabular-nums; }
.pnl small { font-size: 13px; font-weight: normal; }
.summary-values { display: grid; grid-template-columns: repeat(auto-fit, minmax(105px, 1fr)); gap: 12px; margin: 0; }
.position-values { grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); }
.summary-values dt, .side-label, .order-status { color: #94a3b8; font-size: 12px; }
.summary-values dd { margin: 4px 0 0; font-variant-numeric: tabular-nums; }
.trade-scroll { overflow-x: auto; }
.trade-scroll th, .trade-scroll td { white-space: nowrap; }
.order-status { display: block; }
.gain { color: #5ee1a1; }
.loss { color: #fda4af; }
</style>
