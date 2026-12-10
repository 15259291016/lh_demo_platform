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
      <div class="assets-heading">
        <div class="ui-section-title">非零资产（{{ filteredBalances.length }} / {{ account.account.balances_non_zero.length }}）</div>
        <input v-model="assetQuery" class="assets-search" type="search" placeholder="搜索资产，例如 BTC" aria-label="搜索非零资产" />
      </div>
      <div v-if="filteredBalances.length" class="assets-scroll" role="region" aria-label="非零资产列表" tabindex="0">
      <table class="ui-table">
        <thead>
          <tr><th>资产</th><th>可用</th><th>冻结</th></tr>
        </thead>
        <tbody>
          <tr v-for="b in filteredBalances" :key="b.asset">
            <td>{{ b.asset }}</td>
            <td class="ui-mono">{{ b.free }}</td>
            <td class="ui-mono">{{ b.locked }}</td>
          </tr>
        </tbody>
      </table>
      </div>
      <p v-else class="ui-empty">没有匹配的资产</p>
    </template>

    <p v-else-if="account.account && !account.accountError" class="ui-empty">
      当前没有非零资产
    </p>
  </article>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useAccountStore } from '../stores/account'
import { useMarketStore } from '../stores/market'

const account = useAccountStore()
const market = useMarketStore()
const assetQuery = ref('')
const filteredBalances = computed(() => {
  const query = assetQuery.value.trim().toUpperCase()
  return (account.account?.balances_non_zero || []).filter((balance) =>
    String(balance.asset || '').toUpperCase().includes(query),
  )
})

const formatTime = (ms) => {
  if (!ms) return '-'
  return new Date(ms).toLocaleString()
}
</script>

<style scoped>
.assets-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.assets-search { max-width: 220px; padding: 7px 10px; border: 1px solid #475569; border-radius: 6px; background: #0f172a; color: #e2e8f0; }
.assets-scroll { max-height: 280px; overflow: auto; }
.assets-scroll thead th { position: sticky; top: 0; z-index: 1; background: #1e293b; }
</style>
