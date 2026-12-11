/** 评分（0–5 整数，0 = 未评分）在手机端的纯逻辑。
 *
 * 为什么单独成文件：评分筛选要**叠加**在「收藏 / 已标注」这类互斥基础筛选之上
 * （「收藏 + ≥3 星」是常见组合），点星又要支持「再点一次取消」，这些判断散在
 * 页面里很容易写错；抽成纯函数后直接单测，页面只负责调用。
 */

import type { ListFilter } from '../services/api'

/** 评分筛选胶囊的取值（'all' = 不限） */
export type RatingFilterKey = 'all' | 'gte3' | 'unrated'

/** 评分筛选胶囊：与基础筛选正交，可叠加（所以不放 FILTER_OPTIONS 那张互斥表里） */
export const RATING_FILTERS: { key: RatingFilterKey; label: string }[] = [
  { key: 'gte3', label: '≥3 星' },
  { key: 'unrated', label: '未评分' },
]

/** 把评分筛选叠加到基础筛选上（返回新对象，不修改入参） */
export function mergeRatingFilter(base: ListFilter, key: RatingFilterKey): ListFilter {
  const next: ListFilter = { ...base }
  if (key === 'gte3') next.rating_min = 3
  else if (key === 'unrated') next.unrated = true
  return next
}

/** 评分文案：空 / 0 / 非法值一律「未评分」 */
export function ratingLabel(rating: number | null | undefined): string {
  const value = typeof rating === 'number' && Number.isFinite(rating) ? Math.round(rating) : 0
  return value > 0 ? `${Math.min(5, value)} 星` : '未评分'
}

/** 点击第 n 颗星：点当前分值 = 取消（0），否则设为 n（钳制到 0–5） */
export function toggleRating(current: number, n: number): number {
  const value = Number.isFinite(n) ? Math.min(5, Math.max(0, Math.round(n))) : 0
  const currentValue = Number.isFinite(current) ? Math.round(current) : 0
  return currentValue === value ? 0 : value
}

/** 批量打星后的汇总文案（成功 / 部分失败 / 全失败） */
export function summarizeRateResult(
  total: number,
  ok: number,
  failed = 0,
): { title: string; message: string } {
  if (total <= 0) return { title: '没有选中素材', message: '请先选择要打星的素材' }
  if (failed > 0 && ok === 0) {
    return { title: '打星失败', message: `${failed} 张都没能更新，请检查网络后重试` }
  }
  if (failed > 0) {
    return { title: '部分成功', message: `已更新 ${ok} 张，失败 ${failed} 张` }
  }
  return { title: '已打星', message: `已更新 ${ok} 张` }
}
