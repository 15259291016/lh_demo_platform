<template>
  <article class="card">
    <h2>账户信息（{{ modeLabel }}）</h2>

    <p class="ws-tip" :class="wsConnected ? 'up' : 'down'">
      实时通道：{{ wsConnected ? '已连接' : '未连接（使用手动刷新）' }}
    </p>

    <p v-if="error" class="error-tip">{{ error }}</p>

    <div v-if="account" class="account-summary">
      <div class="summary-item">
        <span>总币种数</span>
        <b>{{ account.total_asset_count ?? 0 }}</b>
      </div>
      <div class="summary-item">
        <span>非零币种</span>
        <b>{{ account.non_zero_asset_count ?? 0 }}</b>
      </div>
      <div class="summary-item">
        <span>可交易</span>
        <b>{{ account.can_trade ? '是' : '否' }}</b>
      </div>
    </div>

    <div v-if="account" class="kv">
      <p><span>账户类型</span><b>{{ account.account_type || '-' }}</b></p>
      <p><span>Maker 费率</span><b>{{ account.maker_commission }}</b></p>
      <p><span>Taker 费率</span><b>{{ account.taker_commission }}</b></p>
      <p><span>更新时间</span><b>{{ formatTime(account.update_time) }}</b></p>
    </div>

    <div v-if="account?.balances_non_zero?.length" class="asset-table-wrap">
      <table class="asset-table">
        <thead>
          <tr>
            <th>资产</th>
            <th>可用</th>
            <th>冻结</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="b in account.balances_non_zero" :key="b.asset">
            <td>{{ b.asset }}</td>
            <td>{{ b.free }}</td>
            <td>{{ b.locked }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <p v-else-if="account && !error" class="empty-tip">当前没有非零资产</p>
  </article>
</template>

<script setup>
const props = defineProps({
  account: Object,
  error: String,
  wsConnected: Boolean,
  modeLabel: String,
})

const formatTime = (ms) => {
  if (!ms) return '-'
  return new Date(ms).toLocaleString()
}
</script>

