import type * as Api from './adminApi'
export type LotteryPrize = Required<Api.LotteryPrize>
export type LotteryConfig = Omit<Required<Api.LotteryConfig>, 'prizes'> & { prizes: LotteryPrize[] }
export type Lottery = Omit<Api.Lottery, 'config'> & { config: LotteryConfig }
export type LotteryEntry = Api.LotteryEntry
export type LotteryDetail = Omit<Api.LotteryDetail, 'config'> & { config: LotteryConfig }
export const lotteryStates: Record<string, string> = { draft: '草稿', open: '进行中', settling: '结算中', drawn: '已开奖', closed: '已结束', cancelled: '已取消' }
export function entryStates(row: Lottery): Record<string, string> {
  if (row.state === 'cancelled') {
    return row.config.entry_cost
      ? { refunded: '报名积分已退回', refund_pending: '报名积分待退回' }
      : { refunded: '活动已取消' }
  }
  return row.config.mode === 'raffle' && row.state !== 'drawn'
    ? { joined: '已报名' }
    : { won: '已中奖', lost: '未中奖' }
}
export function probability(weight: number, total: number) {
  return total ? (weight / total * 100).toFixed(6).replace(/(\.\d{2}\d*?)0+$/, '$1') + '%' : '—'
}
export function newLottery(source?: LotteryConfig): LotteryConfig {
  return {
    title: source?.title ?? '', description: source?.description ?? '', mode: source?.mode ?? 'raffle',
    entry_cost: source?.entry_cost ?? 0, draw_mode: source?.draw_mode ?? 'manual', ends_at: source?.ends_at ?? 0,
    participant_target: source?.participant_target ?? 10, daily_limit: source?.daily_limit ?? 1,
    prizes: source?.prizes.map(prize => ({ ...prize })) ?? [{ name: '', kind: 'manual', points: 0, quantity: 1, weight: 1 }],
  }
}
export function beijingInput(timestamp: number) {
  return timestamp ? new Date((timestamp + 8 * 3600) * 1000).toISOString().slice(0, 16).replace('T', ' ') : ''
}
