<template>
  <article class="card">
    <div class="ui-card-header">
      <h2>Binance 账户（{{ market.mode === 'mainnet' ? '主网' : '测试网' }}）</h2>
      <div class="ui-head-right">
        <span class="pill health" :class="account.wsConnected ? 'ok' : 'bad'">
          <i class="health-dot" />{{ account.wsConnected ? '实时通道已连接' : '实时通道未连接' }}
        </span>
        <button class="refresh-btn" @click="account.loadAccount">刷新</button>
      </div>
    </div>

    <p v-if="account.accountError" class="error-tip">{{ account.accountError }}</p>

    <div v-if="account.account" class="ui-metrics">
      <div class="ui-metric accent">
        <span class="ui-metric-label">总币种数</span>
        <span class="ui-metric-value ui-mono">{{ account.account.total_asset_count ?? 0 }}</span>
        <span class="ui-metric-sub">账户资产种类</span>
      </div>
      <div class="ui-metric">
        <span class="ui-metric-label">非零币种</span>
        <span class="ui-metric-value ui-mono">{{ account.account.non_zero_asset_count ?? 0 }}</span>
        <span class="ui-metric-sub">当前有余额</span>
      </div>
      <div class="ui-metric" :class="account.account.can_trade ? 'profit' : 'neutral'">
        <span class="ui-metric-label">交易权限</span>
        <span class="ui-metric-value">{{ account.account.can_trade ? '可用' : '不可用' }}</span>
        <span class="ui-metric-sub">{{ account.account.account_type || '-' }}</span>
      </div>
    </div>

    <div v-if="account.account" class="kv">
      <p><span>账户类型</span><b>{{ account.account.account_type || '-' }}</b></p>
      <p><span>Maker 费率</span><b class="ui-mono">{{ account.account.maker_commission }}</b></p>
      <p><span>Taker 费率</span><b class="ui-mono">{{ account.account.taker_commission }}</b></p>
      <p><span>更新时间</span><b class="ui-mono">{{ formatTime(account.account.update_time) }}</b></p>
    </div>

    <template v-if="account.account?.balances_non_zero?.length">
      <div class="ui-section-title">非零资产</div>
      <table class="ui-table">
        <thead>
          <tr><th>资产</th><th>可用</th><th>冻结</th></tr>
        </thead>
        <tbody>
          <tr v-for="b in account.account.balances_non_zero" :key="b.asset">
            <td>{{ b.asset }}</td>
            <td class="ui-mono">{{ b.free }}</td>
            <td class="ui-mono">{{ b.locked }}</td>
          </tr>
        </tbody>
      </table>
    </template>

    <p v-else-if="account.account && !account.accountError" class="ui-empty">
      当前没有非零资产
    </p>
  </article>
</template>

<script setup>
import { useAccountStore } from '../stores/account'
import { useMarketStore } from '../stores/market'

const account = useAccountStore()
const market = useMarketStore()

const formatTime = (ms) => {
  if (!ms) return '-'
  return new Date(ms).toLocaleString()
}
</script>
