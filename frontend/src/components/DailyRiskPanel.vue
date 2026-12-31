<template>
  <section class="card">
    <div class="card-header">
      <h2>单日止盈止损</h2>
      <span v-if="risk.view && risk.view.principal > 0" class="principal">
        当日余额基准 {{ risk.view.principal.toFixed(2) }} USD
      </span>
    </div>

    <p class="hint">
      逐笔止损/止盈已关闭，策略出场只由下表控制：触及「单日止盈」或「单日止损」时自动市价强平并停止当日开仓，
      次日 0 点自动恢复。填 0 表示该项不限制，改动保存后策略下一轮即生效，无需重启。
    </p>

    <p v-if="risk.error" class="error-tip">{{ risk.error }}</p>
    <p v-else-if="risk.loading && !risk.view" class="empty-tip">加载中…</p>
    <p v-else-if="savedTip" class="saved-tip">{{ savedTip }}</p>
    <p v-if="risk.view?.global_tp_sl_enabled === false" class="error-tip">
      全局调试开关已关闭（setting.json → GLOBAL_TP_SL.enabled = false）：单日止盈止损整体失效，下列参数暂不参与判定、也不会再锁定策略；改回 true 并重启策略后恢复（仅启动时读取，不热加载）。
    </p>
    <p v-if="risk.view?.data_ready === false" class="hint">配置已加载，盈亏和运行状态暂不可用，正在等待后台数据。</p>
    <p v-else-if="risk.view?.data_stale" class="hint">当前显示上次成功读取的数据，后台正在更新。</p>

    <table v-if="risk.view">
      <thead>
        <tr>
          <th>策略</th>
          <th>
            启用
            <span class="info-icon" tabindex="0" role="img" aria-label="启用说明">ⓘ
              <span class="info-pop">勾选 = 启用单日止盈止损，触及阈值即锁仓停止当日开仓；不勾选 = 不设限制，策略一直运行不锁仓。</span>
            </span>
          </th>
          <th>计算方式</th>
          <th>单日止盈</th>
          <th>单日止损</th>
          <th>今日已实现</th>
          <th>当前浮动</th>
          <th>今日合计</th>
          <th>状态</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="s in risk.view.strategies" :key="s.name">
          <td>
            <span v-if="risk.view.data_ready !== false" class="run-dot" :class="{ on: s.running }" :title="s.running ? '策略运行中' : '策略未运行'"></span>
            {{ s.label }}
            <span class="name-sub">{{ s.name }}</span>
          </td>

          <template v-if="risk.draft[s.name]">
            <td class="center">
              <input v-model="risk.draft[s.name].enabled" type="checkbox" />
            </td>
            <td>
              <select v-model="risk.draft[s.name].mode" :disabled="!risk.draft[s.name].enabled">
                <option value="usd">固定金额</option>
                <option value="principal_pct">余额基准百分比</option>
              </select>
            </td>
            <td>
              <div class="input-wrap">
                <input
                  v-model.number="risk.draft[s.name].target"
                  type="number"
                  min="0"
                  step="0.01"
                  :disabled="!risk.draft[s.name].enabled"
                />
                <span class="unit">{{ unitOf(s.name) }}</span>
              </div>
              <div class="usd-tip">{{ thresholdText(s.name, 'target') }}</div>
            </td>
            <td>
              <div class="input-wrap">
                <input
                  v-model.number="risk.draft[s.name].stop"
                  type="number"
                  min="0"
                  step="0.01"
                  :disabled="!risk.draft[s.name].enabled"
                />
                <span class="unit">{{ unitOf(s.name) }}</span>
              </div>
              <div class="usd-tip">{{ thresholdText(s.name, 'stop') }}</div>
            </td>
          </template>
          <template v-else>
            <td colspan="4" class="muted">—</td>
          </template>

          <td class="mono" :class="pnlClass(s.realized)">{{ risk.view.data_ready === false ? '—' : fmtMoney(s.realized) }}</td>
          <td class="mono" :class="pnlClass(s.floating)">{{ risk.view.data_ready === false ? '—' : fmtMoney(s.floating) }}</td>
          <td class="mono" :class="pnlClass(s.total)"><b>{{ risk.view.data_ready === false ? '—' : fmtMoney(s.total) }}</b></td>
          <td>
            <span v-if="s.locked || risk.view.data_ready !== false" class="badge" :class="badgeClass(s)">{{ badgeText(s) }}</span>
            <span v-else class="muted">—</span>
            <div v-if="s.locked && s.locked_at" class="lock-time">{{ s.locked_at.slice(11) }}</div>
          </td>
          <td>
            <button v-if="s.locked" class="refresh-btn small" @click="onResume(s)">恢复交易</button>
            <span v-else class="muted">—</span>
          </td>
        </tr>
      </tbody>
    </table>

    <p v-if="risk.view" class="foot">
      今日 {{ risk.view.today }}
      <span v-if="risk.view.updated_at" class="foot-sub">· 配置更新于 {{ risk.view.updated_at }}</span>
      <span class="foot-sub">· 盈亏口径：当日已实现 + 当前浮动</span>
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
import { useDailyRiskStore } from '../stores/dailyRisk'
import { failText, showToast } from '../utils/toast'

const risk = useDailyRiskStore()
const savedTip = ref('')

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

function unitOf(name) {
  return risk.draft[name]?.mode === 'principal_pct' ? '%' : 'USD'
}

function thresholdText(name, key) {
  if (risk.draft[name]?.mode === 'principal_pct' && !(risk.view?.principal > 0)) return '余额基准待获取'
  return `= ${risk.toUsd(name, key).toFixed(2)} USD`
}

function badgeText(s) {
  if (s.status === 'global_disabled') return '全局关闭(调试)'
  if (s.locked) return s.locked_kind === 'target' ? '已止盈锁定' : '已止损锁定'
  if (s.status === 'target') return '触发止盈'
  if (s.status === 'stop') return '触发止损'
  if (s.status === 'balance_unavailable') return '余额基准不可用'
  if (!s.enabled) return '不限制'
  return '正常'
}

function badgeClass(s) {
  if (s.status === 'global_disabled') return 'badge-off'
  if (s.locked || s.status === 'target' || s.status === 'stop') return 'badge-stop'
  if (s.status === 'balance_unavailable') return 'badge-off'
  if (!s.enabled) return 'badge-off'
  return 'badge-ok'
}

async function onSave() {
  const ok = await risk.save()
  if (ok) {
    showToast('ok', '保存成功，策略下一轮扫描即按新额度判定')
  } else {
    showToast('fail', `保存失败：${failText(risk.error)}`)
  }
}

async function onResume(s) {
  const unlocked = await risk.resume(s.name)
  if (unlocked) {
    savedTip.value = `${s.label} 已解除今日锁定`
    showToast('ok', `${s.label} 已解除今日锁定；若当日盈亏仍超过阈值，策略会再次自动锁定`)
    setTimeout(() => { savedTip.value = '' }, 4000)
  } else {
    showToast('fail', `解除锁定失败：${failText(risk.error || '请检查后端服务后重试')}`)
  }
}

let timer = null

onMounted(() => {
  risk.load()
  let elapsed = 0
  timer = setInterval(() => {
    elapsed += 3
    if (document.visibilityState === 'visible' && !risk.dirty && (risk.view?.refreshing || elapsed >= 30)) {
      elapsed = 0
      risk.load(true)
    }
  }, 3000)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<style scoped>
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

.principal {
  font-size: 12px;
  color: #94a3b8;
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

.info-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 15px;
  height: 15px;
  margin-left: 3px;
  border-radius: 50%;
  border: 1px solid rgba(148, 163, 184, 0.5);
  color: #94a3b8;
  font-size: 11px;
  line-height: 1;
  cursor: help;
  position: relative;
  vertical-align: middle;
}

.info-icon .info-pop {
  display: none;
  position: absolute;
  top: 22px;
  left: 50%;
  transform: translateX(-50%);
  width: 220px;
  padding: 8px 10px;
  background: #1e293b;
  color: #e2e8f0;
  border: 1px solid rgba(148, 163, 184, 0.35);
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.6;
  font-weight: normal;
  text-align: left;
  z-index: 50;
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.35);
  white-space: normal;
}

.info-icon:hover .info-pop,
.info-icon:focus .info-pop {
  display: block;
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
  font-size: 12px;
  border: 1px solid transparent;
  white-space: nowrap;
}

.badge-ok {
  color: #4ade80;
  background: rgba(74, 222, 128, 0.12);
  border-color: rgba(74, 222, 128, 0.35);
}

.badge-stop {
  color: #f87171;
  background: rgba(248, 113, 113, 0.14);
  border-color: rgba(248, 113, 113, 0.4);
}

.badge-off {
  color: #94a3b8;
  background: rgba(148, 163, 184, 0.12);
  border-color: rgba(148, 163, 184, 0.3);
}

.lock-time {
  margin-top: 3px;
  font-size: 11px;
  color: #64748b;
}

.small {
  width: auto;
  min-width: 0;
  padding: 3px 10px;
  font-size: 12px;
}

.muted {
  color: #64748b;
}

.mono {
  font-variant-numeric: tabular-nums;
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
