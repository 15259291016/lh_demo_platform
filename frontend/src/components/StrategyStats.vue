<template>
  <section class="card">
    <div class="card-header">
      <h2>策略盈亏统计</h2>
      <div class="stats-toolbar">
        <button
          v-for="d in rangeOptions"
          :key="d"
          class="refresh-btn range-btn"
          :class="{ active: stats.days === d }"
          @click="stats.setDays(d)"
        >
          {{ d }}天
        </button>
        <button class="refresh-btn" :disabled="stats.summaryLoading" @click="stats.refresh()">
          {{ stats.summaryLoading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <p v-if="stats.summaryError" class="error-tip">{{ stats.summaryError }}</p>
    <p v-else-if="stats.summaryLoading && !stats.summary" class="empty-tip">统计加载中…</p>

    <template v-if="stats.summary">
      <p class="range-tip">
        统计区间 {{ stats.summary.from }} ~ {{ stats.summary.to }}
        <span v-if="stats.summary.totals" class="range-sub">
          （{{ stats.summary.totals.trades }} 笔回合，其中未平仓 {{ stats.summary.totals.open }} 笔）
        </span>
      </p>

      <!-- 总览 -->
      <div class="kpi-grid">
        <div class="kpi">
          <span>累计盈亏</span>
          <b :class="pnlClass(stats.summary.totals.net)">{{ fmtMoney(stats.summary.totals.net) }}</b>
        </div>
        <div class="kpi">
          <span>交易笔数</span>
          <b>{{ stats.summary.totals.trades }}</b>
        </div>
        <div class="kpi">
          <span>买入 / 卖出</span>
          <b>{{ stats.summary.totals.buy }} / {{ stats.summary.totals.sell }}</b>
        </div>
        <div class="kpi">
          <span>胜率</span>
          <b>{{ stats.summary.totals.win_rate }}%</b>
        </div>
        <div class="kpi">
          <span>手续费 / 库存费</span>
          <b>{{ fmtMoney(stats.summary.totals.commission) }} / {{ fmtMoney(stats.summary.totals.swap) }}</b>
        </div>
      </div>

      <!-- 按策略 -->
      <h3 class="sub-title">按策略汇总</h3>
      <table>
        <thead>
          <tr>
            <th>策略</th>
            <th>魔法号</th>
            <th>笔数</th>
            <th>买入</th>
            <th>卖出</th>
            <th>胜 / 负</th>
            <th>胜率</th>
            <th>累计盈亏</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in stats.summary.strategies" :key="s.name">
            <td>
              {{ strategyLabel(s.name) }}
              <span class="name-sub">{{ s.name }}</span>
            </td>
            <td class="mono">{{ s.magic }}</td>
            <td>{{ s.trades }}</td>
            <td>{{ s.buy }}</td>
            <td>{{ s.sell }}</td>
            <td>{{ s.win }} / {{ s.loss }}</td>
            <td>{{ s.win_rate }}%</td>
            <td :class="pnlClass(s.net)">{{ fmtMoney(s.net) }}</td>
          </tr>
          <tr v-if="!stats.summary.strategies.length">
            <td colspan="8" class="empty-cell">该区间内没有成交记录</td>
          </tr>
        </tbody>
      </table>

      <!-- 按日期 -->
      <h3 class="sub-title">按日期明细</h3>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>日期</th>
              <th>笔数</th>
              <th>买入</th>
              <th>卖出</th>
              <th>胜 / 负</th>
              <th>当日盈亏</th>
              <th>策略构成</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in stats.summary.daily" :key="d.date">
              <td class="mono">{{ d.date }}</td>
              <td>{{ d.trades }}</td>
              <td>{{ d.buy }}</td>
              <td>{{ d.sell }}</td>
              <td>{{ d.win }} / {{ d.loss }}</td>
              <td :class="pnlClass(d.net)">{{ fmtMoney(d.net) }}</td>
              <td>
                <span v-for="(v, k) in d.strategies" :key="`${d.date}-${k}`" class="chip">
                  {{ strategyLabel(k) }}
                  <b :class="pnlClass(v.net)">{{ fmtMoney(v.net) }}</b>
                </span>
              </td>
            </tr>
            <tr v-if="!stats.summary.daily.length">
              <td colspan="7" class="empty-cell">该区间内没有平仓记录</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 买卖操作记录 -->
      <div class="sub-head">
        <h3 class="sub-title" style="margin:0">买卖操作记录</h3>
        <div class="filters">
          <select v-model="stats.filterStrategy" @change="stats.loadTrades()">
            <option value="">全部策略</option>
            <option v-for="s in stats.summary.strategies" :key="`f-${s.name}`" :value="s.name">
              {{ strategyLabel(s.name) }}
            </option>
          </select>
          <select v-model="stats.filterSide" @change="stats.loadTrades()">
            <option value="">全部方向</option>
            <option value="BUY">仅买入 BUY</option>
            <option value="SELL">仅卖出 SELL</option>
          </select>
        </div>
      </div>

      <p v-if="stats.tradesError" class="error-tip">{{ stats.tradesError }}</p>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>平仓时间</th>
              <th>策略</th>
              <th>方向</th>
              <th>手数</th>
              <th>开仓价</th>
              <th>平仓价</th>
              <th>开仓时间</th>
              <th>盈亏</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in stats.trades" :key="t.position_id">
              <td class="mono">{{ t.close_time || '持仓中' }}</td>
              <td>{{ strategyLabel(t.strategy) }}</td>
              <td :class="t.side === 'BUY' ? 'side-buy' : 'side-sell'">{{ t.side }}</td>
              <td>{{ t.volume }}</td>
              <td class="mono">{{ t.open_price }}</td>
              <td class="mono">{{ t.closed ? t.close_price : '-' }}</td>
              <td class="mono">{{ t.open_time }}</td>
              <td :class="pnlClass(t.closed ? t.net : 0)">
                {{ t.closed ? fmtMoney(t.net) : '未平仓' }}
              </td>
            </tr>
            <tr v-if="!stats.trades.length">
              <td colspan="8" class="empty-cell">
                {{ stats.tradesLoading ? '加载中…' : '没有匹配的成交记录' }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
</template>

<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { useStatsStore } from '../stores/stats'

const stats = useStatsStore()
const rangeOptions = ref([7, 30, 90])

const LABELS = {
  gold_trade: '黄金快攻',
  gold_box_hedge: '箱体对冲',
  gold_donchian: '唐奇安严格突破',
  causal_law: '因果律',
  grid: '顺势网格',
  manual: '手动下单',
  unknown: '未知来源',
}

function strategyLabel(name) {
  return LABELS[name] || name || '未知'
}

function fmtMoney(v) {
  const n = Number(v || 0)
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)}`
}

function pnlClass(v) {
  const n = Number(v || 0)
  if (n > 0) return 'up'
  if (n < 0) return 'down'
  return ''
}

let timer = null

onMounted(async () => {
  await stats.refresh()
  // 统计页跟随成交变化，1 分钟静默刷新一次
  timer = setInterval(() => {
    if (document.visibilityState === 'visible') stats.refresh()
  }, 60000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
.stats-toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.stats-toolbar .refresh-btn {
  width: auto;
  min-width: 64px;
  padding: 0 12px;
}

.range-btn.active {
  background: rgba(56, 189, 248, 0.25);
  border-color: #38bdf8;
  color: #e0f2fe;
}

.range-tip {
  margin: 4px 0 12px;
  font-size: 12px;
  color: #94a3b8;
}

.range-sub {
  color: #64748b;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin-bottom: 6px;
}

.kpi {
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: rgba(30, 41, 59, 0.6);
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.kpi span {
  font-size: 12px;
  color: #94a3b8;
}

.kpi b {
  font-size: 18px;
}

.sub-title {
  margin: 18px 0 8px;
  font-size: 14px;
  color: #cbd5e1;
}

.sub-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin: 18px 0 8px;
  flex-wrap: wrap;
}

.filters {
  display: flex;
  gap: 8px;
}

.filters select {
  background: rgba(30, 41, 59, 0.9);
  color: #e2e8f0;
  border: 1px solid rgba(148, 163, 184, 0.35);
  border-radius: 8px;
  padding: 6px 10px;
  font-size: 13px;
}

.table-scroll {
  max-height: 340px;
  overflow: auto;
}

.table-scroll thead th {
  position: sticky;
  top: 0;
  background: rgba(15, 23, 42, 0.96);
  z-index: 1;
}

.mono {
  font-variant-numeric: tabular-nums;
}

.name-sub {
  margin-left: 6px;
  font-size: 11px;
  color: #64748b;
}

/* 方向标签用蓝/琥珀，避免与盈亏红绿混淆 */
.side-buy {
  color: #60a5fa;
}

.side-sell {
  color: #fbbf24;
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin: 2px 6px 2px 0;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: rgba(51, 65, 85, 0.7);
  border: 1px solid rgba(148, 163, 184, 0.25);
}

.empty-cell {
  text-align: center;
  color: #94a3b8;
}
</style>
