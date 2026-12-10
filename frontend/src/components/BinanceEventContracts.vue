<template>
  <section class="card events">
    <div class="header">
      <h2>10 分钟事件合约 · 模拟</h2>
      <button class="refresh-btn" :disabled="loadingOrders" @click="refresh()">{{ loadingOrders ? '刷新中…' : '刷新订单' }}</button>
    </div>
    <EventContractAccount :account="account" :error="accountError" />
    <p class="notice">新订单使用 Binance U本位永续合约公开成交价，与页面顶部选择的连接模式无关；历史现货模拟订单仍按原价格来源结算。</p>
    <p class="notice">模拟规则：持有 10 分钟；上涨或下跌判断正确盈利本金的 80%，错误亏损本金，平价退回本金。到期取对应市场到期后的第一笔聚合成交价；后端运行时自动结算，行情不可用时重试。实际产品规则可能不同。</p>
    <h3>十分钟模拟策略风控（UTC 自然日）</h3>
    <p class="notice">策略在 Binance「策略」菜单启动；当前模型未经校准，结果仅供模拟研究。到期订单未结算时停止新开仓；已开仓本金计入亏损预算。</p>
    <form v-if="risk" class="form" @submit.prevent="saveRisk">
      <label>BTC 每笔 <input v-model="riskDraft.btc_amount" type="number" min="0.01" step="0.01"></label>
      <label>ETH 每笔 <input v-model="riskDraft.eth_amount" type="number" min="0.01" step="0.01"></label>
      <label>每日止盈（USDT） <input v-model="riskDraft.daily_profit_limit" type="number" min="0.01" max="100000" step="0.01" placeholder="未启用"></label>
      <label>每日止损（USDT） <input v-model="riskDraft.daily_loss_limit" type="number" min="0.01" max="100000" step="0.01"></label>
      <label>连续亏损暂停 <input v-model.number="riskDraft.consecutive_losses" type="number" min="1" step="1"></label>
      <button type="submit" class="refresh-btn" :disabled="saveBusy || resumeBusy">{{ saveBusy ? '保存中…' : '仅保存配置' }}</button>
      <span>风控状态：{{ pauseLabels[risk.paused] ?? risk.paused ?? '未暂停' }}</span>
    </form>
    <p v-if="risk?.config" class="notice">当前生效配置：BTC 每笔 {{ risk.config.btc_amount }} U · ETH 每笔 {{ risk.config.eth_amount }} U · 每日止损 {{ risk.config.daily_loss_limit }} U · 每日止盈 {{ risk.config.daily_profit_limit ?? '未启用' }} U · 连亏暂停 {{ risk.config.consecutive_losses }} 笔</p>
    <div v-if="risk?.paused" class="resume-box">
      <b>恢复前确认：{{ pauseLabels[risk.paused] ?? risk.paused }}</b>
      <span>UTC 日盈亏 {{ risk.resume_preview?.daily_pnl ?? '—' }} U · 日止损 {{ risk.resume_preview?.daily_loss_limit ?? '—' }} U · 日止盈 {{ risk.resume_preview?.daily_profit_limit ?? '未启用' }} U · 到期待结算 {{ risk.resume_preview?.overdue_count ?? 0 }} 笔</span>
      <span v-if="risk.resume_preview?.blockers?.length" class="error-tip">当前阻塞：{{ risk.resume_preview.blockers.map(b => b.label).join('、') }}</span>
      <button type="button" class="refresh-btn" :disabled="saveBusy || resumeBusy" @click="resumeRisk">{{ resumeBusy ? '恢复中…' : '恢复策略' }}</button>
    </div>
    <p v-else-if="risk" class="notice">当前未暂停，无需恢复；保存配置不会触发恢复。</p>
    <div v-if="auditEvents.length" class="audit-box">
      <b>操作审计（最近 {{ auditEvents.length }} 条，UTC 时间按北京时间展示）</b>
      <ul>
        <li v-for="event in auditEvents" :key="event.id">
          {{ date(event.at_ms) }} · {{ event.action === 'configure' ? '保存配置' : '恢复策略' }} · {{ event.channel }} · {{ event.result }}{{ event.reason ? ' · ' + (pauseLabels[event.reason] ?? event.reason) : '' }}
        </li>
      </ul>
    </div>
    <p v-if="riskMessage" class="notice" role="status">{{ riskMessage }}</p>
    <div class="diagnosis-entry">
      <button type="button" class="refresh-btn" :disabled="diagLoading" @click="toggleDiagnosis">
        {{ diagOpen ? '收起诊断' : '为什么没下单' }}
      </button>
      <span>查看当前能否开仓、最近决策与依据</span>
    </div>
    <div v-if="diagOpen" class="diagnosis" role="region" aria-label="策略诊断">
      <p v-if="diagLoading" class="notice" role="status">正在读取诊断快照…</p>
      <p v-else-if="diagError" class="error-tip">{{ diagError }}<button type="button" class="link-btn" @click="loadDiagnosis">重试</button></p>
      <template v-else-if="diag">
        <div class="diag-block">
          <h4>当前状态 <small>采样 {{ diag.as_of_beijing }}（北京时间）</small></h4>
          <p class="diag-status" :class="statusTone(diag.current_status.code)">{{ diag.current_status.label }}
            <span v-for="r in diag.current_status.reasons" :key="r.code" class="diag-chip">{{ r.label }}</span>
          </p>
          <p v-if="pauseEvidenceOf(diag)" class="notice">触发时快照：日盈亏 {{ pauseEvidenceOf(diag).fields.daily_pnl }} U · 触发限额 {{ triggerLimitOf(pauseEvidenceOf(diag), pauseReasonCode(diag)) }} · {{ pauseEvidenceOf(diag).at_beijing }}；当前限额 {{ currentLimitOf(diag, pauseReasonCode(diag)) }}</p>
          <p class="notice">运行状态：{{ diag.process.running === false ? '已停止' : diag.process.running == null ? '无采样' : diag.process.identity_unknown ? '身份未知' : '运行中' }}
            · BTC {{ freshnessLabel(diag.process.freshness.BTCUSDT) }} / ETH {{ freshnessLabel(diag.process.freshness.ETHUSDT) }}
            · 最近有效决策 {{ diag.process.last_decided_beijing || '暂无' }}</p>
        </div>
        <div class="diag-block">
          <h4>BTC / ETH 最新决策</h4>
          <div class="diag-grid">
            <div v-for="sym in ['BTCUSDT', 'ETHUSDT']" :key="sym" class="diag-cell">
              <b>{{ sym }}</b>
              <template v-if="diag.latest_decisions[sym]">
                <span>{{ diag.latest_decisions[sym].direction === 'HOLD' ? '观望' : diag.latest_decisions[sym].direction === 'UP' ? '看涨' : '看跌' }}
                  · {{ resultLabel(diag.latest_decisions[sym].result) }}</span>
                <small>{{ diag.latest_decisions[sym].reason || '无拦截' }}</small>
                <small>{{ diag.latest_decisions[sym].decided_beijing }}</small>
                <small v-if="diag.latest_decisions[sym].probability">未校准分数 {{ diag.latest_decisions[sym].probability }} · 阈值 {{ diag.latest_decisions[sym].threshold_down }} / {{ diag.latest_decisions[sym].threshold_up }}</small>
                <button v-if="diag.latest_decisions[sym].contract_id" type="button" class="link-btn" @click="showOrder(diag.latest_decisions[sym].contract_id)">查看相关订单 #{{ diag.latest_decisions[sym].contract_id }}</button>
              </template>
              <span v-else class="empty-tip">暂无决策记录</span>
            </div>
          </div>
          <p v-if="diag.last_block" class="notice">最近一次拦截：{{ diag.last_block.symbol }} {{ diag.last_block.reason }}（{{ diag.last_block.decided_beijing }}）</p>
        </div>
        <div class="diag-block">
          <h4>最近 60 分钟 <small>{{ diag.window.from_beijing }} 至 {{ diag.window.to_beijing }} · 北京时间</small></h4>
          <div class="diag-grid">
            <div v-for="sym in ['BTCUSDT', 'ETHUSDT']" :key="sym" class="diag-cell">
              <b>{{ sym }}</b>
              <span>观望 {{ diag.window.symbols[sym].hold }} · 方向信号 {{ diag.window.symbols[sym].directional }} · 开仓 {{ diag.window.symbols[sym].opened }} · 拦截 {{ diag.window.symbols[sym].blocked }} · 失败 {{ diag.window.symbols[sym].failed_attempts }}</span>
              <small v-if="Object.keys(diag.window.symbols[sym].blocked_by_reason).length">
                {{ Object.entries(diag.window.symbols[sym].blocked_by_reason).map(([k, v]) => reasonLabels[k] + ' ' + v).join('、') }}
              </small>
            </div>
          </div>
          <p class="notice">数据覆盖 {{ coverageLabel(diag.window.coverage) }} · 未归属失败 {{ diag.window.unattributed_failed_attempts }} · 日盈亏限额按 UTC 自然日统计</p>
        </div>
        <div class="diag-block">
          <h4>依据 <small>点证据可跳到相关记录</small>
            <button type="button" class="link-btn" @click="evidenceFilter = evidenceFilter === 'error' ? 'all' : 'error'">
              {{ evidenceFilter === 'error' ? '显示全部' : '只看失败' }}
            </button>
          </h4>
          <ul class="evidence-list">
            <li v-for="e in visibleEvidence" :key="e.evidence_id">
              <span class="diag-chip">{{ e.kind }}</span> {{ e.at_beijing }} · {{ evidenceText(e, diag) }}
              <button v-if="e.target && e.target.type === 'order'" type="button" class="link-btn" @click="showOrder(e.target.contract_id)">查看订单</button>
              <button v-else-if="e.target && e.target.type === 'risk_section'" type="button" class="link-btn" @click="scrollRisk">查看风控</button>
            </li>
          </ul>
          <p v-if="diag.evidence.length > 20" class="notice">仅展示最近 20 条证据。</p>
        </div>
        <div class="diag-block">
          <button type="button" class="refresh-btn" :disabled="explainBusy" @click="runExplain">{{ explainBusy ? '解读中…（最长 45 秒）' : 'AI 解读' }}</button>
          <button type="button" class="link-btn" @click="loadDiagnosis">刷新诊断</button>
          <div v-if="explainError" class="error-tip">{{ explainError }}<span> 系统诊断仍可正常查看与核对。</span></div>
          <div v-else-if="explanation" class="explain-result">
            <p><b>发生了什么</b> {{ explanation.summary }}</p>
            <p v-if="!explanation.degraded"><b>依据是什么</b> {{ explanation.evidence_ids.join('、') || '无引用' }}</p>
            <p v-else class="notice">本轮无可引用证据，以上为系统结构化摘要。</p>
            <p><b>去哪里核对</b> {{ explanation.next_step }}</p>
          </div>
        </div>
      </template>
    </div>
    <p v-if="error" class="error-tip">{{ error }}</p>
    <div class="form">
      <label>标的 <select v-model="symbol" @change="refreshQuote"><option>BTCUSDT</option><option>ETHUSDT</option></select></label>
      <label>模拟金额（USDT）<input v-model.number="amount" type="number" min="0.01" max="100000" step="0.01"></label>
      <span>行情：{{ quoteLabel }}<b v-if="quote?.last_price"> {{ quote.last_price }}</b><small v-if="quote?.last_trade_at_ms">（成交 {{ date(quote.last_trade_at_ms) }}）</small><small v-if="quote?.failure_code"> · {{ quote.failure_code }}</small></span>
      <button class="refresh-btn" :disabled="busy" @click="open('UP')">模拟上涨</button>
      <button class="refresh-btn" :disabled="busy" @click="open('DOWN')">模拟下跌</button>
    </div>
  </section>

  <section class="card event-orders">
    <h2>事件合约订单</h2>
    <dl v-if="summary" class="order-metrics">
      <div><dt>累计下单</dt><dd>{{ summary.total }} 笔</dd></div>
      <div><dt>策略自动下单</dt><dd>{{ summary.strategy }} 笔</dd></div>
      <div><dt>手动下单</dt><dd>{{ summary.manual }} 笔</dd></div>
      <div><dt>已结算</dt><dd>{{ summary.wins + summary.losses + summary.ties }} 笔</dd><span>{{ summary.wins }} 盈 · {{ summary.losses }} 亏 · {{ summary.ties }} 平</span></div>
      <div><dt>待结算</dt><dd>{{ summary.pending }} 笔</dd></div>
    </dl>
    <div class="form order-filters">
      <label>来源
        <select v-model="filters.source" @change="refresh(1, true)">
          <option value="all">全部来源</option><option value="strategy">策略自动</option><option value="manual">手动</option>
        </select>
      </label>
      <label>标的
        <select v-model="filters.symbol" @change="refresh(1, true)">
          <option value="">全部标的</option><option>BTCUSDT</option><option>ETHUSDT</option>
        </select>
      </label>
      <label>状态
        <select v-model="filters.status" @change="refresh(1, true)">
          <option value="">全部状态</option>
          <option v-for="(label, value) in statuses" :key="value" :value="value">{{ label }}</option>
        </select>
      </label>
      <label>时间维度
        <select v-model="timeField" @change="refresh(1, true)">
          <option value="">不按时间</option><option value="opened">开仓时间</option><option value="settled">结算行情时间</option>
        </select>
      </label>
      <label><input type="checkbox" v-model="overdueOnly" @change="refresh(1, true)"> 仅到期待结算</label>
      <span class="empty-tip">筛选时间为 UTC 毫秒，展示为北京时间{{ drilldownWindowText ? ' · ' + drilldownWindowText : '' }}</span>
    </div>
    <p v-if="overdueOnly" class="notice">待结算列表刷新时刻 {{ overdueRefreshedAt ? date(overdueRefreshedAt) : '读取中' }}（北京时间）；本金仍占用，后端按订单退避重试。</p>
    <p v-if="settlementErrors.length" class="error-tip">{{ settlementErrors.length }} 笔到期记录暂未获取结算行情，系统将重试。</p>
    <div v-if="orderFocus" class="order-locate">
      <b>已定位订单 #{{ orderFocus.id }} <small>{{ orderFocus.strategy_id ? '策略自动' : '手动' }}</small></b>
      <button type="button" class="link-btn" @click="orderFocus = null">关闭定位</button>
      <span>{{ orderFocus.symbol }} · {{ orderFocus.direction === 'UP' ? '看涨' : '看跌' }} · 本金 {{ money(orderFocus.amount) }} U · 状态 {{ statuses[orderFocus.status] ?? orderFocus.status }}</span>
      <span>开仓 {{ date(orderFocus.opened_at) }} · 到期 {{ date(orderFocus.expires_at) }} · 结算 {{ date(orderFocus.settlement_at) }} · 净盈亏 <b :class="tone(orderFocus.profit)">{{ money(orderFocus.profit, true) }} U</b></span>
      <span>开仓价 {{ orderFocus.entry_price }} · 结算价 {{ orderFocus.settlement_price ?? '—' }}</span>
      <span v-if="orderFocus.failure_count">结算失败：{{ orderFocus.failure_code }} · 连续 {{ orderFocus.failure_count }} 次 · 最近尝试 {{ date(orderFocus.last_attempt_at_ms) }} · 下次计划 {{ date(orderFocus.next_attempt_at_ms) }}</span>
    </div>
    <div v-if="contracts.length" class="table-wrap">
      <table class="ui-table">
        <thead>
          <tr>
            <th scope="col">编号 / 来源</th><th scope="col">标的 / 方向</th><th scope="col">本金（USDT）</th>
            <th scope="col">下单时间</th><th scope="col">到期时间</th><th scope="col">结算行情时间</th>
            <th scope="col">开仓价</th><th scope="col">结算价</th><th scope="col">状态</th><th scope="col">净盈亏（USDT）</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in contracts" :key="item.id" :class="{ 'order-focus': orderFocus?.id === item.id }">
            <td>#{{ item.id }}<small>{{ item.strategy_id ? '策略自动' : '手动' }}</small></td>
            <td>{{ item.symbol }}<small>{{ item.direction === 'UP' ? '看涨' : '看跌' }}</small></td>
            <td>{{ money(item.amount) }}<small>赢单收益率 {{ percent.format(item.payout_rate) }}</small></td>
            <td>{{ date(item.opened_at) }}</td>
            <td>{{ date(item.expires_at) }}</td>
            <td>{{ date(item.settlement_at) }}<small v-if="item.settled_recorded_at">入账 {{ date(item.settled_recorded_at) }}</small></td>
            <td>{{ item.entry_price }}<small>{{ priceSources[item.price_source] ?? '—' }}</small></td>
            <td>{{ item.settlement_price ?? '—' }}</td>
            <td>{{ item.status === 'open' && item.expires_at <= serverTime ? '到期待结算' : statuses[item.status] ?? item.status }}
              <small v-if="item.failure_count">重试 {{ item.failure_count }} · 下次 {{ date(item.next_attempt_at_ms) }}</small>
            </td>
            <td :class="tone(item.profit)">{{ money(item.profit, true) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="loadingOrders" class="empty-tip" role="status">正在读取订单…</p>
    <p v-else-if="!accountError" class="empty-tip">没有符合条件的模拟订单。</p>
    <div v-if="pagination?.matches" class="pagination">
      <span>筛选结果 {{ pagination.matches }} 笔 · 第 {{ pagination.page }} / {{ pagination.pages }} 页</span>
      <button class="refresh-btn" :disabled="loadingOrders || pagination.page === 1" @click="refresh(pagination.page - 1)">上一页</button>
      <button class="refresh-btn" :disabled="loadingOrders || pagination.page === pagination.pages" @click="refresh(pagination.page + 1)">下一页</button>
    </div>
  </section>

  <section v-if="decisionPanelOpen" class="card decision-panel">
    <div class="header">
      <h2>决策明细 <small>与运营卡同口径（UTC 日起点至采样时刻）</small></h2>
      <button type="button" class="refresh-btn" @click="decisionPanelOpen = false">关闭</button>
    </div>
    <p class="notice">{{ decisionWindowText }}</p>
    <div class="form order-filters">
      <label>标的
        <select v-model="decisionFilters.symbol" @change="loadDecisions(1, true)">
          <option value="">全部</option><option>BTCUSDT</option><option>ETHUSDT</option>
        </select>
      </label>
      <label>结果
        <select v-model="decisionFilters.result" @change="loadDecisions(1, true)">
          <option value="">全部</option><option value="hold">观望</option><option value="opened">已开仓</option>
          <option value="blocked">拦截</option><option value="directional">方向信号</option>
        </select>
      </label>
      <button type="button" class="refresh-btn" :disabled="decisionLoading" @click="loadDecisions(1, true)">查询</button>
    </div>
    <p v-if="decisionError" class="error-tip">{{ decisionError }}</p>
    <div v-if="decisions.length" class="table-wrap">
      <table class="ui-table">
        <thead><tr><th scope="col">决策时间</th><th scope="col">标的</th><th scope="col">方向</th><th scope="col">结果</th><th scope="col">原因</th><th scope="col">关联订单</th></tr></thead>
        <tbody>
          <tr v-for="row in decisions" :key="row.id">
            <td>{{ date(row.decided_at_ms) }}</td><td>{{ row.symbol }}</td>
            <td>{{ row.direction === 'HOLD' ? '观望' : row.direction === 'UP' ? '看涨' : '看跌' }}</td>
            <td>{{ resultLabels[row.result] ?? row.result }}</td><td>{{ row.reason || '—' }}</td>
            <td><button v-if="row.contract_id" type="button" class="link-btn" @click="showOrder(row.contract_id)">#{{ row.contract_id }}</button><span v-else>—</span></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else-if="decisionLoading" class="empty-tip" role="status">正在读取决策…</p>
    <p v-else class="empty-tip">没有符合条件的决策记录。</p>
    <div v-if="decisionPagination?.matches" class="pagination">
      <span>筛选结果 {{ decisionPagination.matches }} 笔 · 第 {{ decisionPagination.page }} / {{ decisionPagination.pages }} 页</span>
      <button class="refresh-btn" :disabled="decisionLoading || decisionPagination.page === 1" @click="loadDecisions(decisionPagination.page - 1)">上一页</button>
      <button class="refresh-btn" :disabled="decisionLoading || decisionPagination.page === decisionPagination.pages" @click="loadDecisions(decisionPagination.page + 1)">下一页</button>
    </div>
  </section>
</template>
<script setup>
import axios from 'axios'
import { computed, onMounted, onBeforeUnmount, reactive, ref, watch } from 'vue'
import EventContractAccount from './EventContractAccount.vue'
import { date, money, tone } from '../composables/useBinanceDemoPerformance'
const props = defineProps({
  drilldown: { type: Object, default: null },
})
const api = axios.create({ baseURL: '/api/binance/event-contracts', timeout: 20000 })
const symbol = ref('BTCUSDT'), amount = ref(10), quote = ref(null), contracts = ref([]), settlementErrors = ref([]), error = ref(''), busy = ref(false)
const quoteLabel = computed(() => ({
  fresh: '行情新鲜', stale: '报价待更新', unavailable: '行情不可用', unknown: '尚未采集',
}[quote.value?.status] ?? '读取中'))
const account = ref(null), accountError = ref('')
const summary = ref(null), pagination = ref(null), serverTime = ref(0), loadingOrders = ref(false)
const filters = reactive({ source: 'all', symbol: '', status: '' })
const timeField = ref('')
const fromMs = ref(null)
const toMs = ref(null)
const overdueOnly = ref(false)
const overdueRefreshedAt = ref(0)
const statuses = { open: '待结算', win: '盈利', loss: '亏损', tie: '平价' }
const priceSources = { spot: '现货行情', usdm_futures: 'U 本位永续行情' }
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent' })
const risk = ref(null)
const riskDraft = ref(null)
const riskBusy = ref(false)
const saveBusy = ref(false)
const resumeBusy = ref(false)
const riskMessage = ref('')
const auditEvents = ref([])
const decisions = ref([])
const decisionPagination = ref(null)
const decisionLoading = ref(false)
const decisionError = ref('')
const decisionPanelOpen = ref(false)
const decisionFilters = reactive({ symbol: '', result: '' })
const decisionWindow = reactive({ from_ms: null, to_ms: null })
const decisionWindowText = computed(() => decisionWindow.from_ms == null
  ? '未指定窗口'
  : `${date(decisionWindow.from_ms)} 至 ${date(decisionWindow.to_ms)}（北京时间）`)
const drilldownWindowText = computed(() => fromMs.value == null
  ? ''
  : `${date(fromMs.value)} 至 ${date(toMs.value)}`)
const pauseLabels = {
  daily_profit_limit: '已达每日止盈',
  daily_loss_limit: '已达每日止损',
  consecutive_losses: '连续亏损暂停',
  settlement_pending: '存在到期未结算订单',
}
const reasonLabels = { ...pauseLabels, daily_risk_budget: '当日风险预算不足', open_position: '已有持仓', insufficient_balance: '余额不足', duplicate_signal: '重复信号', duplicate_decision: '该 K 线已决策' }
const resultLabels = { hold: '观望', opened: '已开仓', blocked: '被拦截' }
let riskRevision = 0

// ── 诊断面板 ──────────────────────────────────────────────
const diagOpen = ref(false)
const diagLoading = ref(false)
const diagError = ref('')
const diag = ref(null)
const explainBusy = ref(false)
const explainError = ref('')
const explanation = ref(null)
const orderFocus = ref(null)
const evidenceFilter = ref('all')
const visibleEvidence = computed(() => {
  const list = (diag.value?.evidence || []).filter((e) => evidenceFilter.value !== 'error' || e.kind === 'error')
  return list.slice(0, 20)
})
function resultLabel(v) { return resultLabels[v] ?? v }
function statusTone(code) { return ['ready', 'no_decisions'].includes(code) ? 'gain' : 'loss' }
function freshnessLabel(v) { return { fresh: '新鲜', stale: '待更新', missing: '无记录' }[v] ?? v ?? '未知' }
function coverageLabel(c) {
  if (!c) return '未知'
  const label = { complete: '完整', partial: '部分', none: '无记录' }[c.status] ?? c.status
  const spans = (c.intervals || []).map(i => `${i.from_beijing || i.from_ms} 至 ${i.to_beijing || i.to_ms}`).join('；')
  const gaps = (c.gaps || []).map(g => `缺口 ${g.from_beijing || g.from_ms} 至 ${g.to_beijing || g.to_ms}`).join('；')
  const parts = [spans ? `${label}（${spans}）` : label]
  if (gaps) parts.push(gaps)
  return parts.join(' · ')
}
const PAUSE_CODES = ['daily_profit_limit', 'daily_loss_limit', 'consecutive_losses']
function pauseReasonCode(d) {
  return (d?.current_status?.reasons || []).find((r) => PAUSE_CODES.includes(r.code))?.code || null
}
function pauseEvidenceOf(d) {
  // 只认当前原因引用的证据 ID，避免按原因码在全量证据里命中历史暂停的旧快照。
  const reason = (d?.current_status?.reasons || []).find((r) => PAUSE_CODES.includes(r.code))
  const riskEid = (reason?.evidence_ids || []).find((id) => id.startsWith('risk:'))
  if (!riskEid) return null
  return (d.evidence || []).find((e) => e.evidence_id === riskEid) || null
}
function limitField(code) {
  if (code === 'daily_profit_limit') return 'daily_profit_limit'
  if (code === 'daily_loss_limit') return 'daily_loss_limit'
  if (code === 'consecutive_losses') return 'consecutive_losses'
  return null
}
function limitText(obj, code) {
  const field = limitField(code)
  if (!field || !obj || obj[field] == null || obj[field] === '') return '—'
  return obj[field] + (code === 'consecutive_losses' ? ' 笔' : ' U')
}
function triggerLimitOf(e, code) { return limitText(e?.fields?.config, code) }
function currentLimitOf(d, code) { return limitText(d?.current_status, code) }
function evidenceText(e, d) {
  const f = e.fields || {}
  if (e.kind === 'decision') return `${f.symbol} ${f.direction} ${f.result} · ${reasonLabels[f.reason_code] || '无拦截'}`
  if (e.kind === 'risk') {
    // 每条证据按自己的原因码取对应限额，不再固定优先止损字段。
    const code = f.reason_code
    const hit = f.action === 'pause' ? triggerLimitOf(e, code) : '—'
    const now = currentLimitOf(d, code)
    return `${f.action === 'pause' ? '暂停' : f.action === 'resume' ? '恢复' : '恢复受阻'} · ${reasonLabels[code] || '无原因'} · 快照 ${f.daily_pnl ?? '—'} U · 触发限额 ${hit} · 当前限额 ${now}`
  }
  if (e.kind === 'order') return `${f.symbol} ${f.status} · 投入 ${f.amount} U · 盈亏 ${f.profit ?? '待结算'} U`
  if (e.kind === 'error') return `${f.stage}失败 · ${f.error_class}`
  return e.evidence_id
}
function scrollRisk() {
  const el = document.querySelector('.events .form')
  el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
async function toggleDiagnosis() {
  diagOpen.value = !diagOpen.value
  // 每次打开都重新取快照：关闭期间的决策、恢复和采集状态都可能已变化。
  if (diagOpen.value) await loadDiagnosis()
}
async function loadDiagnosis() {
  diagLoading.value = true
  diagError.value = ''
  explanation.value = null
  explainError.value = ''
  try {
    const { data } = await api.get('/diagnosis', { timeout: 30000 })
    diag.value = data
  } catch (e) {
    if (e.response?.status === 401) {
      // 会话失效：旧快照与解读都基于旧身份，整块清理并提示重新登录。
      diag.value = null
      explanation.value = null
      explainError.value = ''
      diagError.value = '登录状态已失效，请重新登录后再查看诊断与解读。'
      return
    }
    diagError.value = e.response?.data?.detail || e.message
  } finally {
    diagLoading.value = false
  }
}
async function runExplain() {
  if (!diag.value || explainBusy.value) return
  const sid = diag.value.snapshot_id
  explainBusy.value = true
  explainError.value = ''
  explanation.value = null
  try {
    const { data } = await api.post('/diagnosis/explain', { snapshot_id: sid }, { timeout: 45000 })
    // §4：提交快照、响应快照与当前快照三者一致才展示；模型回带旧 ID 也不能覆盖当前解读。
    if (diagOpen.value && diag.value?.snapshot_id === sid && data?.snapshot_id === sid) {
      explanation.value = data
    }
  } catch (e) {
    if (e.response?.status === 401) {
      // 会话失效：诊断和解读都基于旧身份，整块清理并提示重新登录。
      diag.value = null
      explanation.value = null
      explainError.value = ''
      diagError.value = '登录状态已失效，请重新登录后再查看诊断与解读。'
      return
    }
    if (diag.value?.snapshot_id === sid) {
      explainError.value = e.response?.data?.detail || (e.code === 'ECONNABORTED' ? 'AI 解读超过 45 秒，已停止等待，可重试' : e.message)
    }
  } finally {
    explainBusy.value = false
  }
}
async function showOrder(id) {
  // 按 ID 直接取完整明细，不受当前分页和筛选影响；用临时条目置顶显示。
  try {
    const { data } = await api.get(`/contract/${id}`)
    orderFocus.value = data
    error.value = ''
    if (!contracts.value.some((c) => c.id === data.id)) contracts.value = [data, ...contracts.value]
    document.querySelector('.event-orders')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (e) {
    error.value = e.response?.data?.detail || e.message
  }
}

async function loadRisk() {
  if (riskBusy.value) return
  const revision = riskRevision
  try {
    const { data } = await api.get('/strategy-risk')
    if (revision !== riskRevision) return
    if (risk.value?.paused !== data.paused) riskMessage.value = ''
    risk.value = data
    if (!riskDraft.value) riskDraft.value = { ...data.config }
  } catch (e) {
    if (revision === riskRevision) error.value = e.response?.data?.detail || e.message
  }
}

async function saveRisk() {
  const limit = riskDraft.value.daily_profit_limit
  const config = { ...riskDraft.value, daily_profit_limit: limit === '' ? null : limit }
  // 新流程：只保存配置，不传 resume，也不改变暂停状态。
  await updateRisk(() => api.put('/strategy-risk', config), 'save')
}

async function resumeRisk() {
  const preview = risk.value?.resume_preview || {}
  const lines = [
    `当前暂停：${pauseLabels[risk.value?.paused] ?? risk.value?.paused ?? '未知'}`,
    `UTC 日盈亏：${preview.daily_pnl ?? '—'} U，日止损 ${preview.daily_loss_limit ?? '—'} U，日止盈 ${preview.daily_profit_limit ?? '未启用'} U`,
    `到期待结算：${preview.overdue_count ?? 0} 笔`,
  ]
  if (preview.blockers?.length) lines.push(`当前阻塞：${preview.blockers.map((b) => b.label).join('、')}`)
  lines.push('确认恢复？后端会重新复核，仍有阻塞时保持暂停。')
  if (!window.confirm(lines.join('\n'))) return
  await updateRisk(() => api.post('/strategy-risk/resume'), 'resume')
}

async function updateRisk(send, kind) {
  const busy = kind === 'save' ? saveBusy : resumeBusy
  if (riskBusy.value || busy.value) return
  busy.value = true
  riskBusy.value = true
  riskRevision += 1
  riskMessage.value = ''
  error.value = ''
  try {
    const { data } = await send()
    risk.value = data
    if (kind === 'save') {
      riskDraft.value = { ...data.config }
      riskMessage.value = '配置已保存，原暂停状态保持不变；需要恢复请点“恢复策略”。'
    } else {
      const blocked = data.resume_blocked && (pauseLabels[data.resume_blocked] ?? data.resume_blocked)
      riskMessage.value = blocked ? `未恢复：${blocked}。请处理阻塞后重试。`
        : (data.paused ? `仍在暂停：${pauseLabels[data.paused] ?? data.paused}。`
          : '策略已恢复，下一次符合条件的信号可开仓。')
    }
    if (!data.resume_blocked) {
      if (diagOpen.value) loadDiagnosis()
      window.dispatchEvent(new Event('event-operations-refreshed'))
    }
  } catch (e) {
    const detail = e.response?.data?.detail
    error.value = Array.isArray(detail) ? '请检查风控金额，限额须大于 0 且最多两位小数。' : detail || e.message
    if (kind === 'resume' && e.response?.status === 409) {
      riskMessage.value = `恢复被拒绝：${detail || '存在阻塞'}`
    }
  } finally {
    busy.value = false
    riskBusy.value = false
    loadAudit()
  }
}

async function loadAudit() {
  try {
    const { data } = await api.get('/risk-audit', { params: { page_size: 5 } })
    auditEvents.value = data.events || []
  } catch {
    // 审计是辅助信息，主流程不受影响。
  }
}

async function loadDecisions(page = 1, clear = false) {
  if (decisionWindow.from_ms == null) return
  if (clear) {
    decisions.value = []
    decisionPagination.value = null
  }
  decisionLoading.value = true
  decisionError.value = ''
  try {
    const { data } = await api.get('/decisions', {
      params: {
        symbol: decisionFilters.symbol || undefined, result: decisionFilters.result || undefined,
        from_ms: decisionWindow.from_ms, to_ms: decisionWindow.to_ms, page, page_size: 10,
      },
    })
    decisions.value = data.decisions
    decisionPagination.value = data.pagination
  } catch (e) {
    decisionError.value = e.response?.data?.detail || e.message
  } finally {
    decisionLoading.value = false
  }
}

function scrollToEvidence() {
  if (!diagOpen.value) return
  document.querySelector('.diagnosis .evidence-list')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

watch(() => props.drilldown, (payload) => {
  if (!payload) return
  if (payload.kind === 'decisions') {
    decisionWindow.from_ms = payload.from_ms ?? null
    decisionWindow.to_ms = payload.to_ms ?? null
    decisionFilters.symbol = payload.symbol || ''
    decisionFilters.result = payload.result || ''
    decisionPanelOpen.value = true
    loadDecisions(1, true)
  } else if (payload.kind === 'orders') {
    // 总览策略结算卡带 source=strategy；订单页自己的来源筛选仍可手动改回全部/手动。
    filters.source = payload.source || 'all'
    filters.symbol = payload.symbol || ''
    filters.status = ''
    timeField.value = payload.overdue_only ? '' : (payload.time_field || '')
    fromMs.value = payload.from_ms ?? null
    toMs.value = payload.to_ms ?? null
    overdueOnly.value = !!payload.overdue_only
    refresh(1, true)
  } else if (payload.kind === 'diagnosis') {
    diagOpen.value = true
    evidenceFilter.value = payload.evidence === 'error' ? 'error' : 'all'
    loadDiagnosis().then(scrollToEvidence)
  } else if (payload.kind === 'account') {
    document.querySelector('.events')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}, { immediate: true })
async function refreshQuote() { quote.value = null; try { const { data } = await api.get('/quote', { params: { symbol: symbol.value } }); quote.value = data } catch (e) { error.value = e.response?.data?.detail || e.message } }
let orderRequest
async function refresh(page = pagination.value?.page ?? 1, clearPage = false) {
  orderRequest?.abort()
  const request = new AbortController()
  orderRequest = request
  loadingOrders.value = true
  if (clearPage) {
    contracts.value = []
    pagination.value = null
  }
  try {
    const { data } = await api.get('', {
      signal: request.signal,
      params: {
        page, page_size: 15, source: filters.source, symbol: filters.symbol || undefined,
        status: filters.status || undefined, time_field: timeField.value || undefined,
        from_ms: fromMs.value ?? undefined, to_ms: toMs.value ?? undefined,
        overdue_only: overdueOnly.value,
      },
    })
    if (orderRequest !== request) return
    if (overdueOnly.value) overdueRefreshedAt.value = data.server_time
    contracts.value = data.contracts
    settlementErrors.value = data.settlement_errors
    account.value = data.account
    summary.value = data.summary
    pagination.value = data.pagination
    serverTime.value = data.server_time
    accountError.value = ''
  } catch (exception) {
    if (orderRequest === request && !axios.isCancel(exception)) accountError.value = '事件合约余额和订单加载失败，请刷新重试'
  } finally {
    if (orderRequest === request) loadingOrders.value = false
  }
}
async function open(direction) { busy.value = true; error.value = ''; try { await api.post('', { symbol: symbol.value, direction, amount: amount.value }); await refresh(); await refreshQuote() } catch (e) { error.value = e.response?.data?.detail || e.message } finally { busy.value = false } }
let timer
onMounted(() => {
  refresh()
  refreshQuote()
  loadRisk()
  loadAudit()
  timer = setInterval(() => {
    if (!loadingOrders.value) refresh()
    refreshQuote()
    loadRisk()
  }, 15_000)
})
onBeforeUnmount(() => {
  orderRequest?.abort()
  clearInterval(timer)
})
</script>
<style scoped>
.header, .form, .pagination { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
.header { justify-content: space-between; }
.notice { color: #b5c5dc; line-height: 1.6; }
label { display: flex; gap: 8px; align-items: center; }
input, select { padding: 8px; border-radius: 5px; }
.order-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(125px, 1fr)); gap: 12px; margin: 0 0 16px; }
.order-metrics > div { padding: 12px 14px; background: #0b1424; border: 1px solid #25354b; border-radius: 8px; }
.order-metrics dt, .order-metrics span, .ui-table small, .pagination { color: #94a3b8; font-size: 12px; }
.order-metrics dd { margin: 5px 0 0; font-size: 20px; font-weight: 650; }
.order-filters .empty-tip { margin: 0; }
.table-wrap { overflow-x: auto; margin-top: 16px; }
.ui-table th, .ui-table td { white-space: nowrap; }
.ui-table small { display: block; margin-top: 3px; }
.pagination { justify-content: flex-end; margin-top: 12px; }
.gain { color: #5ee1a1; }
.loss { color: #fda4af; }
.diagnosis-entry { display: flex; align-items: center; gap: 12px; margin: 10px 0; flex-wrap: wrap; }
.diagnosis-entry span { color: #94a3b8; font-size: 12px; }
.diagnosis { margin-top: 12px; padding: 14px; border: 1px solid #25354b; border-radius: 8px; background: #0b1424; }
.diag-block { padding: 10px 0; border-bottom: 1px solid #1c2b40; }
.diag-block:last-child { border-bottom: 0; }
.diag-block h4 { margin: 0 0 8px; font-size: 14px; }
.diag-block h4 small { color: #94a3b8; font-weight: 400; margin-left: 8px; }
.diag-status { font-size: 16px; font-weight: 600; margin: 4px 0; }
.diag-chip { display: inline-block; padding: 2px 8px; margin: 0 4px 4px 0; border: 1px solid #38506e; border-radius: 12px; font-size: 12px; color: #b5c5dc; }
.diag-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.diag-cell { display: flex; flex-direction: column; gap: 3px; padding: 10px; border: 1px solid #25354b; border-radius: 6px; font-size: 13px; }
.diag-cell small { color: #94a3b8; }
.evidence-list { margin: 0; padding-left: 18px; font-size: 13px; line-height: 1.9; }
.link-btn { background: none; border: 0; color: #7cb7ff; cursor: pointer; padding: 0 4px; font-size: 12px; }
.link-btn:disabled { color: #64748b; cursor: default; }
.explain-result { margin-top: 10px; padding: 10px; border-left: 3px solid #5ee1a1; background: #111d30; line-height: 1.7; font-size: 13px; }
.explain-result b { color: #b5c5dc; }
.order-focus { outline: 2px solid #7cb7ff; outline-offset: -2px; }
.order-locate { display: flex; flex-direction: column; gap: 4px; margin: 12px 0; padding: 10px 14px; border: 1px solid #38506e; border-radius: 8px; background: #111d30; font-size: 13px; }
.order-locate small { color: #94a3b8; }
.resume-box, .audit-box { display: flex; flex-direction: column; gap: 6px; margin: 10px 0; padding: 12px 14px; border: 1px solid #38506e; border-radius: 8px; background: #111d30; font-size: 13px; }
.audit-box ul { margin: 0; padding-left: 18px; color: #b5c5dc; line-height: 1.7; }
.decision-panel { margin-top: 18px; }
.decision-panel h4 small, .decision-panel h2 small { color: #94a3b8; font-weight: 400; }
@media (max-width: 640px) {
  .diagnosis-entry, .diag-grid { flex-direction: column; align-items: flex-start; }
  .diag-grid { grid-template-columns: 1fr; }
}
</style>
