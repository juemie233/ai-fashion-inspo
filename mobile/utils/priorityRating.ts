/** 人物优先评分（移植自 Web `usePriorityRating` 的纯函数部分，2026-12-20）。
 *
 * 排序口径与后端 `GET /api/bloggers/rating-priority` 一致（前端再排一次做稳定兜底）：
 * 已评占比升序 → 已评数升序 → 图片素材数升序 → blogger_id 升序。
 */

import type { BloggerRatingPriorityItem } from '../services/api'

/** 已评占比：图片数为 0 时按 0 处理 */
export function ratedRatio(
  item: Pick<BloggerRatingPriorityItem, 'image_count' | 'rated_count'>,
): number {
  return item.image_count > 0 ? item.rated_count / item.image_count : 0
}

/** 优先队列排序（纯函数，不修改入参） */
export function sortPriorityQueue(
  items: readonly BloggerRatingPriorityItem[],
): BloggerRatingPriorityItem[] {
  return [...items].sort(
    (a, b) =>
      ratedRatio(a) - ratedRatio(b) ||
      a.rated_count - b.rated_count ||
      a.image_count - b.image_count ||
      a.blogger_id - b.blogger_id,
  )
}

/** 评分成功后的本地统计：已评 +1、未评 -1、均分/覆盖率同步（返回新对象） */
export function withRatingApplied(
  blogger: BloggerRatingPriorityItem,
  rating: number,
): BloggerRatingPriorityItem {
  const ratedCount = blogger.rated_count + 1
  const prevAverage = blogger.rating_average ?? 0
  const ratingAverage = (prevAverage * blogger.rated_count + rating) / Math.max(1, ratedCount)
  return {
    ...blogger,
    rated_count: ratedCount,
    unrated_count: Math.max(0, blogger.unrated_count - 1),
    rating_average: ratingAverage,
    coverage: blogger.image_count > 0 ? ratedCount / blogger.image_count : 0,
  }
}

/**
 * 移入垃圾桶后的本地统计：图片 -1、未评 -1、覆盖率重算（返回新对象）。
 *
 * wasRated：这张图是否已在本页点过星（rating 已 +1、未评已 -1）。
 * 刚评完 500ms 自动换图前又被移入垃圾桶时，未评数不能减第二次（否则同一张减两次、计数偏小）。
 */
export function withImageRemoved(
  blogger: BloggerRatingPriorityItem,
  wasRated = false,
): BloggerRatingPriorityItem {
  const imageCount = Math.max(0, blogger.image_count - 1)
  const unratedCount = wasRated
    ? blogger.unrated_count
    : Math.max(0, blogger.unrated_count - 1)
  return {
    ...blogger,
    image_count: imageCount,
    unrated_count: unratedCount,
    // 刚评过星的图评分时已把 rated_count +1；删除只影响分母
    coverage: imageCount > 0 ? blogger.rated_count / imageCount : 0,
  }
}

/** 覆盖率展示（后端给 0~1；防御未来改成 0~100 的口径） */
export function coveragePercent(coverage: number | null | undefined): string {
  const value = coverage ?? 0
  const percent = value > 1 ? value : value * 100
  return `${Math.round(Math.min(100, Math.max(0, percent)))}%`
}

/** 平均分展示：没有已评样本显示 -- */
export function averageText(
  blogger:
    | Pick<BloggerRatingPriorityItem, 'rating_average' | 'rated_count'>
    | null
    | undefined,
): string {
  if (!blogger) return '--'
  const average = blogger.rating_average
  if (average == null || blogger.rated_count <= 0) return '--'
  return average.toFixed(1)
}

/** 队列规模提示（后端 total 可能大于本次拉取的条数） */
export function queueHint(queueTotal: number, loadedCount: number): string {
  if (queueTotal <= 0) return ''
  if (queueTotal > loadedCount) {
    return `共 ${queueTotal} 位待评博主（本次载入前 ${loadedCount} 位）`
  }
  return `共 ${queueTotal} 位待评博主`
}
