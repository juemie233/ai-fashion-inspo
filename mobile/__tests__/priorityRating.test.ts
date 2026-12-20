/** 人物优先评分纯函数（移植自 Web usePriorityRating）：排序口径与本地统计更新。 */

import type { BloggerRatingPriorityItem } from '../services/api'
import {
  averageText,
  coveragePercent,
  queueHint,
  ratedRatio,
  sortPriorityQueue,
  withImageRemoved,
  withRatingApplied,
} from '../utils/priorityRating'

function blogger(over: Partial<BloggerRatingPriorityItem> & { blogger_id: number }) {
  return {
    name: `博主${over.blogger_id}`,
    platform: 'douyin',
    avatar_path: null,
    image_count: 10,
    rated_count: 0,
    unrated_count: 10,
    rating_average: null,
    coverage: 0,
    ...over,
  } as BloggerRatingPriorityItem
}

describe('sortPriorityQueue（与后端 rating-priority 同口径）', () => {
  it('按已评占比升序；占比相同按已评数、图片数、blogger_id', () => {
    const a = blogger({ blogger_id: 3, image_count: 4, rated_count: 1, coverage: 0.25 })
    const b = blogger({ blogger_id: 1, image_count: 4, rated_count: 1, coverage: 0.25 })
    const c = blogger({ blogger_id: 2, image_count: 10, rated_count: 2, coverage: 0.2 })
    const d = blogger({ blogger_id: 4, image_count: 5, rated_count: 1, coverage: 0.2 })
    const sorted = sortPriorityQueue([a, b, c, d])
    // 占比 0.2：rated_count 相同(2 vs 1? c rated=2、d rated=1) → d(1) 先于 c(2)
    expect(sorted.map((x) => x.blogger_id)).toEqual([4, 2, 1, 3])
  })

  it('不修改入参', () => {
    const items = [
      blogger({ blogger_id: 2, image_count: 10, rated_count: 5, coverage: 0.5 }),
      blogger({ blogger_id: 1, image_count: 10, rated_count: 0, coverage: 0 }),
    ]
    const snapshot = items.map((x) => x.blogger_id)
    sortPriorityQueue(items)
    expect(items.map((x) => x.blogger_id)).toEqual(snapshot)
  })

  it('图片数为 0 时占比按 0 处理（不出现除零）', () => {
    expect(ratedRatio({ image_count: 0, rated_count: 0 })).toBe(0)
    expect(ratedRatio({ image_count: 4, rated_count: 1 })).toBe(0.25)
  })
})

describe('本地统计更新', () => {
  it('withRatingApplied：已评 +1 / 未评 -1 / 均分加权 / 覆盖率同步', () => {
    const b = blogger({
      blogger_id: 1,
      image_count: 4,
      rated_count: 1,
      unrated_count: 3,
      rating_average: 3,
      coverage: 0.25,
    })
    const next = withRatingApplied(b, 5)
    expect(next.rated_count).toBe(2)
    expect(next.unrated_count).toBe(2)
    expect(next.rating_average).toBe(4) // (3*1 + 5) / 2
    expect(next.coverage).toBe(0.5)
    // 入参不被修改
    expect(b.rated_count).toBe(1)
  })

  it('withImageRemoved：图片 -1 / 未评 -1 / 覆盖率重算；不会变负', () => {
    const b = blogger({
      blogger_id: 1,
      image_count: 2,
      rated_count: 1,
      unrated_count: 1,
      rating_average: 4,
      coverage: 0.5,
    })
    const next = withImageRemoved(b)
    expect(next.image_count).toBe(1)
    expect(next.unrated_count).toBe(0)
    expect(next.coverage).toBe(1) // 1 张已评 / 剩余 1 张

    const zero = withImageRemoved(
      blogger({ blogger_id: 2, image_count: 1, rated_count: 0, unrated_count: 0, coverage: 0 }),
    )
    expect(zero.image_count).toBe(0)
    expect(zero.unrated_count).toBe(0)
    expect(zero.coverage).toBe(0)
  })
})

describe('展示函数', () => {
  it('coveragePercent：0~1 口径与 0~100 口径都兼容，越界夹紧', () => {
    expect(coveragePercent(0)).toBe('0%')
    expect(coveragePercent(0.256)).toBe('26%')
    expect(coveragePercent(1)).toBe('100%')
    expect(coveragePercent(50)).toBe('50%')
    expect(coveragePercent(null)).toBe('0%')
  })

  it('averageText：无样本显示 --，有样本一位小数', () => {
    expect(averageText(null)).toBe('--')
    expect(averageText(blogger({ blogger_id: 1, rated_count: 0, rating_average: null }))).toBe('--')
    expect(averageText(blogger({ blogger_id: 1, rated_count: 1, rating_average: 4 }))).toBe('4.0')
    expect(averageText(blogger({ blogger_id: 1, rated_count: 2, rating_average: 4.25 }))).toBe('4.3')
  })

  it('queueHint：total 大于载入条数时说明只载入前 N 位', () => {
    expect(queueHint(0, 0)).toBe('')
    expect(queueHint(3, 3)).toBe('共 3 位待评博主')
    expect(queueHint(100, 10)).toBe('共 100 位待评博主（本次载入前 10 位）')
  })
})

describe('withImageRemoved（刚评过星的图）', () => {
  it('已评过的图再移入垃圾桶：未评数不再减一，图片 -1、覆盖率重算', () => {
    const b = {
      blogger_id: 9,
      name: '博主9',
      platform: 'douyin',
      avatar_path: null,
      image_count: 3,
      rated_count: 2,
      unrated_count: 1,
      rating_average: 4,
      coverage: 2 / 3,
    }
    const next = withImageRemoved(b, true)
    expect(next.image_count).toBe(2)
    expect(next.unrated_count).toBe(1)
    expect(next.coverage).toBe(1) // 2 已评 / 剩余 2 张
  })
})
