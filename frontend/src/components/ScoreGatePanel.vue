<template>
  <section class="card score-gate-panel">
    <div class="card-header">
      <div>
        <h2>评分门槛实验（方案 A）</h2>
        <span class="panel-sub">gold_score_gate · 母本黄金快攻冻结不动，本策略独立运行</span>
      </div>
      <div class="head-actions">
        <span class="run-badge" :class="running ? 'on' : 'off'">{{ running ? '运行中' : '已停止' }}</span>
        <button class="refresh-btn" type="button" @click="load()">刷新</button>
      </div>
    </div>

    <p v-if="error" class="error-tip">{{ error }}</p>

    <div class="rule-box">
      <strong>与母本的唯一差异</strong>
      <p>
        入场评分门槛从 0 提到 <b>{{ draft.min_entry_score }}</b>。评分满分 7 分，
        由时段、回归斜率、通道位置、动量、波动率五项相加；低于门槛的信号直接放弃，
        其余下单/止损/止盈逻辑与母本完全一致。
      </p>
      <p class="risk-note">
        每笔成交的入场评分会写入 runtime/gold_score_gate_scores.jsonl，
        跑满 30 笔后按评分分组统计胜率，用来验证门槛是否真的提高胜率。
      </p>
    </div>

    <div class="config-grid" v-if="view">
      <label>
        <span>入场评分门槛</span>
        <input v-model.number="draft.min_entry_score" type="number" min="0" max="7" step="1" />
        <em>0–7 整数；0=不过滤，3=只放行3分及以上。每高1分成交明显减少</em>
      </label>
      <label>
        <span>下单模式</span>
        <button class="mode-btn" :class="draft.dry_run ? 'dry' : 'live'" type="button" @click="toggleMode">
          {{ draft.dry_run ? '模拟运行（不下真单）' : '真实下单（危险）' }}
        </button>
        <em>切换真实下单需停止策略并二次确认</em>
      </label>
    </div>

    <div class="save-row">
      <span v-if="dirty" class="dirty-tip">● 有未保存修改</span>
      <span class="save-note">保存后策略下一轮热生效；运行中不许切换模拟/真实。</span>
      <button class="save-btn" type="button" @click="save" :disabled="saving">
        {{ saving ? '保存中…' : '保存' }}
      </button>
    </div>

    <div v-if="view" class="meta-row">
      <span>Magic <b>{{ view.config.magic }}</b></span>
      <span>配置更新 {{ view.config.updated_at || '尚未保存' }}</span>
      <span class="auto-sync-tip">每 15 秒自动同步</span>
    </div>
  </section>
</template>

<script setup>
import axios from 'axios'
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useExnessStore } from '../stores/exness'
import { failText, showToast } from '../utils/toast'

const api = axios.create({ baseURL: '/api/exness', timeout: 15000 })
const exness = useExnessStore()
const view = ref(null)
const error = ref('')
const saving = ref(false)
const keys = ['min_entry_score', 'dry_run']
const draft = ref({})
const liveConfirm = reactive({ allow_live: false, live_confirmation: '' })
let pollTimer = null

const running = computed(() => Boolean(exness.strategies?.gold_score_gate?.running))
const dirty = computed(() => {
  if (!view.value?.config) return false
  return keys.some((k) => draft.value[k] !== view.value.config[k])
})

function syncDraft() {
  const c = view.value?.config || {}
  draft.value = Object.fromEntries(keys.map((k) => [k, c[k]]))
}

async function load(silent = false) {
  try {
    const { data } = await api.get('/score-gate/config')
    view.value = data
    // 与母本面板同样的守卫：编辑中或脏状态不覆盖草稿
    if (!saving.value && !dirty.value) syncDraft()
    error.value = ''
  } catch (e) {
    if (!silent) error.value = failText(e, '读取评分策略配置失败')
  }
}

function toggleMode() {
  if (running.value) {
    showToast('请先停止评分策略，再切换模拟/真实下单', 'error')
    return
  }
  if (!draft.value.dry_run) {
    draft.value.dry_run = true
    return
  }
  liveConfirm.allow_live = false
  liveConfirm.live_confirmation = ''
  const input = window.prompt(
    '启用真实下单会动用真实资金。请输入 LIVE（大写）确认：',
    ''
  )
  if (input === 'LIVE') {
    liveConfirm.allow_live = true
    liveConfirm.live_confirmation = 'LIVE'
    draft.value.dry_run = false
  }
}

async function save() {
  if (saving.value) return
  saving.value = true
  try {
    const payload = {
      min_entry_score: Number(draft.value.min_entry_score),
      dry_run: Boolean(draft.value.dry_run),
      allow_live: liveConfirm.allow_live,
      live_confirmation: liveConfirm.live_confirmation,
    }
    const { data } = await api.post('/score-gate/config', payload)
    view.value = data
    liveConfirm.allow_live = false
    liveConfirm.live_confirmation = ''
    syncDraft()
    showToast('评分策略配置已保存，下一轮生效', 'success')
  } catch (e) {
    showToast(failText(e, '保存失败'), 'error')
    await load(true)
  } finally {
    saving.value = false
  }
}

onMounted(() => {
  load()
  pollTimer = window.setInterval(() => load(true), 15000)
})
onUnmounted(() => {
  if (pollTimer) window.clearInterval(pollTimer)
})
</script>

<style scoped>
.score-gate-panel .panel-sub { color: #94a3b8; font-size: 12px; }
.score-gate-panel .rule-box {
  border: 1px solid rgba(148, 163, 184, 0.25);
  border-radius: 8px;
  padding: 12px 16px;
  margin: 12px 0;
  font-size: 13px;
  line-height: 1.7;
}
.score-gate-panel .rule-box p { margin: 6px 0 0; }
.score-gate-panel .risk-note { color: #93c5fd; }
.score-gate-panel .config-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 16px;
  margin: 16px 0;
}
.score-gate-panel .config-grid label { display: flex; flex-direction: column; gap: 6px; font-size: 13px; }
.score-gate-panel .config-grid em { color: #94a3b8; font-size: 12px; font-style: normal; }
.score-gate-panel .save-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.score-gate-panel .dirty-tip { color: #fbbf24; font-size: 13px; }
.score-gate-panel .save-note { color: #94a3b8; font-size: 12px; }
.score-gate-panel .meta-row { display: flex; gap: 18px; flex-wrap: wrap; margin-top: 12px; color: #94a3b8; font-size: 12px; }
.score-gate-panel .auto-sync-tip { margin-left: auto; }
.score-gate-panel .error-tip { color: #f87171; font-size: 13px; }
</style>
