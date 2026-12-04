export const STRATEGY_LABELS = {
  gold_trade: '黄金快攻',
  gold_box_hedge: '箱体对冲',
  gold_donchian: '唐奇安严格突破',
  gold_score_gate: '评分门槛实验',
  causal_law: '因果律',
  grid: '顺势网格',
  manual: '手动下单',
  unknown: '未知来源',
}

export function strategyLabel(name) {
  return STRATEGY_LABELS[name] || name || '未知'
}
