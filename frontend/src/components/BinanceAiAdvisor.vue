<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import axios from 'axios'

// Binance AI 策略研判面板：只读研判，不下单。
// 后端走 /api/binance/advisor/*，工具全部只读，本组件无任何下单入口。
const goal = ref('对 BTCUSDT 做一次盘前研判：判断行情状态、方向倾向、风险点并给出参数建议。')
const symbol = ref('BTCUSDT')
const busy = ref(false)
const answer = ref('')
const toolCalls = ref([])
const meta = ref(null)
const error = ref('')
const tools = ref([])
const showTools = ref(false)

const examples = [
  '对 BTCUSDT 做一次盘前研判：判断行情状态、方向倾向、风险点并给出参数建议。',
  '检查 ETHUSDT 当前行情状态和布林带信号，给出方向倾向。',
  '看看现在几个 Binance 策略的运行状态，有没有卡住的。',
]

const requests = new AbortController()
const tokenText = computed(() => {
  if (!meta.value?.total_tokens) return ''
  const t = meta.value.total_tokens
  return `${meta.value.elapsed}s · ${t.prompt}/${t.completion} tokens`
})

async function loadTools() {
  try {
    const { data } = await axios.get('/api/binance/advisor/tools', { signal: requests.signal, timeout: 15000 })
    tools.value = data.tools || []
  } catch (e) {
    // 工具清单加载失败不影响研判主流程
    tools.value = []
  }
}

async function run() {
  if (busy.value || !goal.value.trim() || !symbol.value.trim()) return
  busy.value = true
  error.value = ''
  answer.value = ''
  toolCalls.value = []
  meta.value = null
  try {
    const { data } = await axios.post('/api/binance/advisor/analyze', {
      goal: goal.value.trim(), symbol: symbol.value.trim().toUpperCase(),
    }, { signal: requests.signal, timeout: 180000 })
    answer.value = data.answer || ''
    toolCalls.value = data.tool_calls || []
    meta.value = { elapsed: data.elapsed, total_tokens: data.total_tokens, run_id: data.run_id }
  } catch (e) {
    if (axios.isCancel(e)) return
    const detail = e.response?.data?.detail
    error.value = Array.isArray(detail) ? '请检查交易对和任务内容' : detail || e.message || '研判失败'
  } finally {
    busy.value = false
  }
}

function fill(example) {
  goal.value = example
  const pair = example.match(/\b[A-Z0-9]+USDT\b/)
  if (pair) symbol.value = pair[0]
}

onMounted(loadTools)
onUnmounted(() => requests.abort())
</script>

<template>
  <section class="card advisor">
    <div class="advisor-head">
      <div>
        <h2>AI 策略研判</h2>
        <p class="sub">本地大模型驱动的盘前分析 · 只读研判，不下单 · U 本位合约已收盘行情，与策略同口径</p>
      </div>
      <button class="ghost-btn" @click="showTools = !showTools">
        {{ showTools ? '收起工具' : '可用工具 (' + tools.length + ')' }}
      </button>
    </div>

    <div v-if="showTools" class="tool-list">
      <span v-for="t in tools" :key="t.name" class="tool-chip" :title="t.description">
        <b v-if="t.readonly" class="ro">R</b> {{ t.name }}
      </span>
      <span v-if="!tools.length" class="sub">未登录或工具集加载失败</span>
    </div>

    <div class="examples">
      <button v-for="(ex, i) in examples" :key="i" class="ex-chip" @click="fill(ex)">{{ ex.slice(0, 22) }}…</button>
    </div>

    <div class="composer">
      <input v-model="symbol" class="symbol-input" aria-label="交易对" maxlength="20" />
      <textarea v-model="goal" class="goal-input" rows="2" aria-label="研判任务" maxlength="2000"
                placeholder="输入研判任务…" @keydown.ctrl.enter.exact.prevent="run" />
      <button class="run-btn" :disabled="busy || !goal.trim() || !symbol.trim()" @click="run">
        {{ busy ? '研判中…' : '开始研判' }}
      </button>
    </div>

    <div v-if="busy" class="thinking">
      <span class="spinner">✻</span> Agent 正在读取行情、交叉验证信号…
    </div>

    <div v-if="toolCalls.length" class="trace">
      <div v-for="(tc, i) in toolCalls" :key="i" class="trace-row">
        <span class="trace-idx">{{ i + 1 }}</span>
        <code class="trace-tool">${{ tc.action }}({{ JSON.stringify(tc.args) }})</code>
        <span class="trace-ok" :class="{ bad: !tc.ok }">{{ tc.ok ? '✓' : '✗' }}</span>
        <span class="trace-ms">{{ tc.latency_ms }}ms</span>
      </div>
    </div>

    <div v-if="answer" class="answer">
      <div class="answer-head">研判结论 <span v-if="tokenText" class="meta">{{ tokenText }}</span></div>
      <pre class="answer-body">{{ answer }}</pre>
    </div>

    <div v-if="error" class="error-box">{{ error }}</div>

    <p class="disclaimer">本研判仅供参考，不构成交易指令。工具全部只读，无任何下单能力。</p>
  </section>
</template>

<style scoped>
.advisor { padding: 20px; }
.advisor-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.advisor-head h2 { margin: 0 0 6px; }
.sub { color: var(--muted, #94a3b8); font-size: 13px; margin: 0; line-height: 1.6; }
.ghost-btn { background: transparent; border: 1px solid var(--border, #334155); color: var(--text, #e2e8f0); border-radius: 8px; padding: 7px 12px; cursor: pointer; font-size: 13px; }
.ghost-btn:hover { border-color: var(--accent, #19c37d); }
.tool-list { display: flex; flex-wrap: wrap; gap: 8px; margin: 14px 0; padding: 12px; background: rgba(148,163,184,.06); border-radius: 8px; }
.tool-chip { font-size: 12px; padding: 4px 9px; border-radius: 6px; background: rgba(148,163,184,.12); color: var(--text, #cbd5e1); }
.tool-chip .ro { color: var(--accent, #19c37d); margin-right: 3px; }
.examples { display: flex; flex-wrap: wrap; gap: 8px; margin: 14px 0 12px; }
.ex-chip { font-size: 12px; color: var(--muted, #94a3b8); background: transparent; border: 1px dashed var(--border, #334155); border-radius: 14px; padding: 5px 11px; cursor: pointer; }
.ex-chip:hover { color: var(--accent, #19c37d); border-color: var(--accent, #19c37d); }
.composer { display: flex; flex-wrap: wrap; gap: 10px; align-items: stretch; }
.symbol-input { width: 120px; background: rgba(148,163,184,.08); border: 1px solid var(--border, #334155); border-radius: 8px; color: var(--text, #e2e8f0); padding: 10px 12px; font-size: 14px; }
.goal-input { flex: 1 1 320px; resize: vertical; background: rgba(148,163,184,.08); border: 1px solid var(--border, #334155); border-radius: 8px; color: var(--text, #e2e8f0); padding: 10px 12px; font-size: 14px; line-height: 1.5; }
.symbol-input:focus, .goal-input:focus { outline: none; border-color: var(--accent, #19c37d); }
.run-btn { align-self: stretch; background: var(--accent, #19c37d); color: #05140d; border: none; border-radius: 8px; padding: 0 22px; font-weight: 650; cursor: pointer; white-space: nowrap; }
.run-btn:disabled { opacity: .5; cursor: not-allowed; }
.thinking { margin-top: 16px; color: var(--muted, #94a3b8); font-size: 13px; }
.spinner { color: var(--accent, #19c37d); display: inline-block; animation: spin 1.4s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.trace { margin-top: 16px; border: 1px solid var(--border, #334155); border-radius: 10px; overflow: hidden; }
.trace-row { display: flex; align-items: center; gap: 10px; padding: 8px 12px; font-size: 12px; border-bottom: 1px solid var(--border, #334155); }
.trace-row:last-child { border-bottom: none; }
.trace-idx { color: var(--muted, #64748b); width: 16px; }
.trace-tool { flex: 1; color: #fbbf24; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.trace-ok { color: var(--accent, #19c37d); font-weight: 700; }
.trace-ok.bad { color: #fda4af; }
.trace-ms { color: var(--muted, #64748b); width: 52px; text-align: right; }
.answer { margin-top: 18px; border: 1px solid var(--border, #334155); border-radius: 10px; overflow: hidden; }
.answer-head { padding: 10px 14px; font-weight: 650; font-size: 14px; background: rgba(25,195,125,.08); color: var(--accent, #19c37d); display: flex; justify-content: space-between; }
.answer-head .meta { font-weight: normal; color: var(--muted, #94a3b8); font-size: 12px; }
.answer-body { margin: 0; padding: 16px; white-space: pre-wrap; word-break: break-word; font-size: 13px; line-height: 1.8; color: var(--text, #e2e8f0); font-family: inherit; }
.error-box { margin-top: 16px; padding: 12px 14px; border-radius: 8px; background: rgba(253,164,175,.1); color: #fda4af; font-size: 13px; }
.disclaimer { margin: 16px 0 0; color: var(--muted, #64748b); font-size: 12px; }
</style>
