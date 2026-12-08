<template>
  <section class="card">
    <div class="card-header">
      <h2>单笔止损止盈</h2>
    </div>

    <p class="hint">
      <b>「启用」= 是否在策略自身买卖平仓之外，再叠加单笔止盈止损：</b>
      勾选后，某一笔自己的浮盈触线就只平这一笔、其它仓位不动；<b>不勾选则只按策略自己的买卖信号平仓</b>，
      本表阈值不参与。三个策略各自独立配置，默认只有黄金快攻启用。
      「挂服务器单」开启后，下单会把止损/止盈挂到券商，进程断线也有保护（成交后按实际价重挂一次）。
      阈值填 0 表示该项不限制。
    </p>

    <p v-if="risk.error" class="error-tip">{{ risk.error }}</p>
    <p v-else-if="risk.loading && !risk.view" class="empty-tip">加载中…</p>
    <p v-else-if="savedTip" class="saved-tip">{{ savedTip }}</p>

    <table v-if="risk.view">
      <thead>
        <tr>
          <th>策略</th>
          <th title="勾选=叠加单笔止盈止损；不勾选=只按策略自身买卖平仓">单笔生效</th>
          <th>口径</th>
          <th>单笔止损</th>
          <th>单笔止盈</th>
          <th>服务器挂单</th>
          <th>当前持仓</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="s in risk.view.strategies" :key="s.name">
          <td>
            <span class="run-dot" :class="{ on: s.running }" :title="s.running ? '策略运行中' : '策略未运行'"></span>
            {{ s.label }}
            <span class="name-sub">{{ s.name }}</span>
          </td>

          <template v-if="risk.draft[s.name]">
            <td class="center">
              <input
                v-model="risk.draft[s.name].enabled"
                type="checkbox"
                :title="risk.draft[s.name].enabled ? '已叠加单笔止盈止损' : '仅按策略自身买卖平仓'"
              />
            </td>
            <td>
              <select v-model="risk.draft[s.name].mode" :disabled="!risk.draft[s.name].enabled">
                <option value="usd">按金额(USD)</option>
                <option value="price">按价差</option>
              </select>
            </td>
            <td>
              <div class="input-wrap">
                <input
                  v-model.number="risk.draft[s.name].stop"
                  type="number"
                  min="0"
                  max="100000"
                  step="0.1"
                  :disabled="!risk.draft[s.name].enabled"
                />
                <span class="unit">{{ risk.unitOf(s.name) }}</span>
              </div>
              <div class="usd-tip">{{ convTip(s.name, 'stop') }}</div>
            </td>
            <td>
              <div class="input-wrap">
                <input
                  v-model.number="risk.draft[s.name].target"
                  type="number"
                  min="0"
                  max="100000"
                  step="0.1"
                  :disabled="!risk.draft[s.name].enabled"
                />
                <span class="unit">{{ risk.unitOf(s.name) }}</span>
              </div>
              <div class="usd-tip">{{ convTip(s.name, 'target') }}</div>
            </td>
            <td class="center">
              <input
                v-model="risk.draft[s.name].server_sl_tp"
                type="checkbox"
                :disabled="!risk.draft[s.name].enabled"
              />
            </td>
          </template>
          <template v-else>
            <td colspan="5" class="muted">—</td>
          </template>

          <td>
            <span v-if="!s.position_count" class="muted">无持仓</span>
            <div v-for="p in s.positions" :key="p.ticket" class="pos-line">
              <span class="pos-side" :class="p.type === 'BUY' ? 'side-buy' : 'side-sell'">{{ p.type }}</span>
              <span class="mono">{{ p.volume }}手 @{{ fmt(p.price_open) }}</span>
              <span class="mono" :class="pnlClass(p.profit)">{{ signed(p.profit) }}</span>
              <span class="pos-sep">/</span>
              <span class="mono muted">
                止损 {{ p.stop_usd.toFixed(2) }}<template v-if="p.sl > 0">（价 {{ p.sl.toFixed(2) }}）</template>
                · 止盈 {{ p.target_usd.toFixed(2) }}<template v-if="p.tp > 0">（价 {{ p.tp.toFixed(2) }}）</template>
              </span>
              <span class="badge" :class="p.server_protected ? 'badge-ok' : 'badge-off'">
                {{ p.server_protected ? '已挂服务器单' : '仅本地判定' }}
              </span>
            </div>
          </td>
        </tr>
      </tbody>
    </table>

    <p v-if="risk.view" class="foot">
      今日 {{ risk.view.today }}
      <span v-if="risk.view.updated_at" class="foot-sub">· 配置更新于 {{ risk.view.updated_at }}</span>
      <span class="foot-sub">· 0–100000，步长 0.1，0=不限制；换算按最小手数（0.01 手）估算价差，实际按开仓手数分档</span>
    </p>

    <div class="foot-actions">
      <span v-if="risk.dirty" class="dirty-dot">● 有未保存修改</span>
      <button class="refresh-btn" :disabled="risk.loading" @click="risk.load()">
        {{ risk.loading ? '刷新中…' : '刷新' }}
      </button>
      <button class="refresh-btn primary" :disabled="risk.saving" @click="onSave">
        {{ risk.saving ? '保存中…' : '保存' }}
      </button>
    </div>
  </section>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useTradeSlTpStore } from '../stores/tradeSlTp'
import { failText, showToast } from '../utils/toast'

const risk = useTradeSlTpStore()
const savedTip = ref('')

function fmt(v) {
  return Number(v || 0).toFixed(2)
}

function signed(v) {
  const n = Number(v || 0)
  return `${n >= 0 ? '+' : ''}${n.toFixed(2)}`
}

function pnlClass(v) {
  const n = Number(v || 0)
  if (n > 0) return 'up'
  if (n < 0) return 'down'
  return ''
}

// 换算提示：usd 口径给出「不同手数下对应的价差」，因为同一笔钱手数越小价差越宽
function convTip(name, key) {
  const d = risk.draft[name]
  if (!d) return ''
  const val = Number(d[key] || 0)
  if (val <= 0) return '不限'
  if (d.mode === 'price') {
    return '所有手数统一触发线'
  }
  const dist = risk.priceAtMin(name, key)
  if (!dist) return '—'
  return `0.01手≈${dist.toFixed(2)} · 0.1手≈${(dist / 10).toFixed(2)}`
}

async function onSave() {
  const ok = await risk.save()
  if (ok) {
    showToast('ok', '保存成功，策略下一轮扫描即按新阈值判定')
  } else {
    showToast('fail', `保存失败：${failText(risk.error)}`)
  }
}

let timer = null

onMounted(async () => {
  await risk.load()
  timer = setInterval(() => {
    if (document.visibilityState === 'visible' && !risk.dirty) risk.load(true)
  }, 15000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
:deep(th) {
  white-space: nowrap;
}

.dirty-dot { font-size: 12px; color: #fbbf24; }
.toolbar {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.toolbar .refresh-btn {
  width: auto;
  min-width: 64px;
  padding: 0 12px;
}

.primary {
  border-color: #38bdf8;
  color: #e0f2fe;
}

.primary:disabled {
  opacity: 0.55;
}

.hint {
  margin: 4px 0 12px;
  font-size: 12px;
  line-height: 1.7;
  color: #94a3b8;
}

.saved-tip {
  margin: 0 0 10px;
  font-size: 12px;
  color: #4ade80;
}

.center {
  text-align: center;
}

.run-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  margin-right: 6px;
  background: #64748b;
  vertical-align: middle;
}

.run-dot.on {
  background: #4ade80;
  box-shadow: 0 0 6px rgba(74, 222, 128, 0.8);
}

select {
  background: rgba(30, 41, 59, 0.9);
  color: #e2e8f0;
  border: 1px solid rgba(148, 163, 184, 0.35);
  border-radius: 8px;
  padding: 5px 8px;
  font-size: 13px;
}

select:disabled,
input:disabled {
  opacity: 0.5;
}

.input-wrap {
  display: flex;
  align-items: center;
  gap: 4px;
}

.input-wrap input {
  width: 84px;
  background: rgba(15, 23, 42, 0.9);
  color: #e2e8f0;
  border: 1px solid rgba(148, 163, 184, 0.35);
  border-radius: 8px;
  padding: 5px 8px;
  font-size: 13px;
}

.unit {
  font-size: 12px;
  color: #94a3b8;
}

.usd-tip {
  margin-top: 3px;
  font-size: 11px;
  color: #64748b;
}

.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  border: 1px solid transparent;
  white-space: nowrap;
}

.badge-ok {
  color: #4ade80;
  background: rgba(74, 222, 128, 0.12);
  border-color: rgba(74, 222, 128, 0.35);
}

.badge-off {
  color: #94a3b8;
  background: rgba(148, 163, 184, 0.12);
  border-color: rgba(148, 163, 184, 0.3);
}

.pos-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 12px;
  line-height: 1.9;
}

.pos-side {
  padding: 0 6px;
  border-radius: 6px;
  border: 1px solid rgba(148, 163, 184, 0.35);
  color: #cbd5e1;
}

.pos-sep {
  color: #475569;
}

.mono {
  font-variant-numeric: tabular-nums;
}

.muted {
  color: #64748b;
}

.name-sub {
  margin-left: 6px;
  font-size: 11px;
  color: #64748b;
}

.foot {
  margin: 10px 0 0;
  font-size: 12px;
  color: #94a3b8;
}

.foot-actions {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
}

.foot-actions .refresh-btn {
  width: auto;
  min-width: 64px;
  padding: 0 12px;
}

.foot-sub {
  margin-left: 6px;
  color: #64748b;
}
</style>
