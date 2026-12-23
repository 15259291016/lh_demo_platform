<template>
  <div class="exness-panel">

    <!-- ══ 黄金策略控制面板 ══ -->
    <section class="card" v-if="section === 'strategy'">
      <div class="card-header">
        <h2>黄金策略控制</h2>
        <button class="refresh-btn" @click="exness.loadStrategies">刷新状态</button>
      </div>
      <p v-if="exness.strategiesError" class="error-tip">{{ exness.strategiesError }}</p>
      <table>
        <thead><tr><th>策略</th><th>状态</th><th>PID</th><th>连接/数据</th><th>操作</th><th>日志</th></tr></thead>
        <tbody>
          <tr v-for="(s, name) in nonBtcStrategies" :key="name">
            <td>{{ strategyLabel(name) }}<span class="name-sub">{{ name }}</span></td>
            <td :class="s.running ? 'up' : 'down'">
              {{ s.running ? '运行中' : '已停止' }}
              <div v-if="!s.running && strategyStopInfo(name)?.requires_action" class="protect-warn">
                仍有 {{ strategyStopInfo(name).open_positions }} 笔持仓未处理
              </div>
            </td>
            <td>{{ s.pid || '-' }}</td>
            <td class="conn-cell">
              <div class="conn-line">
                <ConnectionStatusBadge :state="runtimeOf(name).connection" :reason="runtimeOf(name).reason" />
                <!-- 当日锁与连接异常是两个独立维度：并列展示，绝不用 v-if/else 互相覆盖 -->
                <span v-if="runtimeOf(name).daily_lock.locked" class="lock-badge"
                      :title="lockTitle(runtimeOf(name).daily_lock)">当日锁定</span>
              </div>
              <div class="conn-sub">
                <span :class="{ 'data-stale': isDataStale(runtimeOf(name)) }">{{ dataText(runtimeOf(name)) }}</span>
                <span v-if="runtimeOf(name).heartbeat_at" class="hb-time">
                  心跳 {{ fmtTime(runtimeOf(name).heartbeat_at) }}
                </span>
              </div>
              <div v-if="runtimeOf(name).reason" class="conn-reason">{{ runtimeOf(name).reason }}</div>
              <div v-if="Number(runtimeOf(name).positions_unprotected) > 0" class="protect-warn">
                保护可能失效：持仓无服务器端 SL/TP，策略侧保护可能无法执行（{{ runtimeOf(name).positions_unprotected }} 笔）
              </div>
            </td>
            <td style="display:flex;gap:8px">
              <button class="refresh-btn"
                      @click="exness.startStrategy(name)"
                      :disabled="exness.strategyActionLoading === `start:${name}` || s.running">
                启动
              </button>
              <button class="refresh-btn"
                      @click="exness.stopStrategy(name)"
                      :disabled="exness.strategyActionLoading === `stop:${name}` || !s.running">
                停止
              </button>
            </td>
            <td>
              <button class="refresh-btn" @click="openStrategyLogs(name)">查看日志</button>
            </td>
          </tr>
          <tr v-if="!Object.keys(nonBtcStrategies || {}).length && !exness.strategiesError">
            <td colspan="6" style="text-align:center;color:#94a3b8">暂无策略状态</td>
          </tr>
        </tbody>
      </table>
    </section>

    <!-- ══ 系统健康：API 可用性与 MT5 连接分别展示 ══ -->
    <section class="card" v-if="section === 'strategy'">
      <div class="card-header">
        <h2>连接与健康状态</h2>
        <button class="refresh-btn" @click="exness.loadHealth">刷新</button>
      </div>
      <div class="health-strip">
        <div class="health-item">
          <span class="health-key">API 服务</span>
          <ConnectionStatusBadge :state="apiLevel" :reason="exness.apiHealth?.reason || ''" />
        </div>
        <div class="health-item">
          <span class="health-key">MT5 终端</span>
          <ConnectionStatusBadge :state="mt5Level" :reason="exness.mt5Health?.reason || ''" />
        </div>
        <div class="health-item" v-if="marketProbe">
          <span class="health-key">关键行情(K线)</span>
          <ConnectionStatusBadge :state="marketProbe.readable ? 'connected' : 'degraded'"
                                 :reason="marketProbe.reason || ''" />
        </div>
        <div class="health-item" v-if="exness.mt5Health?.account_login_masked">
          <span class="health-key">核验账户</span>
          <b class="mono">{{ exness.mt5Health.account_login_masked }}</b>
        </div>
        <div class="health-item" v-if="exness.mt5Health?.server">
          <span class="health-key">服务器</span>
          <b>{{ exness.mt5Health.server }}</b>
        </div>
        <div class="health-item" v-if="exness.mt5Health?.checked_at">
          <span class="health-key">探测时间</span>
          <b class="mono">{{ fmtTime(exness.mt5Health.checked_at) }}</b>
        </div>
      </div>
      <p v-if="mt5Notice" class="health-note">{{ mt5Notice }}</p>
    </section>

    <section class="card" v-if="section === 'strategy' && strategyLogsVisible && Object.keys(exness.strategyLogs || {}).length">
      <div class="card-header">
        <h2>策略日志</h2>
        <button class="refresh-btn" @click="closeStrategyLogs">折叠</button>
      </div>
      <div v-for="(txt, name) in exness.strategyLogs" :key="`log-${name}`" style="margin-bottom:10px">
        <div style="font-size:12px;color:#94a3b8;margin-bottom:6px">{{ name }}</div>
        <pre class="strategy-log-box">{{ txt }}</pre>
      </div>
    </section>

    <!-- ══ 账户级总亏损熔断（最高优先级） ══ -->
    <AccountRiskPanel v-if="section === 'risk'" />

    <!-- ══ 单日止盈止损 ══ -->
    <DailyRiskPanel v-if="section === 'risk'" />

    <!-- ══ 单笔止损止盈 ══ -->
    <TradeSlTpPanel v-if="section === 'risk'" />

    <!-- ══ 手数设置（自动 / 自定义） ══ -->
    <LotModePanel v-if="section === 'risk'" />

    <!-- ══ 策略注册与版本管理 ══ -->
    <StrategyRegistryPanel v-if="section === 'strategy'" />
    <GoldTrendPullbackConfig v-if="section === 'strategy'" />

    <!-- ══ 严格唐奇安策略配置 ══ -->
    <DonchianPanel v-if="section === 'strategy'" />

    <!-- ══ 策略盈亏统计 ══ -->
    <StrategyStats v-if="section === 'strategy'" />

    <div v-show="section === 'market'">
    <section class="card">
      <div class="card-header">
        <h2>Exness 热门品种</h2>
      </div>
      <div class="popular-symbols">
        <button
          v-for="s in exnessPopularSymbols"
          :key="s"
          class="symbol-chip"
          :class="{ active: exness.klinesSymbol === s }"
          @click="selectExnessSymbol(s)"
        >
          {{ s }}
        </button>
      </div>
    </section>
    </div>

    <!-- ══ 今日概览摘要 ══ -->
    <OverviewSummary v-if="section === 'overview'" />

    <!-- ══ 网格策略监控面板 ══ -->
    <!-- ══ 网格策略监控面板 ══ -->
    <section class="card grid-monitor" v-if="section === 'overview'">
      <div class="card-header">
        <h2>⚡ 顺势网格策略监控</h2>
        <div style="display:flex;gap:8px;align-items:center">
          <span class="updated-at">更新: {{ gridView.updated_at ? fmtTime(gridView.updated_at) : '--:--:--' }}</span>
          <button class="refresh-btn" @click="exness.loadGridStatus">刷新</button>
          <button class="refresh-btn" @click="gridCollapsed = !gridCollapsed">{{ gridCollapsed ? '展开' : '折叠' }}</button>
        </div>
      </div>
      <p v-if="exness.gridError" class="error-tip">{{ exness.gridError }}</p>

      <!-- 折叠条：结构常驻，仅用 v-show 切换，避免数据变化时整块挂载/卸载 -->
      <div v-show="gridCollapsed" class="grid-strip">
        <span class="strip-item">现价 <b class="mono">{{ gridView.current_price }}</b></span>
        <span class="strip-item">浮动 <b class="mono" :class="gridView.floating_pnl > 0 ? 'up' : gridView.floating_pnl < 0 ? 'down' : ''">{{ fmtPnl(gridView.floating_pnl) }}</b></span>
        <span class="strip-item">持仓 <b class="mono">{{ gridView.position_count }}</b></span>
        <span class="strip-item">净值 <b class="mono">{{ gridView.equity }}</b></span>
        <span class="strip-item muted">面板已折叠（点击“展开”查看监控明细）</span>
      </div>

      <!-- 主面板：结构常驻；数据走 gridView 占位，gridStatus 从无到有不再替换整块 DOM -->
      <div v-show="!gridCollapsed" class="grid-dashboard">
        <!-- 顶部核心指标 -->
        <div class="metrics-row">
          <div class="metric-card" :class="pnlClass(gridView.total_pnl)">
            <div class="metric-label">综合盈亏</div>
            <div class="metric-value">{{ fmtPnl(gridView.total_pnl) }}</div>
            <div class="metric-sub">今日实现 {{ fmtPnl(gridView.today_realized) }}</div>
          </div>
          <div class="metric-card" :class="pnlClass(gridView.floating_pnl)">
            <div class="metric-label">浮动盈亏</div>
            <div class="metric-value">{{ fmtPnl(gridView.floating_pnl) }}</div>
            <div class="metric-sub">{{ gridView.position_count }} 个持仓</div>
          </div>
          <div class="metric-card trend-card" :class="gridView.trend">
            <div class="metric-label">主趋势</div>
            <div class="metric-value trend-val">
              {{ trendIcon(gridView.trend) }}
            </div>
            <div class="metric-sub">EMA50={{ gridView.ema50 }}</div>
          </div>
          <div class="metric-card neutral-card">
            <div class="metric-label">ATR步长</div>
            <div class="metric-value">{{ gridView.atr_step_points }}<span class="unit">pts</span></div>
            <div class="metric-sub">挂单 {{ gridView.order_count }} 个</div>
          </div>
          <div class="metric-card neutral-card">
            <div class="metric-label">当前价格</div>
            <div class="metric-value price-val">{{ gridView.current_price }}</div>
            <div class="metric-sub">{{ gridView.symbol }}</div>
          </div>
          <div class="metric-card neutral-card">
            <div class="metric-label">账户净值</div>
            <div class="metric-value">{{ gridView.equity }}</div>
            <div class="metric-sub">余额 {{ gridView.balance }}</div>
          </div>
        </div>

        <!-- 网格持仓列表：容器常驻，空态用占位行填充，行数变化不再整块出现/消失 -->
        <div class="grid-section">
          <div class="section-title">网格持仓 ({{ gridView.positions.length }})</div>
          <table class="grid-table">
            <thead><tr><th>方向</th><th>手数</th><th>开仓价</th><th>现价</th><th>TP</th><th>SL</th><th>浮盈</th></tr></thead>
            <tbody>
              <tr v-for="p in gridView.positions" :key="p.ticket">
                <td><span class="badge" :class="p.type === 'BUY' ? 'badge-buy' : 'badge-sell'">{{ p.type }}</span></td>
                <td>{{ p.volume }}</td>
                <td>{{ p.price_open }}</td>
                <td>{{ p.price_current }}</td>
                <td class="tp">{{ p.tp }}</td>
                <td class="sl">{{ p.sl }}</td>
                <td :class="p.profit >= 0 ? 'up' : 'down'">{{ fmtPnl(p.profit) }}</td>
              </tr>
              <tr v-if="!gridView.positions.length" class="placeholder-row">
                <td colspan="7">— 暂无持仓 —</td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 网格挂单列表：容器常驻，空态用占位行填充 -->
        <div class="grid-section">
          <div class="section-title">网格挂单 ({{ gridView.pending_orders.length }})</div>
          <table class="grid-table">
            <thead><tr><th>类型</th><th>手数</th><th>挂单价</th><th>TP</th><th>SL</th></tr></thead>
            <tbody>
              <tr v-for="o in gridView.pending_orders" :key="o.ticket">
                <td><span class="badge" :class="o.type === 'BUY_LIMIT' ? 'badge-buy' : 'badge-sell'">{{ o.type }}</span></td>
                <td>{{ o.volume }}</td>
                <td>{{ o.price }}</td>
                <td class="tp">{{ o.tp }}</td>
                <td class="sl">{{ o.sl }}</td>
              </tr>
              <tr v-if="!gridView.pending_orders.length" class="placeholder-row">
                <td colspan="5">— 暂无挂单 —</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- 账户信息 -->
    <section class="card" v-if="section === 'overview'">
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

    <div v-show="section === 'market'">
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
      <h2>K 线图（{{ exness.klinesSymbol }} {{ exness.klinesTimeframe }}）
        <span class="ui-tag">k4</span>
        <button class="reset-view" type="button" @click="resetView">全览</button>
      </h2>
      <div class="indicator-picker">
        <div class="picker-head">
          <div>
            <strong>选择要展示的指标</strong>
            <span>已选 {{ selectedIndicatorCount }} / {{ INDICATOR_OPTIONS.length }} 项</span>
          </div>
          <div class="picker-actions">
            <button type="button" @click="setAllIndicators(true)">全选</button>
            <button type="button" @click="setAllIndicators(false)">清空</button>
          </div>
        </div>
        <div class="picker-grid">
          <label
            v-for="opt in INDICATOR_OPTIONS"
            :key="opt.key"
            class="picker-option"
            :class="{ checked: showInd[opt.key] }"
            :title="opt.hint"
          >
            <input
              type="checkbox"
              :checked="showInd[opt.key]"
              @change="toggleIndicator(opt.key)"
            />
            <span>{{ opt.label }}</span>
            <small>{{ opt.hint }}</small>
          </label>
        </div>
        <em class="toggle-note">勾选即显示、取消即隐藏，选择会自动记住；下次打开自动恢复。</em>
      </div>
      <div class="indicator-legend">
        <span class="legend-title">黄金常用指标图例：</span>
        <span class="legend-chip ema clickable" :class="{ off: !showInd.ema }" role="button" tabindex="0" aria-pressed="showInd.ema" title="点击隐藏/显示" @click="toggleIndicator('ema')" @keydown.enter.prevent="toggleIndicator('ema')" @keydown.space.prevent="toggleIndicator('ema')">EMA20/EMA50（趋势）</span>
        <span class="legend-chip rsi clickable" :class="{ off: !showInd.rsi }" role="button" tabindex="0" aria-pressed="showInd.rsi" title="点击隐藏/显示" @click="toggleIndicator('rsi')" @keydown.enter.prevent="toggleIndicator('rsi')" @keydown.space.prevent="toggleIndicator('rsi')">RSI14（超买超卖）</span>
        <span class="legend-chip macd clickable" :class="{ off: !showInd.macd }" role="button" tabindex="0" aria-pressed="showInd.macd" title="点击隐藏/显示" @click="toggleIndicator('macd')" @keydown.enter.prevent="toggleIndicator('macd')" @keydown.space.prevent="toggleIndicator('macd')">MACD(12,26,9)（动能）</span>
        <span class="legend-chip boll clickable" :class="{ off: !showInd.boll }" role="button" tabindex="0" aria-pressed="showInd.boll" title="点击隐藏/显示" @click="toggleIndicator('boll')" @keydown.enter.prevent="toggleIndicator('boll')" @keydown.space.prevent="toggleIndicator('boll')">BOLL(20,2)（波动区间）</span>
        <span class="legend-chip don clickable" :class="{ off: !showInd.don }" role="button" tabindex="0" aria-pressed="showInd.don" title="点击隐藏/显示" @click="toggleIndicator('don')" @keydown.enter.prevent="toggleIndicator('don')" @keydown.space.prevent="toggleIndicator('don')">唐奇安(20)（区间通道）<b v-if="donValues" class="don-nums">
          {{ fmtNum(donValues.up) }} / {{ fmtNum(donValues.mid) }} / {{ fmtNum(donValues.low) }}</b></span>
        <span class="legend-chip don-signal clickable" :class="{ off: !showInd.don }" role="button" tabindex="0" aria-pressed="showInd.don" title="点击隐藏/显示" @click="toggleIndicator('don')" @keydown.enter.prevent="toggleIndicator('don')" @keydown.space.prevent="toggleIndicator('don')">▲唐多（上破20根最高） / ▼唐空（下破20根最低）</span>
        <span class="legend-chip trade-buy clickable" :class="{ off: !showInd.trades }" role="button" tabindex="0" aria-pressed="showInd.trades" title="点击隐藏/显示" @click="toggleIndicator('trades')" @keydown.enter.prevent="toggleIndicator('trades')" @keydown.space.prevent="toggleIndicator('trades')">▲ B（买入开仓）</span>
        <span class="legend-chip trade-sell clickable" :class="{ off: !showInd.trades }" role="button" tabindex="0" aria-pressed="showInd.trades" title="点击隐藏/显示" @click="toggleIndicator('trades')" @keydown.enter.prevent="toggleIndicator('trades')" @keydown.space.prevent="toggleIndicator('trades')">▼ S（卖出开仓）</span>
        <span class="legend-chip trade-close clickable" :class="{ off: !showInd.trades }" role="button" tabindex="0" aria-pressed="showInd.trades" title="点击隐藏/显示" @click="toggleIndicator('trades')" @keydown.enter.prevent="toggleIndicator('trades')" @keydown.space.prevent="toggleIndicator('trades')">● 平仓盈亏</span>
        <span class="legend-chip hint clickable" :class="{ off: !showInd.hints }" role="button" tabindex="0" aria-pressed="showInd.hints" title="点击隐藏/显示" @click="toggleIndicator('hints')" @keydown.enter.prevent="toggleIndicator('hints')" @keydown.space.prevent="toggleIndicator('hints')">○ 指标买卖提示</span>
        <em class="legend-note">ST=超级趋势翻转 · EMA=EMA20/50 交叉 · RSI=RSI 上穿30/下穿70 · 唐奇安多/空=收盘上破20根最高（做多）/下破20根最低（做空）</em>
      </div>
      <div class="indicator-state" v-if="indicatorState.length">
        <span class="state-title">指标当前状态：</span>
        <span v-for="s in indicatorState" :key="s.tag" class="state-chip" :class="s.side">
          {{ s.tag }} <b>{{ s.text }}</b>
        </span>
      </div>
      <div class="indicator-state dc-list" v-if="dcSignals.totalBuy || dcSignals.totalSell">
        <span class="state-title">唐奇安信号：</span>
        <span class="state-chip sell" v-if="dcSignals.totalSell">
          ▼唐空 <b>{{ dcSignals.sells.join(' · ') }}</b>
        </span>
        <span class="state-chip buy" v-if="dcSignals.totalBuy">
          ▲唐多 <b>{{ dcSignals.buys.join(' · ') }}</b>
        </span>
        <em class="sig-note">近 {{ dcSignals.bars }} 根（{{ dcSignals.from }}–{{ dcSignals.to }}）共 {{ dcSignals.totalSell }} 空 / {{ dcSignals.totalBuy }} 多（只列最近 3 个）</em>
      </div>
      <p v-if="exness.tradeMarksError" class="error-tip">{{ exness.tradeMarksError }}</p>
      <p v-if="exness.klinesError" class="error-tip">{{ exness.klinesError }}</p>
      <div v-if="exness.klinesLoading" class="kline-loading">加载中…</div>
      <div class="ohlc-hover" v-if="hoverBar">
        <span>开: {{ fmtNum(hoverBar.open) }}</span>
        <span>高: {{ fmtNum(hoverBar.high) }}</span>
        <span>低: {{ fmtNum(hoverBar.low) }}</span>
        <span>收: {{ fmtNum(hoverBar.close) }}</span>
        <span>振幅: {{ fmtAmplitude(hoverBar.high, hoverBar.low, hoverBar.open) }}</span>
      </div>
      <div ref="chartEl" class="kline-container" />
      <div v-show="showInd.rsi" ref="rsiChartEl" class="indicator-container" />
      <div v-show="showInd.macd" ref="macdChartEl" class="indicator-container" />
      <div v-show="showInd.dc" class="pane-wrap">
        <span class="pane-tag">唐奇安多空（上=多 / 下=空）</span>
        <div ref="dcChartEl" class="indicator-container" />
      </div>
    </section>
    </div>

    <!-- 下单面板 -->
    <section class="card trade-panel" v-if="section === 'trade'">
      <h2>手动下单</h2>
      <p v-if="!canManualTrade" class="trade-block-note">{{ manualBlockReason }}</p>
      <div class="trade-form">
        <label>品种<input v-model="exness.tradeSymbol" type="text" /></label>
        <label>方向
          <select v-model="exness.tradeSide">
            <option value="BUY">BUY</option>
            <option value="SELL">SELL</option>
          </select>
        </label>
        <label>手数<input v-model.number="exness.tradeLot" type="number" step="0.01" min="0.01" /></label>
        <!-- 不用 disabled：拦截时给 Toast 明确原因，避免「点了没反应」的静默失败 -->
        <button @click="onSubmitOrder" :disabled="exness.tradeSubmitting"
                :class="{ 'btn-blocked': !canManualTrade }" :aria-disabled="!canManualTrade">
          {{ exness.tradeSubmitting ? '提交中...' : '提交订单' }}
        </button>
        <button class="close-btn" @click="exness.closeAllBySymbol(exness.tradeSymbol)" :disabled="exness.tradeSubmitting">
          一键全平该品种
        </button>
      </div>
      <p v-if="exness.tradeResult" class="result">{{ exness.tradeResult }}</p>
    </section>

    <!-- 持仓列表 -->
    <section class="card" v-if="section === 'trade'">
      <div class="card-header">
        <h2>当前持仓</h2>
        <span class="sync-tip" :class="{ warn: ticksStale }">{{ syncText }}</span>
      </div>
      <p v-if="exness.positionsError" class="error-tip">{{ exness.positionsError }}</p>
      <div class="positions-scroll-box">
        <table>
          <thead><tr><th>品种</th><th>策略</th><th>方向</th><th>手数</th><th>开仓价</th><th>现价</th><th>盈亏</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="p in exness.positions" :key="p.ticket">
              <td>
                <button class="symbol-link" @click="jumpToSymbol(p.symbol)">{{ p.symbol }}</button>
              </td>
              <td>
                <span class="tag-strategy" :class="strategyTagClass(p.strategy)">{{ strategyLabel(p.strategy) }}</span>
              </td>
              <td :class="p.type === 'BUY' ? 'up' : 'down'">{{ p.type }}</td>
              <td>{{ p.volume }}</td>
              <td>{{ p.price_open }}</td>
              <td>{{ p.price_current }}</td>
              <td :class="p.profit >= 0 ? 'up' : 'down'">{{ p.profit }}</td>
              <td>
                <button class="close-btn" @click="exness.closePosition(p.ticket)">平仓</button>
              </td>
            </tr>
            <tr v-if="!exness.positions.length && !exness.positionsError">
              <td colspan="8" style="text-align:center;color:#94a3b8">暂无持仓</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 成交记录（策略实际买卖） -->
    <section class="card" v-if="section === 'trade'">
      <div class="card-header">
        <h2>成交记录</h2>
        <div class="trade-filters">
          <select v-model.number="tradeDays" @change="reloadTradeMarks">
            <option :value="1">今天</option>
            <option :value="3">近 3 天</option>
            <option :value="7">近 7 天</option>
            <option :value="30">近 30 天</option>
          </select>
          <select v-model="tradeStrategy" @change="reloadTradeMarks">
            <option value="">全部策略</option>
            <option v-for="s in registeredStrategies" :key="s.id" :value="s.id">{{ s.name }}</option>
            <option value="manual">手动</option>
          </select>
          <span class="updated-at">开平仓后自动刷新 · 每 20 秒兜底刷新</span>
          <button class="refresh-btn" @click="reloadTradeMarks">刷新</button>
          <button class="refresh-btn" :disabled="!recentTrades.length || !!exness.tradeRowsError || exness.tradeRowsLoading" @click="exportTrades">导出当前显示</button>
        </div>
      </div>
      <p v-if="exness.tradeRowsError" class="error-tip">成交记录查询失败：{{ exness.tradeRowsError }}（已停止导出，避免导出旧数据）</p>
      <div class="trades-scroll-box">
        <table>
          <thead>
            <tr>
              <th>最近成交</th><th>品种</th><th>持仓编号</th><th>开仓时间</th><th>平仓时间</th>
              <th>策略</th><th>方向</th><th>手数</th><th>开仓价</th><th>平仓价</th><th>净盈亏</th><th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in recentTrades" :key="t.position_id || `${t.open_time}-${t.close_time}`">
              <td class="mono">{{ fmtFull(t.last_event_time) }}</td>
              <td class="mono">{{ t.symbol || '—' }}</td>
              <td class="mono">{{ t.position_id || '—' }}</td>
              <td class="mono">{{ t.entry_missing ? '缺失' : (t.open_time || '缺失') }}</td>
              <td class="mono">{{ t.close_time || '—' }}</td>
              <td><span class="tag-strategy" :class="strategyTagClass(t.strategy)">{{ t.strategy ? strategyLabel(t.strategy) : (t.entry_missing ? '缺失' : '手动') }}</span></td>
              <td :class="String(t.side).toUpperCase() === 'BUY' ? 'up' : 'down'">{{ t.side || '缺失' }}</td>
              <td class="mono">
                <template v-if="t.status === 'partial'">
                  {{ t.closed_volume }}/{{ t.entry_volume }} 已平 · 剩 {{ t.remaining_volume }}
                </template>
                <template v-else>{{ t.volume }}</template>
              </td>
              <td class="mono">{{ t.entry_missing ? '缺失' : fmtNum(t.open_price) }}</td>
              <td class="mono">{{ t.close_time ? fmtNum(t.close_price) : (t.current_price != null ? fmtNum(t.current_price) : '—') }}</td>
              <td class="mono" :class="Number(t.net) >= 0 ? 'up' : 'down'">
                {{ (t.closed || t.status === 'partial') ? fmtPnl(t.net) : '—' }}
              </td>
              <td>{{ tradeStatusLabel(t) }}</td>
            </tr>
            <tr v-if="!recentTrades.length">
              <td colspan="12" style="text-align:center;color:#94a3b8">
                该筛选条件下暂无成交记录
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="trades-foot">
        展示 {{ recentTrades.length }} 条 / 共 {{ exness.tradeRowsTotal }} 条 · 按最近成交时间倒序 · 时间按本机时区
      </p>
    </section>

    <!-- 右侧悬浮持仓框：未滚动到底部时显示 -->
    <aside v-if="section === 'trade' && showFloatingPositions && exness.positions.length" class="positions-float">
      <div class="float-title">当前持仓（{{ exness.positions.length }}）</div>
      <div class="float-list">
        <div v-for="p in exness.positions.slice(0, 8)" :key="`float-${p.ticket}`" class="float-item">
          <div class="float-row">
            <button class="symbol-link" @click="jumpToSymbol(p.symbol)">{{ p.symbol }}</button>
            <span :class="p.type === 'BUY' ? 'up' : 'down'">{{ p.type }}</span>
            <span :class="p.profit >= 0 ? 'up' : 'down'">{{ Number(p.profit).toFixed(2) }}</span>
          </div>
          <span class="tag-strategy float-strategy" :class="strategyTagClass(p.strategy)">{{ strategyLabel(p.strategy) }}</span>
        </div>
      </div>
      <div class="float-tip">滚动到底部后自动隐藏</div>
    </aside>

  </div>
</template>

<script setup>
import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  LineSeries,
  createChart,
  createSeriesMarkers,
} from 'lightweight-charts'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useExnessStore } from '../stores/exness'
import StrategyStats from './StrategyStats.vue'
import DailyRiskPanel from './DailyRiskPanel.vue'
import TradeSlTpPanel from './TradeSlTpPanel.vue'
import AccountRiskPanel from './AccountRiskPanel.vue'
import LotModePanel from './LotModePanel.vue'
import DonchianPanel from './DonchianPanel.vue'
import StrategyRegistryPanel from './StrategyRegistryPanel.vue'
import GoldTrendPullbackConfig from './GoldTrendPullbackConfig.vue'
import OverviewSummary from './OverviewSummary.vue'
import ConnectionStatusBadge from './ConnectionStatusBadge.vue'
import { failText, showToast } from '../utils/toast'
import { strategyLabel, registeredStrategies } from '../utils/strategyLabels'

const props = defineProps({
  // 由外层菜单决定渲染哪一块：overview / market / trade / risk / strategy
  section: { type: String, default: 'overview' },
})

const exness = useExnessStore()

const nonBtcStrategies = computed(() => exness.strategies || {})

// ── E3：连接 / 数据 / 当日锁 / 持仓保护 ──────────────────────────────
const STALE_SECONDS = 15
const runtimeOf = (name) => exness.strategyRuntime?.[name] || {}
const strategyStopInfo = (name) => exness.strategyStopInfo?.[name] || null

function isDataStale(r) {
  return r.data_age_seconds == null || Number(r.data_age_seconds) > STALE_SECONDS
}
function dataText(r) {
  // 时间字段缺失时一律显示「尚无成功数据」，绝不伪造/推算一个时间。
  if (r.data_age_seconds == null || r.data_at == null) {
    return '尚无成功数据'
  }
  const age = Math.max(0, Math.round(Number(r.data_age_seconds)))
  return isDataStale(r) ? `数据过期（${age}s 前）` : `数据 ${age}s 前`
}
function lockTitle(lock) {
  const kind = lock.kind === 'target' ? '止盈' : lock.kind === 'stop' ? '止损' : '风控'
  return lock.at ? `${kind}锁定 · ${lock.at}` : `${kind}锁定`
}

// 健康状态：/api/health 的 api 字段只有 ok / down 两类，映射到统一的连接徽标
const apiLevel = computed(() => (exness.apiHealth?.api === 'ok' ? 'connected' : 'unknown'))
const mt5Level = computed(() => exness.mt5Health?.mt5 ?? 'unknown')

// 关键行情可读性：账户在线 ≠ 策略能读到 K 线。后端在 detail.market 提供只读探测结果。
const marketProbe = computed(() => exness.mt5Health?.detail?.market || null)
const marketUnavailable = computed(() =>
  mt5Level.value === 'connected' && marketProbe.value && !marketProbe.value.readable)

const MT5_STATE_TEXT = {
  connected: '已连接',
  offline: '终端离线',
  not_logged_in: '未登录',
  recovering: '恢复中',
  reconnecting: '恢复中',
  account_mismatch: '账户不匹配',
  unknown: '状态未知',
}
const MT5_NOTICE = {
  connected: '',
  offline: '终端离线：MT5 未连接或进程不在，策略新开仓与手动下单均已阻止。',
  not_logged_in: '未登录 Exness，请先建立会话；已有持仓的平仓能力不受影响。',
  recovering: '恢复中：账户、持仓与成交尚未核对完成，暂禁止新开仓。',
  account_mismatch: '账户不匹配：MT5 实际返回的账户/服务器/模式与期望不符，已停开仓。',
  unknown: '状态未知：健康接口不可读，已禁用新开仓。',
}
const mt5Notice = computed(() => {
  if (marketUnavailable.value) {
    return '账户已连接、但关键行情(K线)读取失败：策略新开仓与手动下单均已阻止；已有持仓仍可平仓。'
  }
  return MT5_NOTICE[mt5Level.value] ?? MT5_NOTICE.unknown
})

// 手动下单闸门：mt5 === connected 且无任何策略当日锁定。
// 当日锁与 MT5 连接是两个独立原因，全部列出而不是只报第一个。
const lockedStrategies = computed(() =>
  Object.entries(exness.strategyRuntime || {})
    .filter(([, r]) => r?.daily_lock?.locked)
    .map(([name]) => strategyLabel(name)),
)
const manualBlockReasons = computed(() => {
  const reasons = []
  const state = mt5Level.value
  if (state !== 'connected') {
    const term = MT5_STATE_TEXT[state] || '状态未知'
    const detail = exness.mt5Health?.reason || ''
    reasons.push(`${term}，已阻止手动下单${detail ? `：${detail}` : '（请检查 MT5 终端与后端服务）'}`)
  }
  // 账户在线但 K 线读不到：单独列出，避免只看账户就把行情故障误当可用。
  if (marketUnavailable.value) {
    const detail = marketProbe.value?.reason || ''
    reasons.push(`账户在线但关键行情(K线)不可读，已阻止手动下单${detail ? `：${detail}` : ''}`)
  }
  if (lockedStrategies.value.length) {
    reasons.push(`当日锁定（${lockedStrategies.value.join('、')}），已阻止手动下单；已有持仓仍可平仓`)
  }
  return reasons
})
const canManualTrade = computed(() => manualBlockReasons.value.length === 0)
const manualBlockReason = computed(() => manualBlockReasons.value.join('；'))

async function onSubmitOrder() {
  if (manualBlockReasons.value.length) {
    const text = manualBlockReasons.value.join('；')
    exness.tradeResult = text
    showToast('fail', failText(text))
    return
  }
  await exness.submitOrder()
  // 后端仍可能因账户/数据/恢复等原因拒绝；把结果同步到 Toast，
  // 与 DailyRiskPanel 等面板「保存按钮即时反馈」保持一致，不静默失败。
  const res = exness.tradeResult || ''
  if (!res) return
  if (/失败|阻止/.test(res)) showToast('fail', failText(res))
  else showToast('ok', res)
}

// 网格监控常驻视图：gridStatus 未到达或字段缺失时用占位值补齐，
// 让模板结构始终稳定，数据刷新只改文本、不卸载 DOM（消除闪烁）。
const GRID_PLACEHOLDER = {
  symbol: '--',
  current_price: '--',
  equity: '--',
  balance: '--',
  total_pnl: 0,
  floating_pnl: 0,
  today_realized: 0,
  position_count: 0,
  order_count: 0,
  trend: 'neutral',
  ema50: '--',
  atr_step_points: '--',
  updated_at: '',
  positions: [],
  pending_orders: [],
}
const gridView = computed(() => {
  const g = exness.gridStatus || {}
  return {
    ...GRID_PLACEHOLDER,
    ...g,
    positions: Array.isArray(g.positions) ? g.positions : [],
    pending_orders: Array.isArray(g.pending_orders) ? g.pending_orders : [],
  }
})

const chartEl = ref(null)
const gridCollapsed = ref(false)
const strategyLogsVisible = ref(false)
const rsiChartEl = ref(null)
const macdChartEl = ref(null)
const dcChartEl = ref(null)
const hoverBar = ref(null)
const showFloatingPositions = ref(true)
const timeframes = ['M1', 'M3', 'M5', 'M10', 'M15', 'M30', 'H1', 'H4', 'D1']
const exnessPopularSymbols = [
  'XAUUSDm',
  'XAGUSDm',
  'USOILm',
  'BTCUSDm',
  'ETHUSDm',
  'USDJPYm',
  'USDCADm',
  'AUDUSDm',
  'NAS100m',
  'US30m',
]

// ── 辅助函数 ────────────────────────────────────────────────────────
// 唐奇安通道当前值（取最后一根有值的 bar）
const donValues = computed(() => {
  const arr = exness.klines || []
  for (let i = arr.length - 1; i >= 0; i -= 1) {
    const k = arr[i]
    if (k.donchian_upper != null) {
      return { up: k.donchian_upper, mid: k.donchian_mid, low: k.donchian_lower, time: k.time }
    }
  }
  return null
})

// 唐奇安多空信号清单（不依赖图上找）：最多列最近 3 个方向各自的时间
const dcSignals = computed(() => {
  const arr = exness.klines || []
  const buys = []
  const sells = []
  for (const k of arr) {
    const b = k.hints_buy
    const s = k.hints_sell
    if (b && String(b).includes('唐奇安')) buys.push(k.time)
    if (s && String(s).includes('唐奇安')) sells.push(k.time)
  }
  const tail = (list) => list.slice(-3).map(clockOf)
  return {
    bars: arr.length,
    from: arr.length ? clockOf(arr[0].time) : '',
    to: arr.length ? clockOf(arr[arr.length - 1].time) : '',
    totalBuy: buys.length,
    totalSell: sells.length,
    buys: tail(buys),
    sells: tail(sells),
  }
})

// 成交记录表：后端已按"最近成交事件时间"倒序，前端沿用同一口径，不再按开仓时间重排
const tradeDays = ref(3)
const tradeStrategy = ref('')

const recentTrades = computed(() => {
  // 数据来自后端 trade_list，已按 last_event_time + position_id 倒序；
  // 这里只做 30 条预览截取，避免"先按后端截再按开仓时间重排"把最新平仓挤掉。
  return (exness.tradeRows || []).slice(0, 30)
})

function tradeStatusLabel(t) {
  if (t.status === 'incomplete' || t.entry_missing) return '历史不完整'
  if (t.status === 'partial') return '部分平仓'
  if (t.closed) return '已平仓'
  return '持仓中'
}

// 手动刷新：表格走 force=true 绕过后端 15s 缓存；K 线标记同时刷新
async function reloadTradeMarks() {
  await Promise.all([
    exness.loadTradeMarks(3, true),
    exness.loadTradeRows(tradeDays.value, tradeStrategy.value, true),
  ])
  applyTradeMarkers()
}

// 导出当前显示行（带 BOM，Excel 直接打开不乱码）；失败/加载中由按钮禁用，不导出旧数据
function exportTrades() {
  if (exness.tradeRowsError || exness.tradeRowsLoading) return
  const rows = recentTrades.value
  if (!rows.length) return
  const head = ['最近成交时间', '品种', '持仓编号', '开仓时间', '平仓时间', '策略', '方向',
    '开仓量', '已平量', '剩余量', '开仓价', '平仓价', '已实现净盈亏', '状态']
  const body = rows.map((t) => [
    t.last_event_time || '',
    t.symbol || '',
    t.position_id || '',
    t.entry_missing || !t.open_time ? '缺失' : t.open_time,
    t.close_time || '',
    t.strategy ? strategyLabel(t.strategy) : (t.entry_missing ? '缺失' : '手动'),
    t.side || '缺失',
    t.entry_volume ?? t.volume ?? '',
    t.closed_volume ?? '',
    t.remaining_volume ?? '',
    t.entry_missing ? '缺失' : fmtNum(t.open_price),
    t.close_time ? fmtNum(t.close_price) : '',
    (t.closed || t.status === 'partial') ? Number(t.net || 0).toFixed(2) : '',
    tradeStatusLabel(t),
  ])
  const csv = [head, ...body]
    .map((r) => r.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(','))
    .join('\r\n')
  const blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `成交记录_当前显示_${new Date().toISOString().slice(0, 10)}.csv`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

// 各指标当前多空状态（取最后一根 bar），让用户不必去图上找历史标记
const indicatorState = computed(() => {
  const arr = exness.klines || []
  const k = arr[arr.length - 1]
  if (!k) return []
  const out = []
  if (k.supertrend_dir != null) {
    out.push({
      tag: 'ST',
      side: k.supertrend_dir === 1 ? 'buy' : 'sell',
      text: k.supertrend_dir === 1 ? '多头' : '空头',
    })
  }
  if (k.ema20 != null && k.ema50 != null) {
    out.push({
      tag: 'EMA20/50',
      side: k.ema20 > k.ema50 ? 'buy' : 'sell',
      text: k.ema20 > k.ema50 ? '多头排列' : '空头排列',
    })
  }
  if (k.rsi14 != null) {
    const r = Number(k.rsi14)
    out.push({
      tag: 'RSI14',
      side: r >= 70 ? 'sell' : r <= 30 ? 'buy' : 'neutral',
      text: `${r.toFixed(1)}${r >= 70 ? ' 超买' : r <= 30 ? ' 超卖' : ' 中性'}`,
    })
  }
  if (k.close != null && k.donchian_upper != null && k.donchian_lower != null) {
    const d = k.donchian_dir == null ? 0 : Number(k.donchian_dir)
    // 顺带把"上一次反向信号"的时间带上，多空两边都出现过时一眼可见，
    // 不用在图上一根根找（早盘的空信号容易淹没在均线里）
    let lastOpp = null
    if (d !== 0) {
      const wantSell = d > 0
      for (let i = exness.klines.length - 1; i >= 0; i--) {
        const kk = exness.klines[i]
        const h = wantSell ? kk.hints_sell : kk.hints_buy
        if (h && String(h).includes('唐奇安')) { lastOpp = kk.time; break }
      }
    }
    const oppTxt = lastOpp ? ` · 上次${d > 0 ? '空' : '多'} ${clockOf(lastOpp)}` : ''
    out.push({
      tag: '唐奇安',
      side: d > 0 ? 'buy' : d < 0 ? 'sell' : 'neutral',
      text: (d > 0
        ? `做多 · 平仓线 ${fmtNum(k.donchian_mid)}`
        : d < 0
          ? `做空 · 平仓线 ${fmtNum(k.donchian_mid)}`
          : '空仓（区间内）') + oppTxt,
    })
  }
  return out
})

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
// 秒级时间戳 → HH:MM
function clockOf(sec) {
  if (sec == null) return ''
  return new Date(Number(sec) * 1000).toLocaleTimeString('zh-CN', {
    hour12: false, hour: '2-digit', minute: '2-digit',
  })
}
function fmtNum(v) {
  if (v == null || Number.isNaN(Number(v))) return '--'
  return Number(v).toFixed(2)
}
// "2026-12-03 08:41:01" → "08:41"
function fmtHM(s) {
  return s ? String(s).slice(11, 16) : '--'
}
// 完整日期时间（表格/CSV 对账用），缺失显示占位
function fmtFull(s) {
  return s ? String(s) : '缺失'
}
function fmtAmplitude(high, low, open) {
  const h = Number(high)
  const l = Number(low)
  const o = Number(open)
  if (!Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(o) || o === 0) return '--'
  const amp = ((h - l) / o) * 100
  return `${amp.toFixed(2)}%`
}

// ── 图表 ────────────────────────────────────────────────────────────
let chart = null
let candleSeries = null
let volumeSeries = null
let ema20Series = null
let ema50Series = null
let bollUpSeries = null
let bollMidSeries = null
let bollLowSeries = null
let donUpSeries = null
let donMidSeries = null
let donLowSeries = null
let superTrendSeries = null
let signalMarkers = []
let markerPlugin = null        // lightweight-charts v5 的 markers 插件
let tradeMarkTimer = null      // 成交标记刷新定时器
let tradeRowsTimer = null      // 交易页成交表兜底刷新定时器（约 20 秒）

let rsiChart = null
let rsiSeries = null
let rsiUpperSeries = null
let rsiLowerSeries = null

let macdChart = null
let macdSeries = null
let macdSignalSeries = null
let macdHistSeries = null

let dcChart = null
let dcSeries = null

let lastKlineTime = null
let fullLoaded = false
let renderedCount = 0

function initChart() {
  if (chart) { chart.remove(); chart = null }
  chart = createChart(chartEl.value, {
    layout: { background: { type: ColorType.Solid, color: '#0b1220' }, textColor: '#94a3b8' },
    grid: { vertLines: { color: 'rgba(148,163,184,0.08)' }, horzLines: { color: 'rgba(148,163,184,0.08)' } },
    rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
    timeScale: {
      borderColor: 'rgba(148,163,184,0.2)',
      timeVisible: true,
      // 时间戳是本地时区的 bar 时间，默认按 UTC 渲染会差 8 小时
      tickMarkFormatter: (t) => localHHMM(t),
    },
    localization: {
      timeFormatter: (t) => localFullTime(t),
    },
    width: chartEl.value.clientWidth,
    // 行情页独占一屏，主图跟着窗口高度走，避免小图上挤 200 根 K 线
    height: Math.max(360, Math.min(620, Math.round(window.innerHeight * 0.47))),
  })
  candleSeries = chart.addSeries(CandlestickSeries, {
    upColor: '#22c55e', downColor: '#f43f5e',
    borderUpColor: '#22c55e', borderDownColor: '#f43f5e',
    wickUpColor: '#22c55e', wickDownColor: '#f43f5e',
  })
  // v5 的 marker 必须通过插件创建，series.setMarkers 已不存在
  markerPlugin = createSeriesMarkers(candleSeries, [])
  volumeSeries = chart.addSeries(HistogramSeries, {
    color: 'rgba(56,189,248,0.25)', priceFormat: { type: 'volume' }, priceScaleId: 'vol',
  })
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } })

  ema20Series = chart.addSeries(LineSeries, {
    color: '#38bdf8',
    lineWidth: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })
  ema50Series = chart.addSeries(LineSeries, {
    color: '#f59e0b',
    lineWidth: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })

  bollUpSeries = chart.addSeries(LineSeries, {
    color: 'rgba(148,163,184,0.7)',
    lineWidth: 1,
    lineStyle: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })
  bollMidSeries = chart.addSeries(LineSeries, {
    color: 'rgba(148,163,184,0.95)',
    lineWidth: 1,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })
  bollLowSeries = chart.addSeries(LineSeries, {
    color: 'rgba(148,163,184,0.7)',
    lineWidth: 1,
    lineStyle: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })

  superTrendSeries = chart.addSeries(LineSeries, {
    color: '#a855f7',
    lineWidth: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })

  // 唐奇安通道(20)：上/下轨 = 近 20 根的最高/最低，中轨为中值
  // 用 2px 亮粉，避免深色底上 1px 半透明虚线几乎看不见
  donUpSeries = chart.addSeries(LineSeries, {
    color: '#f472b6',
    lineWidth: 2,
    lineStyle: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: true,
    priceLineVisible: false,
  })
  donMidSeries = chart.addSeries(LineSeries, {
    color: 'rgba(244,114,182,0.6)',
    lineWidth: 1,
    lineStyle: 1,
    crosshairMarkerVisible: false,
    lastValueVisible: false,
    priceLineVisible: false,
  })
  donLowSeries = chart.addSeries(LineSeries, {
    color: '#f472b6',
    lineWidth: 2,
    lineStyle: 2,
    crosshairMarkerVisible: false,
    lastValueVisible: true,
    priceLineVisible: false,
  })

  // RSI 子图
  rsiChart = createChart(rsiChartEl.value, {
    layout: { background: { type: ColorType.Solid, color: '#0b1220' }, textColor: '#94a3b8' },
    grid: { vertLines: { color: 'rgba(148,163,184,0.06)' }, horzLines: { color: 'rgba(148,163,184,0.06)' } },
    rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
    timeScale: {
      borderColor: 'rgba(148,163,184,0.2)',
      timeVisible: true,
      tickMarkFormatter: (t) => localHHMM(t),
    },
    localization: { timeFormatter: (t) => localFullTime(t) },
    width: rsiChartEl.value.clientWidth,
    height: 130,
  })
  rsiSeries = rsiChart.addSeries(LineSeries, { color: '#22c55e', lineWidth: 2, lastValueVisible: false, priceLineVisible: false })
  rsiUpperSeries = rsiChart.addSeries(LineSeries, { color: 'rgba(244,63,94,0.6)', lineWidth: 1, lastValueVisible: false, priceLineVisible: false })
  rsiLowerSeries = rsiChart.addSeries(LineSeries, { color: 'rgba(34,197,94,0.6)', lineWidth: 1, lastValueVisible: false, priceLineVisible: false })

  // MACD 子图
  macdChart = createChart(macdChartEl.value, {
    layout: { background: { type: ColorType.Solid, color: '#0b1220' }, textColor: '#94a3b8' },
    grid: { vertLines: { color: 'rgba(148,163,184,0.06)' }, horzLines: { color: 'rgba(148,163,184,0.06)' } },
    rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
    timeScale: {
      borderColor: 'rgba(148,163,184,0.2)',
      timeVisible: true,
      tickMarkFormatter: (t) => localHHMM(t),
    },
    localization: { timeFormatter: (t) => localFullTime(t) },
    width: macdChartEl.value.clientWidth,
    height: 150,
  })
  macdHistSeries = macdChart.addSeries(HistogramSeries, { priceFormat: { type: 'price', precision: 3, minMove: 0.001 } })
  macdSeries = macdChart.addSeries(LineSeries, { color: '#38bdf8', lineWidth: 2, lastValueVisible: false, priceLineVisible: false })
  macdSignalSeries = macdChart.addSeries(LineSeries, { color: '#f59e0b', lineWidth: 2, lastValueVisible: false, priceLineVisible: false })

  // 唐奇安多空状态子图：+1 绿柱=多头状态，-1 红柱=空头状态
  dcChart = createChart(dcChartEl.value, {
    layout: { background: { type: ColorType.Solid, color: '#0b1220' }, textColor: '#94a3b8' },
    grid: { vertLines: { color: 'rgba(148,163,184,0.06)' }, horzLines: { color: 'rgba(148,163,184,0.06)' } },
    rightPriceScale: { borderColor: 'rgba(148,163,184,0.2)' },
    timeScale: {
      borderColor: 'rgba(148,163,184,0.2)',
      timeVisible: true,
      tickMarkFormatter: (t) => localHHMM(t),
    },
    localization: { timeFormatter: (t) => localFullTime(t) },
    width: dcChartEl.value.clientWidth,
    height: 90,
  })
  dcSeries = dcChart.addSeries(HistogramSeries, {
    priceFormat: { type: 'price', precision: 0, minMove: 1 },
    lastValueVisible: false,
    priceLineVisible: false,
  })

  chart.subscribeCrosshairMove((param) => {
    if (!param || !param.point) {
      return
    }

    // 鼠标离开图表区域时保留最后一次图例
    const x = param.point.x
    const y = param.point.y
    if (x < 0 || y < 0 || x > chartEl.value.clientWidth || y > 320) {
      return
    }

    const c = param.seriesData?.get(candleSeries)
    if (c && c.open != null && c.high != null && c.low != null && c.close != null) {
      hoverBar.value = {
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
      }
      return
    }

    // 兼容某些版本在边界点拿不到 seriesData：回退到最后一根
    const last = exness.klines?.[exness.klines.length - 1]
    if (last) {
      hoverBar.value = {
        open: last.open,
        high: last.high,
        low: last.low,
        close: last.close,
      }
    }
  })

  applyData()
  const ro = new ResizeObserver(() => {
    chart?.applyOptions({ width: chartEl.value.clientWidth })
    rsiChart?.applyOptions({ width: rsiChartEl.value.clientWidth })
    macdChart?.applyOptions({ width: macdChartEl.value.clientWidth })
    dcChart?.applyOptions({ width: dcChartEl.value.clientWidth })
  })
  ro.observe(chartEl.value)
}

// 手动把三张图恢复到"显示全部 K 线"，拖远/缩放后可以一键回来
function resetView() {
  chart?.timeScale().fitContent()
  rsiChart?.timeScale().fitContent()
  macdChart?.timeScale().fitContent()
  dcChart?.timeScale().fitContent()
}

function applyData() {
  if (!candleSeries || !exness.klines.length) return

  const last = exness.klines[exness.klines.length - 1]
  // 根数变化（例如把请求从 50 根改成 200 根）必须整表重画 + fitContent，
  // 否则增量 update 只补最新一根，图还停在旧的 50 根视窗里 —— 会漏掉左侧信号
  if (renderedCount !== exness.klines.length) {
    fullLoaded = false
  }
  if (!fullLoaded || lastKlineTime === null) {
    candleSeries.setData(exness.klines.map(k => ({ time: k.time, open: k.open, high: k.high, low: k.low, close: k.close })))
    volumeSeries.setData(exness.klines.map(k => ({
      time: k.time, value: k.volume,
      color: k.close >= k.open ? 'rgba(34,197,94,0.3)' : 'rgba(244,63,94,0.3)',
    })))

    ema20Series?.setData(exness.klines.filter(k => k.ema20 != null).map(k => ({ time: k.time, value: k.ema20 })))
    ema50Series?.setData(exness.klines.filter(k => k.ema50 != null).map(k => ({ time: k.time, value: k.ema50 })))
    bollUpSeries?.setData(exness.klines.filter(k => k.boll_upper != null).map(k => ({ time: k.time, value: k.boll_upper })))
    bollMidSeries?.setData(exness.klines.filter(k => k.boll_mid != null).map(k => ({ time: k.time, value: k.boll_mid })))
    bollLowSeries?.setData(exness.klines.filter(k => k.boll_lower != null).map(k => ({ time: k.time, value: k.boll_lower })))
    donUpSeries?.setData(exness.klines.filter(k => k.donchian_upper != null).map(k => ({ time: k.time, value: k.donchian_upper })))
    donMidSeries?.setData(exness.klines.filter(k => k.donchian_mid != null).map(k => ({ time: k.time, value: k.donchian_mid })))
    donLowSeries?.setData(exness.klines.filter(k => k.donchian_lower != null).map(k => ({ time: k.time, value: k.donchian_lower })))
    superTrendSeries?.setData(exness.klines.filter(k => k.supertrend != null).map(k => ({
      time: k.time,
      value: k.supertrend,
      color: k.supertrend_dir === 1 ? '#22c55e' : '#f43f5e',
    })))

    // 指标买卖提示改由后端 hints_buy / hints_sell 提供，在 applyTradeMarkers 里
    // 与成交标记按 bar 合并，避免同一根 K 线上多个标记互相遮挡
    signalMarkers = []

    applyTradeMarkers()

    rsiSeries?.setData(exness.klines.filter(k => k.rsi14 != null).map(k => ({ time: k.time, value: k.rsi14 })))
    const rsi70 = exness.klines.map(k => ({ time: k.time, value: 70 }))
    const rsi30 = exness.klines.map(k => ({ time: k.time, value: 30 }))
    rsiUpperSeries?.setData(rsi70)
    rsiLowerSeries?.setData(rsi30)

    macdSeries?.setData(exness.klines.filter(k => k.macd != null).map(k => ({ time: k.time, value: k.macd })))
    macdSignalSeries?.setData(exness.klines.filter(k => k.macd_signal != null).map(k => ({ time: k.time, value: k.macd_signal })))
    macdHistSeries?.setData(exness.klines.filter(k => k.macd_hist != null).map(k => ({
      time: k.time,
      value: k.macd_hist,
      color: k.macd_hist >= 0 ? 'rgba(34,197,94,0.55)' : 'rgba(244,63,94,0.55)',
    })))

    // 0 值的 bar 也要保留，否则子图时间轴会从第一个有效信号才开始，和主图错位
    dcSeries?.setData(exness.klines
      .filter(k => k.donchian_dir != null)
      .map(k => ({
        time: k.time,
        value: Number(k.donchian_dir),
        color: Number(k.donchian_dir) >= 0 ? 'rgba(34,197,94,0.75)' : 'rgba(244,63,94,0.75)',
      })))

    chart.timeScale().fitContent()
    rsiChart?.timeScale().fitContent()
    macdChart?.timeScale().fitContent()
    dcChart?.timeScale().fitContent()
    lastKlineTime = last.time
    renderedCount = exness.klines.length
    fullLoaded = true
    return
  }

  if (last.time !== lastKlineTime && exness.klines.length >= 2) {
    const prev = exness.klines[exness.klines.length - 2]
    candleSeries.update({
      time: prev.time,
      open: prev.open,
      high: prev.high,
      low: prev.low,
      close: prev.close,
    })
    volumeSeries.update({
      time: prev.time,
      value: prev.volume,
      color: prev.close >= prev.open ? 'rgba(34,197,94,0.3)' : 'rgba(244,63,94,0.3)',
    })
    if (prev.ema20 != null) ema20Series?.update({ time: prev.time, value: prev.ema20 })
    if (prev.ema50 != null) ema50Series?.update({ time: prev.time, value: prev.ema50 })
    if (prev.boll_upper != null) bollUpSeries?.update({ time: prev.time, value: prev.boll_upper })
    if (prev.boll_mid != null) bollMidSeries?.update({ time: prev.time, value: prev.boll_mid })
    if (prev.boll_lower != null) bollLowSeries?.update({ time: prev.time, value: prev.boll_lower })
    if (prev.donchian_upper != null) donUpSeries?.update({ time: prev.time, value: prev.donchian_upper })
    if (prev.donchian_mid != null) donMidSeries?.update({ time: prev.time, value: prev.donchian_mid })
    if (prev.donchian_lower != null) donLowSeries?.update({ time: prev.time, value: prev.donchian_lower })
    if (prev.supertrend != null) superTrendSeries?.update({ time: prev.time, value: prev.supertrend, color: prev.supertrend_dir === 1 ? '#22c55e' : '#f43f5e' })
  }

  candleSeries.update({
    time: last.time,
    open: last.open,
    high: last.high,
    low: last.low,
    close: last.close,
  })
  volumeSeries.update({
    time: last.time,
    value: last.volume,
    color: last.close >= last.open ? 'rgba(34,197,94,0.3)' : 'rgba(244,63,94,0.3)',
  })
  if (last.ema20 != null) ema20Series?.update({ time: last.time, value: last.ema20 })
  if (last.ema50 != null) ema50Series?.update({ time: last.time, value: last.ema50 })
  if (last.boll_upper != null) bollUpSeries?.update({ time: last.time, value: last.boll_upper })
  if (last.boll_mid != null) bollMidSeries?.update({ time: last.time, value: last.boll_mid })
  if (last.boll_lower != null) bollLowSeries?.update({ time: last.time, value: last.boll_lower })
  if (last.donchian_upper != null) donUpSeries?.update({ time: last.time, value: last.donchian_upper })
  if (last.donchian_mid != null) donMidSeries?.update({ time: last.time, value: last.donchian_mid })
  if (last.donchian_lower != null) donLowSeries?.update({ time: last.time, value: last.donchian_lower })
  if (last.donchian_dir != null) {
    dcSeries?.update({
      time: last.time,
      value: Number(last.donchian_dir),
      color: Number(last.donchian_dir) >= 0 ? 'rgba(34,197,94,0.75)' : 'rgba(244,63,94,0.75)',
    })
  }

  if (last.rsi14 != null) rsiSeries?.update({ time: last.time, value: last.rsi14 })
  rsiUpperSeries?.update({ time: last.time, value: 70 })
  rsiLowerSeries?.update({ time: last.time, value: 30 })

  if (last.macd != null) macdSeries?.update({ time: last.time, value: last.macd })
  if (last.macd_signal != null) macdSignalSeries?.update({ time: last.time, value: last.macd_signal })
  if (last.macd_hist != null) {
    macdHistSeries?.update({
      time: last.time,
      value: last.macd_hist,
      color: last.macd_hist >= 0 ? 'rgba(34,197,94,0.55)' : 'rgba(244,63,94,0.55)',
    })
  }

  lastKlineTime = last.time
  applyTradeMarkers()
}

// ── K 线成交标记：策略开仓 B / 平仓 S ─────────────────────────────
const TF_SECONDS = {
  M1: 60, M3: 180, M5: 300, M15: 900, M30: 1800, H1: 3600, H4: 14400, D1: 86400,
}

const _p2 = (n) => String(n).padStart(2, '0')

// bar 的 epoch 是本地时区的整点时间，图表默认按 UTC 渲染，这里统一转本地
function localHHMM(t) {
  const d = new Date(t * 1000)
  return `${_p2(d.getHours())}:${_p2(d.getMinutes())}`
}

function localFullTime(t) {
  const d = new Date(t * 1000)
  return `${d.getFullYear()}-${_p2(d.getMonth() + 1)}-${_p2(d.getDate())} ${_p2(d.getHours())}:${_p2(d.getMinutes())}`
}

function toEpochSec(str) {
  if (!str) return null
  const ms = Date.parse(String(str).replace(' ', 'T'))
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null
}

function applyTradeMarkers() {
  if (!markerPlugin || !candleSeries) return
  const klineTimes = new Set(exness.klines.map((k) => k.time))
  const step = TF_SECONDS[exness.klinesTimeframe] || 300
  // 成交时间未必落在 K 线边界上，向下对齐到所属的那根 bar
  const align = (t) => {
    if (t == null) return null
    const snapped = Math.floor(t / step) * step
    if (klineTimes.has(snapped)) return snapped
    // 兼容时区/边界误差：找最近一根不晚于它的 K 线
    let best = null
    for (const kt of klineTimes) {
      if (kt <= snapped && (best === null || kt > best)) best = kt
    }
    return best
  }

  const out = []
  // 每根 bar 按买入/卖出侧聚合：指标提示与策略成交落在同一根时合并成一条，
  // 否则 lightweight-charts 会把两个标记画在同一位置互相遮挡
  const bars = new Map()
  const bucket = (t) => {
    if (!bars.has(t)) bars.set(t, { buy: [], sell: [] })
    return bars.get(t)
  }

  // 1) 指标买卖提示（后端算好：ST=超级趋势 EMA=均线交叉 RSI=超买超卖 唐奇安多/空=区间突破）
  //    唐奇安文字缩短成 "▲唐多 / ▼唐空"，箭头本身表达方向，窄空间里也不会糊成一片
  const dcLabel = (t) => String(t).replace(/唐奇安多/g, '▲唐多').replace(/唐奇安空/g, '▼唐空')
  if (showInd.value.hints) {
    for (const k of exness.klines) {
      if (k.hints_buy) bucket(k.time).buy.push({ text: dcLabel(k.hints_buy), don: String(k.hints_buy).includes('唐奇安') })
      if (k.hints_sell) bucket(k.time).sell.push({ text: dcLabel(k.hints_sell), don: String(k.hints_sell).includes('唐奇安') })
    }
  }

  // 2) 策略实际成交
  const closes = []
  for (const tr of (showInd.value.trades ? exness.tradeMarks : [])) {
    if (tr.symbol && exness.klinesSymbol && tr.symbol !== exness.klinesSymbol) continue
    const isBuy = String(tr.side).toUpperCase() === 'BUY'
    // 手动单用灰色区分，避免和策略信号混淆
    const isManual = tr.strategy === 'manual'
    const openColor = isManual ? '#94a3b8' : (isBuy ? '#22c55e' : '#f43f5e')

    const openT = align(toEpochSec(tr.open_time))
    if (openT != null) {
      const b = bucket(openT)
      const side = isBuy ? b.buy : b.sell
      side.push({ text: `${isBuy ? 'B' : 'S'} ${tr.volume}`, color: openColor, trade: true })
    }

    if (tr.closed && tr.close_time) {
      const closeT = align(toEpochSec(tr.close_time))
      if (closeT != null) {
        const net = Number(tr.net || 0)
        const win = net >= 0
        closes.push({
          time: closeT,
          // 放在开仓箭头的反侧，避免同一根 K 线上两个标记叠在一起
          position: isBuy ? 'aboveBar' : 'belowBar',
          color: isManual ? '#94a3b8' : (win ? '#22c55e' : '#f43f5e'),
          shape: 'circle',
          text: `${net >= 0 ? '+' : ''}${net.toFixed(2)}`,
          size: 1,
        })
      }
    }
  }

  for (const [time, v] of bars) {
    for (const side of ['buy', 'sell']) {
      const items = v[side]
      if (!items.length) continue
      const isBuy = side === 'buy'
      const trade = items.find((x) => x.trade)
      // 唐奇安信号单独成箭头，用通道同色（粉）区分，方向靠箭头朝向 + 文字
      const don = items.some((x) => x.don)
      out.push({
        time,
        position: isBuy ? 'belowBar' : 'aboveBar',
        color: trade ? trade.color : don ? '#f472b6' : (isBuy ? '#22c55e' : '#f43f5e'),
        // 唐奇安：真金白银的区间突破，给箭头；其他指标提示保持小圆点，避免喧宾夺主
        shape: trade || don ? (isBuy ? 'arrowUp' : 'arrowDown') : 'circle',
        size: trade ? 1.4 : don ? 1.5 : 0.9,
        text: items.map((x) => x.text).join(' · '),
      })
    }
  }
  out.push(...closes)

  // lightweight-charts 要求按时间升序
  out.sort((a, b) => a.time - b.time)
  markerPlugin.setMarkers(out)
}

function startTradeMarkPoll(intervalMs = 20000) {
  stopTradeMarkPoll()
  tradeMarkTimer = setInterval(async () => {
    await exness.loadTradeMarks()
    applyTradeMarkers()
  }, intervalMs)
}

// 成交表独立于持仓快照的兜底刷新：两次持仓快照之间完成一次开平仓、
// 持仓恢复原状时，仅靠 onPositionsChanged 看不到新记录，这里约 20 秒补拉一次。
function startTradeRowsPoll(intervalMs = 20000) {
  stopTradeRowsPoll()
  tradeRowsTimer = setInterval(() => {
    if (props.section !== 'trade') return
    // 走同一请求序号口径：显式换筛选与后台刷新并发时以最后一次为准
    exness.loadTradeRows(tradeDays.value, tradeStrategy.value)
  }, intervalMs)
}

function stopTradeRowsPoll() {
  if (tradeRowsTimer) {
    clearInterval(tradeRowsTimer)
    tradeRowsTimer = null
  }
}

// 持仓变化（开仓/平仓）时立刻刷新成交记录，不必等 20 秒轮询
let posSig = ''
let markRefreshTimer = null
function onPositionsChanged(list) {
  const sig = list.map((p) => `${p.ticket}:${p.volume}`).sort().join(',')
  if (sig === posSig) return
  posSig = sig
  if (markRefreshTimer) return
  markRefreshTimer = setTimeout(async () => {
    markRefreshTimer = null
    await exness.loadTradeMarks(3, true)   // 跳过后端缓存，立刻拿到新成交
    applyTradeMarkers()
    if (props.section === 'trade') {
      exness.loadTradeRows(tradeDays.value, tradeStrategy.value)
    }
  }, 600)
}

function stopTradeMarkPoll() {
  if (tradeMarkTimer) {
    clearInterval(tradeMarkTimer)
    tradeMarkTimer = null
  }
  if (markRefreshTimer) {
    clearTimeout(markRefreshTimer)
    markRefreshTimer = null
  }
}

async function changeTimeframe(tf) {
  exness.klinesTimeframe = tf
  fullLoaded = false
  lastKlineTime = null
  await exness.loadKlines()
  await exness.loadSignal()
  startTickWs()
}

async function selectExnessSymbol(symbol) {
  exness.klinesSymbol = symbol
  exness.tradeSymbol = symbol
  fullLoaded = false
  lastKlineTime = null
  await exness.refreshAll()
  startTickWs()
}

async function openStrategyLogs(name) {
  await exness.loadStrategyLogs(name, 120)
  strategyLogsVisible.value = true
  stopLogsPoll()
  // 日志跟随刷新，否则点开后就停在那一段，看起来像卡死
  logsTimer = setInterval(() => { exness.loadStrategyLogs(name, 120) }, 5000)
}

function closeStrategyLogs() {
  strategyLogsVisible.value = false
  stopLogsPoll()
}

async function jumpToSymbol(symbol) {
  await selectExnessSymbol(symbol)
  try {
    document.querySelector('.kline-container')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch {
    // ignore
  }
}

// 持仓策略标签配色：一眼区分各策略来源
function strategyTagClass(name) {
  return {
    gold_trade: 'tag-gold',
    gold_box_hedge: 'tag-box',
    gold_donchian: 'tag-don',
    gold_score_gate: 'tag-score',
    gold_trade_guard: 'tag-guard',
    causal_law: 'tag-causal',
    grid: 'tag-grid',
    btc_trade: 'tag-btc',
    btc_scalp: 'tag-btc',
  }[name] || 'tag-other'
}

watch(
  () => exness.klines,
  () => {
    applyData()
  },
  { flush: 'post' }
)

let klineTimer = null
let logsTimer = null

function stopLogsPoll() {
  if (logsTimer) {
    clearInterval(logsTimer)
    logsTimer = null
  }
}

function startKlinePoll(intervalMs = 1000) {
  stopKlinePoll()
  klineTimer = setInterval(async () => {
    await exness.loadKlines({ silent: true })
  }, intervalMs)
}

function stopKlinePoll() {
  if (klineTimer) {
    clearInterval(klineTimer)
    klineTimer = null
  }
}

let tickWs = null
let tickReconnectTimer = null

// ── K 线指标显示开关（记住用户选择） ──────────────────────────────
const INDICATOR_OPTIONS = [
  { key: 'ema', label: 'EMA20/50', hint: '趋势均线' },
  { key: 'boll', label: 'BOLL(20,2)', hint: '波动区间' },
  { key: 'st', label: 'SuperTrend', hint: '趋势翻转线' },
  { key: 'don', label: '唐奇安通道', hint: '20 根最高/最低轨道' },
  { key: 'rsi', label: 'RSI 子图', hint: '超买超卖（30/70）' },
  { key: 'macd', label: 'MACD 子图', hint: '动能（12,26,9）' },
  { key: 'dc', label: '唐奇安多空子图', hint: '红=空头状态，绿=多头状态' },
  { key: 'trades', label: '策略买卖点', hint: 'B/S 开仓与平仓盈亏' },
  { key: 'hints', label: '指标买卖提示', hint: 'ST/EMA/RSI/唐奇安的提示点' },
]
const IND_STORAGE_KEY = 'exness_kline_indicators_v1'
const DEFAULT_IND = Object.fromEntries(INDICATOR_OPTIONS.map((o) => [o.key, true]))

function loadIndicatorPrefs() {
  const out = { ...DEFAULT_IND }
  try {
    const raw = JSON.parse(localStorage.getItem(IND_STORAGE_KEY) || '{}')
    for (const opt of INDICATOR_OPTIONS) {
      if (typeof raw[opt.key] === 'boolean') out[opt.key] = raw[opt.key]
    }
  } catch {
    // 坏数据就用默认
  }
  return out
}

const showInd = ref(loadIndicatorPrefs())
const selectedIndicatorCount = computed(() => Object.values(showInd.value).filter(Boolean).length)

function saveIndicatorPrefs() {
  try {
    localStorage.setItem(IND_STORAGE_KEY, JSON.stringify(showInd.value))
  } catch {
    // 隐私模式下写不了，忽略
  }
}

// 隐藏子图后容器宽度变 0，重新显示时必须重设宽度再 fitContent，否则坐标轴会错位
function syncPaneWidth(chartRef, chartInstance) {
  if (!chartInstance) return
  const el = chartRef?.value
  if (!el || !el.clientWidth) return
  chartInstance.applyOptions({ width: el.clientWidth })
  chartInstance.timeScale().fitContent()
}

function applyIndicatorVisibility() {
  const v = showInd.value
  const set = (series, on) => series?.applyOptions({ visible: on })
  set(ema20Series, v.ema)
  set(ema50Series, v.ema)
  set(bollUpSeries, v.boll)
  set(bollMidSeries, v.boll)
  set(bollLowSeries, v.boll)
  set(superTrendSeries, v.st)
  set(donUpSeries, v.don)
  set(donMidSeries, v.don)
  set(donLowSeries, v.don)
  // 子图要等 v-show 生效后才有宽度
  nextTick(() => {
    if (v.rsi) syncPaneWidth(rsiChartEl, rsiChart)
    if (v.macd) syncPaneWidth(macdChartEl, macdChart)
    if (v.dc) syncPaneWidth(dcChartEl, dcChart)
  })
  applyTradeMarkers()
}

function toggleIndicator(key) {
  showInd.value = { ...showInd.value, [key]: !showInd.value[key] }
  saveIndicatorPrefs()
  applyIndicatorVisibility()
}

function setAllIndicators(on) {
  showInd.value = Object.fromEntries(INDICATOR_OPTIONS.map((opt) => [opt.key, on]))
  saveIndicatorPrefs()
  applyIndicatorVisibility()
}

// 数据新鲜度：WS 每 100ms 推一次持仓，超过 8 秒没消息说明连接已断（休眠/切网时 onclose 可能不触发）
const wsLastTickAt = ref(0)
const nowMs = ref(Date.now())
const ticksStale = computed(
  () => wsLastTickAt.value > 0 && nowMs.value - wsLastTickAt.value > 8000,
)
const syncText = computed(() => {
  if (ticksStale.value) {
    const sec = Math.round((nowMs.value - wsLastTickAt.value) / 1000)
    return `实时推送中断 ${sec}s，正在重连…`
  }
  if (!wsLastTickAt.value) return '同步中…'
  return `已同步 ${new Date(wsLastTickAt.value).toLocaleTimeString('zh-CN', { hour12: false })}`
})

let posFallbackTimer = null
let tickWatchdogTimer = null
let clockTimer = null

function startRealtimeGuards() {
  stopRealtimeGuards()
  clockTimer = setInterval(() => { nowMs.value = Date.now() }, 1000)
  // 看门狗：8 秒没有推送就强制重建连接
  tickWatchdogTimer = setInterval(() => {
    if (!wsLastTickAt.value) return
    if (Date.now() - wsLastTickAt.value > 8000) {
      wsLastTickAt.value = Date.now()   // 避免每次看门狗都重连
      startTickWs()
    }
  }, 5000)
  // 兜底：每 10 秒用 REST 校准一次持仓，推送丢了也不会停在旧数据
  posFallbackTimer = setInterval(() => {
    exness.loadPositions()
  }, 10000)
}

function stopRealtimeGuards() {
  for (const t of [posFallbackTimer, tickWatchdogTimer, clockTimer]) {
    if (t) clearInterval(t)
  }
  posFallbackTimer = null
  tickWatchdogTimer = null
  clockTimer = null
}

function startTickWs() {
  stopTickWs()
  if (tickReconnectTimer) {
    clearTimeout(tickReconnectTimer)
    tickReconnectTimer = null
  }
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const url = `${proto}://${window.location.host}/ws/exness/tick?symbol=${encodeURIComponent(exness.klinesSymbol)}&timeframe=${encodeURIComponent(exness.klinesTimeframe)}`
  tickWs = new WebSocket(url)

  tickWs.onmessage = (evt) => {
    try {
      const payload = JSON.parse(evt.data)
      if (payload?.type !== 'tick') return
      wsLastTickAt.value = Date.now()

      // tick 只负责 K 线 / 账户 / 成交标记。网格监控数据只由 /ws/exness/grid
      // 与 /api/grid/status 写入 gridStatus——两条流口径不同（全部持仓 vs 仅网格
      // magic），此前每 100ms 互相覆盖 positions，导致持仓表格行数反复横跳（闪烁）。

      const bar = payload.last_bar
      if (!bar || !candleSeries) return

      candleSeries.update({ time: bar.time, open: bar.open, high: bar.high, low: bar.low, close: bar.close })
      volumeSeries.update({
        time: bar.time,
        value: bar.volume,
        color: bar.close >= bar.open ? 'rgba(34,197,94,0.3)' : 'rgba(244,63,94,0.3)',
      })
      if (bar.ema20 != null) ema20Series?.update({ time: bar.time, value: bar.ema20 })
      if (bar.ema50 != null) ema50Series?.update({ time: bar.time, value: bar.ema50 })
      if (bar.boll_upper != null) bollUpSeries?.update({ time: bar.time, value: bar.boll_upper })
      if (bar.boll_mid != null) bollMidSeries?.update({ time: bar.time, value: bar.boll_mid })
      if (bar.boll_lower != null) bollLowSeries?.update({ time: bar.time, value: bar.boll_lower })
      if (bar.donchian_upper != null) donUpSeries?.update({ time: bar.time, value: bar.donchian_upper })
      if (bar.donchian_mid != null) donMidSeries?.update({ time: bar.time, value: bar.donchian_mid })
      if (bar.donchian_lower != null) donLowSeries?.update({ time: bar.time, value: bar.donchian_lower })
      if (bar.rsi14 != null) rsiSeries?.update({ time: bar.time, value: bar.rsi14 })
      if (bar.macd != null) macdSeries?.update({ time: bar.time, value: bar.macd })
      if (bar.macd_signal != null) macdSignalSeries?.update({ time: bar.time, value: bar.macd_signal })
      if (bar.macd_hist != null) {
        macdHistSeries?.update({
          time: bar.time,
          value: bar.macd_hist,
          color: bar.macd_hist >= 0 ? 'rgba(34,197,94,0.55)' : 'rgba(244,63,94,0.55)',
        })
      }

      const brief = payload.account_brief
      if (brief) {
        if (exness.account) {
          exness.account.balance = brief.balance
          exness.account.equity = brief.equity
          exness.account.margin = brief.margin
          exness.account.margin_free = brief.margin_free
          exness.account.updated_at = brief.updated_at
        }

        // 注意：不要再写 gridStatus。账户卡片走 exness.account，
        // 网格卡片的余额/净值/更新时间统一由 grid 数据流提供。
      }

      if (Array.isArray(payload.positions)) {
        exness.positions = payload.positions
        onPositionsChanged(payload.positions)
        // 这里的 positions 是「全部策略持仓」，仅用于 K 线成交标记；
        // 网格持仓列表必须由 gridStatus.positions（仅网格 magic）提供，切勿混写。
      }
    } catch {
      // ignore
    }
  }

  tickWs.onerror = () => {
    // 实时模式：不中断，直接重连（不再回退惰性轮询）
    if (!tickReconnectTimer) {
      tickReconnectTimer = setTimeout(() => {
        tickReconnectTimer = null
        startTickWs()
      }, 800)
    }
  }

  tickWs.onclose = () => {
    // 断线自动重连，恢复实时价格
    if (!tickReconnectTimer) {
      tickReconnectTimer = setTimeout(() => {
        tickReconnectTimer = null
        startTickWs()
      }, 1500)
    }
  }
}

function stopTickWs() {
  if (tickReconnectTimer) {
    clearTimeout(tickReconnectTimer)
    tickReconnectTimer = null
  }
  if (tickWs) {
    tickWs.close()
    tickWs = null
  }
}

function handleScrollForFloatingPositions() {
  const scrolled = window.scrollY + window.innerHeight
  const total = document.documentElement.scrollHeight
  // 距离底部 40px 内视为到底
  showFloatingPositions.value = (total - scrolled) > 40
}

onMounted(async () => {
  // 总览只启动概览和网格数据；行情页再拉 K 线/信号，成交图标由行情页按需读取。
  const overviewOnly = props.section === 'overview'
  if (overviewOnly) {
    await Promise.all([
      exness.loadAccount(),
      exness.loadPositions(),
      exness.loadGridStatus(),
      exness.loadStrategies(),
      exness.loadHealth(),
    ])
  } else {
    await exness.refreshAll()
  }
  // 图表只在「行情」页初始化：其他页面 K 线容器是隐藏的，宽度为 0，
  // 直接建图会得到 0 宽的画布
  if (props.section === 'market') {
    initChart()
    applyIndicatorVisibility()
  }
  if (props.section === 'trade') exness.loadTradeRows(tradeDays.value, tradeStrategy.value)
  if (props.section === 'market') {
    await exness.loadTradeMarks()   // 成交记录 → K 线 B/S 标记
    applyTradeMarkers()
    startTradeMarkPoll(20000)
  }
  if (props.section === 'trade') {
    startTradeRowsPoll(20000)
  }
  exness.startGridWs() // 实时推送
  exness.startHealthPoll(12000) // E3：健康状态 12s 轮询（refreshAll 已先拉一次）
  startTickWs() // 官方MT5 SDK tick驱动
  startRealtimeGuards()
  startKlinePoll(5000) // 仅做兜底，不参与实时价格展示

  handleScrollForFloatingPositions()
  window.addEventListener('scroll', handleScrollForFloatingPositions, { passive: true })
})

// 切到行情页时才建图；已经建过则重新铺满视图（隐藏时容器宽度为 0，尺寸会失真）
watch(
  () => props.section,
  async (s) => {
    if (s === 'trade') {
      // 进交易页按当前筛选拉一次成交记录，并启动成交表兜底刷新
      exness.loadTradeRows(tradeDays.value, tradeStrategy.value)
      startTradeRowsPoll(20000)
      return
    }
    // 离开交易页：清理成交表刷新任务，避免后台无谓请求/覆盖
    stopTradeRowsPoll()
    if (s !== 'market') return
    await nextTick()
    if (!chart) {
      initChart()
      applyIndicatorVisibility()
      applyTradeMarkers()
    } else {
      chart.applyOptions({ width: chartEl.value?.clientWidth || 0 })
      rsiChart?.applyOptions({ width: rsiChartEl.value?.clientWidth || 0 })
      macdChart?.applyOptions({ width: macdChartEl.value?.clientWidth || 0 })
      dcChart?.applyOptions({ width: dcChartEl.value?.clientWidth || 0 })
      resetView()
    }
  },
)

onBeforeUnmount(() => {
  if (chart) { chart.remove(); chart = null }
  if (rsiChart) { rsiChart.remove(); rsiChart = null }
  if (macdChart) { macdChart.remove(); macdChart = null }
  if (dcChart) { dcChart.remove(); dcChart = null }
  window.removeEventListener('scroll', handleScrollForFloatingPositions)
  stopTickWs()
  stopRealtimeGuards()
  stopKlinePoll()
  stopLogsPoll()
  stopTradeMarkPoll()
  stopTradeRowsPoll()
  exness.stopGridWs()
  exness.stopGridPoll()
  exness.stopHealthPoll()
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
.indicator-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin: 8px 0 12px;
}
.legend-title {
  font-size: 12px;
  color: #94a3b8;
}
.legend-chip {
  padding: 4px 8px;
  border-radius: 999px;
  font-size: 12px;
  border: 1px solid #334155;
  background: #0b1220;
  color: #cbd5e1;
}
.legend-chip.ema { border-color: rgba(56, 189, 248, 0.5); color: #7dd3fc; }
.legend-chip.rsi { border-color: rgba(34, 197, 94, 0.5); color: #86efac; }
.legend-chip.macd { border-color: rgba(168, 85, 247, 0.5); color: #d8b4fe; }
.legend-chip.boll { border-color: rgba(245, 158, 11, 0.5); color: #fcd34d; }
.legend-chip.don { border-color: rgba(244, 114, 182, 0.55); color: #f9a8d4; }
.legend-chip.don-signal { border-color: rgba(244, 114, 182, 0.75); color: #fbcfe8; background: rgba(244, 114, 182, 0.1); }
.don-nums { margin-left: 6px; font-weight: 600; font-variant-numeric: tabular-nums; color: #fbcfe8; }
.legend-chip.trade-buy { border-color: rgba(34, 197, 94, 0.6); color: #4ade80; }
.legend-chip.trade-sell { border-color: rgba(244, 63, 94, 0.6); color: #fb7185; }
.legend-chip.trade-close { border-color: rgba(148, 163, 184, 0.5); color: #cbd5e1; }
.legend-chip.hint { border-color: rgba(148, 163, 184, 0.35); color: #cbd5e1; }
.legend-note { flex-basis: 100%; font-style: normal; font-size: 11px; color: #64748b; margin: 2px 0 0 2px; }
.indicator-state { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 6px 0 2px; }
.state-title { font-size: 12px; color: #94a3b8; }
.state-chip {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  color: #cbd5e1;
  background: rgba(148, 163, 184, 0.08);
  white-space: nowrap;
}
.state-chip b { font-weight: 600; }
.state-chip.buy { border-color: rgba(34, 197, 94, 0.55); color: #4ade80; background: rgba(34, 197, 94, 0.1); }
.state-chip.sell { border-color: rgba(244, 63, 94, 0.55); color: #fb7185; background: rgba(244, 63, 94, 0.1); }
.state-chip.neutral { color: #94a3b8; }
.ui-tag { margin-left: 8px; padding: 0 5px; border-radius: 4px; font-size: 10px; font-weight: 400; color: #64748b; border: 1px solid rgba(148,163,184,0.35); vertical-align: middle; }
.reset-view { margin-left: 10px; padding: 2px 8px; font-size: 11px; font-weight: 400; color: #94a3b8; background: rgba(148,163,184,0.08); border: 1px solid rgba(148,163,184,0.3); border-radius: 5px; cursor: pointer; vertical-align: middle; }
.reset-view:hover { color: #e2e8f0; border-color: rgba(148,163,184,0.6); }
.dc-list { margin-top: 2px; }
.dc-list .state-chip b { font-variant-numeric: tabular-nums; letter-spacing: 0.2px; }
.sig-note { font-style: normal; font-size: 11px; color: #64748b; }
.ohlc-hover {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 10px;
  margin-bottom: 8px;
  border: 1px solid rgba(148,163,184,0.25);
  border-radius: 8px;
  background: rgba(15,23,42,0.6);
  font-size: 12px;
  color: #cbd5e1;
}
.kline-container { width: 100%; border-radius: 8px; overflow: hidden; margin-bottom: 10px; }
.indicator-container { width: 100%; border-radius: 8px; overflow: hidden; margin-top: 8px; }
.pane-wrap { position: relative; }
.pane-tag { position: absolute; left: 10px; top: 14px; z-index: 2; font-size: 11px; color: #94a3b8; pointer-events: none; }
.kline-loading { text-align: center; padding: 40px 0; color: #94a3b8; }
.symbol-link {
  border: none;
  background: transparent;
  color: #38bdf8;
  cursor: pointer;
  padding: 0;
  text-decoration: underline;
  font-size: 13px;
}
.symbol-link:hover { color: #7dd3fc; }

.indicator-picker {
  margin: 10px 0 12px;
  padding: 12px;
  border: 1px solid rgba(56, 189, 248, 0.28);
  border-radius: 10px;
  background: rgba(14, 165, 233, 0.05);
}
.picker-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 10px; }
.picker-head > div:first-child { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.picker-head strong { font-size: 14px; color: #e2e8f0; }
.picker-head span { font-size: 12px; color: #7dd3fc; }
.picker-actions { display: flex; gap: 6px; }
.picker-actions button {
  padding: 3px 10px; font-size: 12px; cursor: pointer; color: #cbd5e1;
  border: 1px solid rgba(148, 163, 184, 0.35); border-radius: 6px; background: transparent;
}
.picker-actions button:hover { border-color: #38bdf8; color: #7dd3fc; }
.picker-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.picker-option {
  display: grid; grid-template-columns: 18px 1fr; column-gap: 7px; row-gap: 2px;
  align-items: center; padding: 8px 10px; cursor: pointer; user-select: none;
  border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 8px; background: rgba(15, 23, 42, 0.55);
}
.picker-option:hover { border-color: rgba(56, 189, 248, 0.6); }
.picker-option.checked { border-color: rgba(56, 189, 248, 0.65); background: rgba(56, 189, 248, 0.1); }
.picker-option input { width: 16px; height: 16px; margin: 0; cursor: pointer; accent-color: #0ea5e9; }
.picker-option span { font-size: 13px; color: #e2e8f0; }
.picker-option small { grid-column: 2; font-size: 11px; color: #94a3b8; }
.toggle-note { display: block; font-style: normal; font-size: 11px; color: #94a3b8; margin: 10px 0 0; }
@media (max-width: 900px) { .picker-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) { .picker-grid { grid-template-columns: 1fr; } }
.legend-chip.off { opacity: 0.32; text-decoration: line-through; }
.legend-chip.clickable { cursor: pointer; }
.legend-chip.clickable:hover { filter: brightness(1.25); }
.name-sub { display: block; font-size: 11px; color: #64748b; margin-top: 2px; }

/* ── E3：策略「连接/数据」列 ── */
.conn-cell { min-width: 190px; max-width: 320px; font-size: 12px; }
.conn-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.conn-sub {
  display: flex; gap: 10px; flex-wrap: wrap;
  margin-top: 4px; font-size: 11px; color: #94a3b8; font-variant-numeric: tabular-nums;
}
.conn-sub .data-stale { color: #fcd34d; }
.hb-time { color: #64748b; }
.conn-reason {
  margin-top: 3px; font-size: 11px; color: #cbd5e1;
  line-height: 1.4; word-break: break-all;
}
.lock-badge {
  display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 11px;
  color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.55); background: rgba(245, 158, 11, 0.1);
}
.protect-warn {
  margin-top: 4px; padding: 4px 7px; font-size: 11px; line-height: 1.4;
  color: #c4b5fd; border: 1px solid rgba(167, 139, 250, 0.45);
  background: rgba(167, 139, 250, 0.08); border-radius: 6px;
}

/* ── E3：健康状态条 ── */
.health-strip { display: flex; flex-wrap: wrap; gap: 12px 20px; align-items: center; }
.health-item { display: flex; align-items: center; gap: 8px; font-size: 13px; color: #e2e8f0; }
.health-key { font-size: 12px; color: #94a3b8; }
.health-item .mono { font-variant-numeric: tabular-nums; }
.health-note {
  margin: 10px 0 0; padding: 6px 10px; font-size: 12px; line-height: 1.5;
  color: #cbd5e1; border-left: 2px solid rgba(245, 158, 11, 0.7);
  background: rgba(245, 158, 11, 0.07); border-radius: 4px;
}

/* ── E3：手动下单闸门提示 ── */
.trade-block-note {
  margin: 0 0 12px; padding: 8px 12px; font-size: 12px; line-height: 1.5;
  color: #fecdd3; border: 1px solid rgba(244, 63, 94, 0.4);
  background: rgba(244, 63, 94, 0.08); border-radius: 8px;
}
.trade-form .btn-blocked {
  opacity: 0.6; border-color: rgba(148, 163, 184, 0.5);
}
.sync-tip { font-size: 12px; color: #64748b; font-variant-numeric: tabular-nums; }
.sync-tip.warn { color: #fbbf24; }
.positions-scroll-box {
  max-height: 260px;
  overflow: auto;
  border: 1px solid rgba(148,163,184,0.2);
  border-radius: 10px;
}

.trades-scroll-box {
  max-height: 420px;
  overflow: auto;
  border: 1px solid rgba(148,163,184,0.2);
  border-radius: 10px;
}

.trades-scroll-box table { margin: 0; }
.trade-filters { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.trade-filters select { padding: 6px 8px; font-size: 12px; }
.trades-foot { margin: 8px 0 0; font-size: 11px; color: #64748b; }
.trades-scroll-box .mono { font-variant-numeric: tabular-nums; }

.tag-strategy {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  color: #93c5fd;
  border: 1px solid rgba(56,189,248,0.3);
  background: rgba(8,47,73,0.45);
  white-space: nowrap;
}
.tag-strategy.tag-gold   { color: #fcd34d; border-color: rgba(251,191,36,0.35); background: rgba(120,53,15,0.35); }
.tag-strategy.tag-box    { color: #c4b5fd; border-color: rgba(167,139,250,0.35); background: rgba(76,29,149,0.35); }
.tag-strategy.tag-don    { color: #6ee7b7; border-color: rgba(52,211,153,0.35); background: rgba(6,78,59,0.35); }
.tag-strategy.tag-score  { color: #93c5fd; border-color: rgba(147,197,253,0.35); background: rgba(30,58,138,0.35); }
.tag-strategy.tag-guard  { color: #67e8f9; border-color: rgba(103,232,249,0.35); background: rgba(21,78,99,0.35); }
.tag-strategy.tag-causal { color: #f9a8d4; border-color: rgba(244,114,182,0.35); background: rgba(131,24,67,0.35); }
.tag-strategy.tag-grid   { color: #fdba74; border-color: rgba(251,146,60,0.35); background: rgba(124,45,18,0.35); }
.tag-strategy.tag-btc    { color: #fde68a; border-color: rgba(245,158,11,0.45); background: rgba(146,64,14,0.4); }
.tag-strategy.tag-other  { color: #cbd5e1; border-color: rgba(148,163,184,0.35); background: rgba(51,65,85,0.35); }

.positions-scroll-box table {
  margin: 0;
}

.positions-scroll-box::-webkit-scrollbar {
  width: 8px;
  height: 8px;
}

.positions-scroll-box::-webkit-scrollbar-track {
  background: rgba(15,23,42,0.35);
  border-radius: 999px;
}

.positions-scroll-box::-webkit-scrollbar-thumb {
  background: rgba(56,189,248,0.45);
  border-radius: 999px;
}

.positions-scroll-box::-webkit-scrollbar-thumb:hover {
  background: rgba(56,189,248,0.65);
}

.positions-float {
  position: fixed;
  right: 14px;
  top: 120px;
  width: 220px;
  max-height: 56vh;
  overflow: hidden;
  z-index: 30;
  border: 1px solid rgba(56,189,248,0.35);
  border-radius: 12px;
  background: rgba(2, 6, 23, 0.9);
  backdrop-filter: blur(6px);
  box-shadow: 0 8px 24px rgba(2,6,23,0.45);
}

.float-title {
  padding: 10px 12px;
  font-size: 13px;
  color: #bae6fd;
  border-bottom: 1px solid rgba(148,163,184,0.2);
}

.float-list {
  max-height: calc(56vh - 56px);
  overflow: auto;
  padding: 8px 10px;
}

.float-item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  padding: 6px 0;
  border-bottom: 1px dashed rgba(148,163,184,0.18);
  font-size: 12px;
}
.float-row {
  display: grid;
  grid-template-columns: 1fr auto auto;
  align-items: center;
  gap: 8px;
  width: 100%;
}
.float-strategy { font-size: 10px; padding: 0 6px; }

.float-tip {
  padding: 8px 10px;
  font-size: 11px;
  color: #94a3b8;
}
.exness-panel { display: flex; flex-direction: column; gap: 0; }
.updated-at { font-size: 12px; color: #64748b; }
.grid-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 18px;
  margin-top: 8px;
  padding: 8px 12px;
  border-radius: 8px;
  background: rgba(15, 23, 42, 0.6);
  border: 1px solid #1e293b;
  font-size: 13px;
  color: #cbd5e1;
}
.grid-strip .strip-item { white-space: nowrap; }
.grid-strip .mono { font-variant-numeric: tabular-nums; }
.grid-strip .muted { color: #64748b; font-size: 12px; }
.strategy-log-box {
  margin: 0;
  padding: 10px 12px;
  border: 1px solid rgba(148,163,184,0.25);
  border-radius: 8px;
  background: rgba(2,6,23,0.8);
  color: #cbd5e1;
  font-size: 12px;
  line-height: 1.45;
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
}

/* ── 网格监控 ── */
.grid-monitor { border: 1px solid rgba(14,165,233,0.25); }
.grid-dashboard { display: flex; flex-direction: column; gap: 16px; }

.metrics-row {
  display: grid;
  grid-template-columns: repeat(6, minmax(140px, 1fr));
  gap: 10px;
}
.metric-card {
  border-radius: 10px;
  padding: 14px 16px;
  border: 1px solid #1e293b;
  background: rgba(15,23,42,0.6);
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-height: 92px;
  box-sizing: border-box;
}
.metric-label {
  font-size: 11px;
  color: #64748b;
  text-transform: uppercase;
  letter-spacing: .5px;
  min-height: 16px;
}
.metric-value {
  font-size: 20px;
  font-weight: 700;
  color: #e2e8f0;
  line-height: 1.2;
  min-height: 28px;
  white-space: nowrap;
}
.metric-value .unit { font-size: 12px; color: #64748b; margin-left: 2px; }
.metric-sub {
  font-size: 11px;
  color: #64748b;
  min-height: 16px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

@media (max-width: 1400px) {
  .metrics-row { grid-template-columns: repeat(3, minmax(140px, 1fr)); }
}

@media (max-width: 860px) {
  .metrics-row { grid-template-columns: repeat(2, minmax(140px, 1fr)); }
}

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

/* 占位行：持仓/挂单为空时保留结构，避免行数变化导致整块闪烁 */
.placeholder-row td {
  text-align: center;
  padding: 12px 8px;
  color: #475569;
  font-size: 12px;
}
/* 数值等宽：刷新时只变数字、不抖动宽度 */
.grid-table td, .metric-value { font-variant-numeric: tabular-nums; }
</style>

