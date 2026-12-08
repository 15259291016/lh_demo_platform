<template>
  <section class="card">
    <div class="card-header">
      <h2>手数设置</h2>
    </div>

    <p class="hint">
      每个策略单独配置，互不影响：<b>自动计算</b> 按「净值 × 风险{{ lot.view?.risk_pct ?? '--' }}% × 连胜复利 × 仓位占用倍率」算手数，
      止损距离越远手数越小；<b>自定义</b> 每笔固定按填的手数下单，忽略风险与复利。
      保存后策略下一轮扫描生效，无需重启。
    </p>

    <p v-if="lot.error" class="error-tip">{{ lot.error }}</p>
    <p v-else-if="lot.loading && !lot.view" class="empty-tip">加载中…</p>

    <table v-if="lot.view && lot.draft">
      <thead>
        <tr>
          <th>策略</th>
          <th>手数模式</th>
          <th>每单手数</th>
          <th>连胜倍率上限</th>
          <th>资金影响</th>
          <th>说明</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="s in lot.view.strategies" :key="s.name">
          <td>
            <b>{{ s.label }}</b>
            <span class="name-sub">{{ s.name }}</span>
          </td>
          <td>
            <select
              v-if="lot.draft[s.name]"
              v-model="lot.draft[s.name].mode"
              :disabled="!s.supports_auto"
              @change="onModeChange(s.name)"
            >
              <option v-if="s.supports_auto" value="auto">自动计算</option>
              <option value="fixed">自定义手数</option>
            </select>
          </td>
          <td>
            <div v-if="lot.draft[s.name]" class="lot-input">
              <input
                v-model.number="lot.draft[s.name].fixed_lot"
                type="number"
                step="0.01"
                min="0.01"
                placeholder="自动计算无需填写"
                :disabled="lot.draft[s.name].mode !== 'fixed'"
              />
              <span class="unit">手</span>
            </div>
            <em v-if="lot.view.volume_min != null" class="min-tip">
              最小 {{ lot.view.volume_min }} · 步长 {{ lot.view.volume_step }}
            </em>
          </td>
          <td class="cap-cell">
            <template v-if="s.max_momentum_mult != null && lot.draft[s.name]">
              <div class="lot-input">
                <input
                  v-model.number="lot.draft[s.name].max_momentum_mult"
                  type="number"
                  min="1"
                  max="10"
                  step="0.1"
                  :disabled="lot.draft[s.name]?.mode !== 'auto'"
                />
                <span class="unit">x</span>
              </div>
              <em class="cap-tip">
                {{ lot.draft[s.name]?.mode === 'auto'
                  ? `1.0=不叠加 · 上限 ${Number(lot.draft[s.name]?.max_momentum_mult || 1).toFixed(1)}x 时风险≈${(lot.view?.risk_pct * Number(lot.draft[s.name]?.max_momentum_mult || 1) * 1.5).toFixed(1)}%净值`
                  : '自定义手数下不生效' }}
              </em>
            </template>
            <span v-else class="muted">—</span>
          </td>
          <td class="money">
            <template v-if="impact(s)">
              <b>{{ impact(s).perDollar.toFixed(2) }}</b> USD / 每 1 美元价差
              <em v-if="impact(s).spread != null">
                · 止损 {{ s.stop_usd }} USD ≈ {{ impact(s).spread.toFixed(2) }} 美元波动
              </em>
            </template>
            <span v-else class="muted">由策略按止损距离实时计算</span>
          </td>
          <td class="note">
            <template v-if="s.name === 'gold_trade'">
              {{ lot.draft[s.name]?.mode === 'auto' ? `按风险 ${lot.view.risk_pct}% 自动换算` : '每笔固定，忽略风险比例与复利' }}
            </template>
            <template v-else-if="s.name === 'gold_box_hedge'">
              该策略只支持固定手数（双臂各按此手数建仓）
            </template>
            <template v-else>
              该策略只支持固定手数，每笔按此手数建仓
            </template>
          </td>
        </tr>
      </tbody>
    </table>

    <p class="lot-foot">
      ⚠ XAUUSD 1 手 = 100 盎司，0.01 手约 1 美元/每 1 美元价差；手数翻倍，单笔亏损也翻倍。
      连胜倍率上限只管「自动计算」模式：连胜 2 笔起每笔 ×1.5，累计不超过此值；调到更小时当前倍率立即回落。
      自定义手数过大时，单笔止损（上方「单笔止损止盈」按金额设定）会提前触发。
    </p>

    <div class="foot-actions">
      <span v-if="lot.dirty" class="dirty-dot">● 有未保存修改</span>
      <button class="refresh-btn" :disabled="lot.loading" @click="lot.load()">
        {{ lot.loading ? '刷新中…' : '刷新' }}
      </button>
      <button class="refresh-btn primary" :disabled="lot.saving" @click="onSave">
        {{ lot.saving ? '保存中…' : '保存' }}
      </button>
    </div>
  </section>
</template>

<script setup>
import { onMounted } from 'vue'
import { useLotModeStore } from '../stores/lotMode'
import { failText, showToast } from '../utils/toast'

const lot = useLotModeStore()

// 切到自动计算时清空固定手数，避免用户误以为这个值仍在生效
function onModeChange(name) {
  const d = lot.draft[name]
  if (!d) return
  if (d.mode === 'auto') d.fixed_lot = null
  else if (!d.fixed_lot || Number(d.fixed_lot) <= 0) d.fixed_lot = 0.01
}

async function onSave() {
  // 先做本地校验，避免明显错误也发一轮请求
  for (const s of lot.view?.strategies || []) {
    const d = lot.draft[s.name]
    if (!d) continue
    if (d.mode === 'fixed') {
      const v = Number(d.fixed_lot)
      if (!Number.isFinite(v) || v <= 0) {
        showToast('fail', `保存失败：${s.label}的手数必须大于 0`)
        return
      }
      if (v > 100) {
        showToast('fail', `保存失败：${s.label}的手数过大（上限 100 手）`)
        return
      }
    }
    if (s.max_momentum_mult != null) {
      const cap = Number(d.max_momentum_mult)
      if (!Number.isFinite(cap) || cap < 1 || cap > 10) {
        showToast('fail', `保存失败：${s.label}的连胜倍率上限须在 1.0~10.0 之间`)
        return
      }
    }
  }

  const ok = await lot.save()
  if (ok) {
    showToast('ok', '保存成功，策略下一轮扫描即按新设置下单')
  } else {
    showToast('fail', `保存失败：${failText(lot.error)}`)
  }
}

// 手数 → 资金影响：每 1 美元价差盈亏 = 手数 × 每手每价差价值；止损金额换算成价差 = 止损 ÷ 该值
function impact(s) {
  const d = lot.draft[s.name]
  if (!d || d.mode !== 'fixed') return null
  const lotN = Number(d.fixed_lot || 0)
  const vpu = Number(lot.view?.value_per_price_unit || 0)
  if (!lotN || !vpu) return null
  const perDollar = lotN * vpu
  const stop = Number(s.stop_usd || 0)
  return { perDollar, spread: stop > 0 ? stop / perDollar : null }
}

onMounted(() => {
  lot.load()
})
</script>

<style scoped>
.toolbar { display: flex; gap: 8px; align-items: center; }
.dirty-dot { font-size: 12px; color: #fbbf24; }
.hint { margin: 0 0 12px; font-size: 13px; color: #94a3b8; line-height: 1.6; }
.hint b { color: #cbd5e1; }
.name-sub { margin-left: 6px; font-size: 11px; color: #64748b; }
.lot-input { display: flex; align-items: center; gap: 6px; }
.lot-input input { width: 96px; }
.lot-input .unit { font-size: 12px; color: #94a3b8; }
.lot-input input[type=number] { width: 72px; }
.min-tip { font-style: normal; display: block; margin-top: 4px; font-size: 11px; color: #64748b; }
.cap-cell { white-space: nowrap; }
.cap-tip { font-style: normal; display: block; margin-top: 4px; font-size: 11px; color: #64748b; }
td.note { font-size: 12px; color: #94a3b8; }
td.money { font-size: 12px; color: #cbd5e1; white-space: nowrap; }
td.money b { color: #e0f2fe; font-variant-numeric: tabular-nums; }
td.money em { font-style: normal; color: #64748b; }
td.money .muted { color: #64748b; }
.lot-foot { margin: 12px 0 0; font-size: 12px; color: #94a3b8; }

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
</style>
