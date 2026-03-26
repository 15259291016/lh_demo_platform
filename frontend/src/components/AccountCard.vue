<template>
  <article class="card">
    <h2>账户信息（{{ market.mode === 'mainnet' ? '主网' : '测试网' }}）</h2>

    <p class="ws-tip" :class="account.wsConnected ? 'up' : 'down'">
      实时通道：{{ account.wsConnected ? '已连接' : '未连接（使用手动刷新）' }}
    </p>

    <p v-if="account.accountError" class="error-tip">{{ account.accountError }}</p>

    <div v-if="account.account" class="account-summary">
      <div class="summary-item">
        <span>总币种数</span>
        <b>{{ account.account.total_asset_count ?? 0 }}</b>
      </div>
      <div class="summary-item">
        <span>非零币种</span>
        <b>{{ account.account.non_zero_asset_count ?? 0 }}</b>
      </div>
      <div class="summary-item">
        <span>可交易</span>
        <b>{{ account.account.can_trade ? '是' : '否' }}</b>
      </div>
    </div>

    <div v-if="account.account" class="kv">
      <p><span>账户类型</span><b>{{ account.account.account_type || '-' }}</b></p>
      <p><span>Maker 费率</span><b>{{ account.account.maker_commission }}</b></p>
      <p><span>Taker 费率</span><b>{{ account.account.taker_commission }}</b></p>
      <p><span>更新时间</span><b>{{ formatTime(account.account.update_time) }}</b></p>
    </div>

    <div v-if="account.account?.balances_non_zero?.length" class="asset-table-wrap">
      <table class="asset-table">
        <thead>
          <tr><th>资产</th><th>可用</th><th>冻结</th></tr>
        </thead>
        <tbody>
          <tr v-for="b in account.account.balances_non_zero" :key="b.asset">
            <td>{{ b.asset }}</td>
            <td>{{ b.free }}</td>
            <td>{{ b.locked }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <p v-else-if="account.account && !account.accountError" class="empty-tip">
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
