/** 人物优先评分纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'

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

type BloggerOverrides = Partial<BloggerRatingPriorityItem>

function makeBlogger(
  bloggerId: number,
  overrides: BloggerOverrides = {},
): BloggerRatingPriorityItem {
  return {
    blogger_id: bloggerId,
    name: `博主${bloggerId}`,
    platform: 'douyin',
    avatar_path: null,
    image_count: 10,
    rated_count: 0,
    unrated_count: 10,
    rating_average: null,
    coverage: 0,
    ...overrides,
  }
}

const finiteRating = fc.double({ min: 0, max: 5, noNaN: true, noDefaultInfinity: true })
const finiteAverage = fc.oneof(
  fc.constant(null),
  fc.constant(undefined),
  fc.double({ min: 0, max: 5, noNaN: true, noDefaultInfinity: true }),
)
const bloggerFields = fc.record({
  image_count: fc.integer({ min: 0, max: 50 }),
  rated_count: fc.integer({ min: 0, max: 50 }),
  unrated_count: fc.integer({ min: 0, max: 50 }),
  rating_average: finiteAverage,
  coverage: fc.double({ min: 0, max: 1, noNaN: true, noDefaultInfinity: true }),
})
const bloggers = fc
  .array(bloggerFields, { maxLength: 12 })
  .map((items) => items.map((fields, index) => makeBlogger(index + 1, fields)))

describe('priorityRating 属性测试', () => {
  it('sortPriorityQueue：结果是有序排列、不改入参，且相邻项满足四段比较口径', () => {
    fc.assert(
      fc.property(bloggers, (items) => {
        const before = items.map((item) => item.blogger_id)
        const sorted = sortPriorityQueue(items)
        expect(sorted).toHaveLength(items.length)
        expect(sorted.map((item) => item.blogger_id).sort((a, b) => a - b)).toEqual(
          [...before].sort((a, b) => a - b),
        )
        expect(items.map((item) => item.blogger_id)).toEqual(before)
        const compare = (a: BloggerRatingPriorityItem, b: BloggerRatingPriorityItem) =>
          ratedRatio(a) - ratedRatio(b) ||
          a.rated_count - b.rated_count ||
          a.image_count - b.image_count ||
          a.blogger_id - b.blogger_id
        for (let index = 0; index + 1 < sorted.length; index += 1) {
          expect(compare(sorted[index], sorted[index + 1])).toBeLessThanOrEqual(0)
        }
      }),
    )
  })

  it('sortPriorityQueue：优先未评占比低的博主，占比相同按已评数/图片数/ID', () => {
    const items = [
      makeBlogger(3, { image_count: 4, rated_count: 1, coverage: 0.25 }),
      makeBlogger(1, { image_count: 4, rated_count: 1, coverage: 0.25 }),
      makeBlogger(2, { image_count: 10, rated_count: 2, coverage: 0.2 }),
      makeBlogger(4, { image_count: 5, rated_count: 1, coverage: 0.2 }),
    ]
    expect(sortPriorityQueue(items).map((item) => item.blogger_id)).toEqual([4, 2, 1, 3])
  })

  it('ratedRatio：图片数为 0 按 0 处理，否则为已评/图片数且在 [0, 1]', () => {
    expect(ratedRatio({ image_count: 0, rated_count: 0 })).toBe(0)
    const validCounts = fc
      .integer({ min: 0, max: 50 })
      .chain((imageCount) =>
        fc.integer({ min: 0, max: imageCount }).map((ratedCount) => ({ imageCount, ratedCount })),
      )
    fc.assert(
      fc.property(validCounts, ({ imageCount, ratedCount }) => {
        const ratio = ratedRatio({ image_count: imageCount, rated_count: ratedCount })
        expect(ratio).toBe(imageCount > 0 ? ratedCount / imageCount : 0)
        expect(ratio).toBeGreaterThanOrEqual(0)
        expect(ratio).toBeLessThanOrEqual(1)
      }),
    )
  })

  it('withRatingApplied：已评 +1、未评 -1、均分加权、覆盖率同步且不修改入参', () => {
    fc.assert(
      fc.property(bloggers, finiteRating, (items, rating) => {
        const blogger = items[0] ?? makeBlogger(1)
        const snapshot = { ...blogger }
        const next = withRatingApplied(blogger, rating)
        expect(next).not.toBe(blogger)
        expect(blogger).toEqual(snapshot)
        expect(next.rated_count).toBe(blogger.rated_count + 1)
        expect(next.unrated_count).toBe(Math.max(0, blogger.unrated_count - 1))
        expect(next.coverage).toBe(
          blogger.image_count > 0 ? (blogger.rated_count + 1) / blogger.image_count : 0,
        )
        const expectedAverage =
          ((blogger.rating_average ?? 0) * blogger.rated_count + rating) /
          Math.max(1, blogger.rated_count + 1)
        expect(next.rating_average).toBeCloseTo(expectedAverage, 10)
      }),
    )
  })

  it('withImageRemoved：图片 -1，未评数按 wasRated 决定，覆盖率重算且不修改入参', () => {
    fc.assert(
      fc.property(bloggers, fc.boolean(), (items, wasRated) => {
        const blogger = items[0] ?? makeBlogger(1)
        const snapshot = { ...blogger }
        const next = withImageRemoved(blogger, wasRated)
        const imageCount = Math.max(0, blogger.image_count - 1)
        expect(next).not.toBe(blogger)
        expect(blogger).toEqual(snapshot)
        expect(next.image_count).toBe(imageCount)
        expect(next.unrated_count).toBe(
          wasRated ? blogger.unrated_count : Math.max(0, blogger.unrated_count - 1),
        )
        expect(next.rated_count).toBe(blogger.rated_count)
        expect(next.coverage).toBe(
          imageCount > 0 ? blogger.rated_count / imageCount : 0,
        )
      }),
    )
    // 回归：刚评完星立刻移入垃圾桶，未评数不能减第二次
    const rated = makeBlogger(9, {
      image_count: 3,
      rated_count: 2,
      unrated_count: 1,
      rating_average: 4,
      coverage: 2 / 3,
    })
    const removed = withImageRemoved(rated, true)
    expect(removed.image_count).toBe(2)
    expect(removed.unrated_count).toBe(1)
    expect(removed.coverage).toBe(1)
  })

  it('coveragePercent：0~1 与 0~100 口径兼容、越界夹紧并输出百分数', () => {
    const input = fc.oneof(
      fc.double({ min: -10, max: 200, noNaN: true, noDefaultInfinity: true }),
      fc.constantFrom(null, undefined),
    )
    fc.assert(
      fc.property(input, (raw) => {
        const out = coveragePercent(raw)
        expect(out).toMatch(/^\d+%$/)
        const value = raw ?? 0
        const percent = value > 1 ? value : value * 100
        expect(out).toBe(
          `${Math.round(Math.min(100, Math.max(0, percent)))}%`,
        )
      }),
    )
  })

  it('averageText：无样本或空均分显示 --，有样本保留一位小数', () => {
    const blogger = fc.record({
      rated_count: fc.integer({ min: -2, max: 20 }),
      rating_average: finiteAverage,
    })
    fc.assert(
      fc.property(fc.oneof(fc.constant(null), fc.constant(undefined), blogger), (value) => {
        const expected =
          !value ||
          value.rating_average == null ||
          value.rated_count <= 0
            ? '--'
            : value.rating_average.toFixed(1)
        expect(averageText(value)).toBe(expected)
      }),
    )
  })

  it('queueHint：total<=0 为空；total>loaded 说明仅载入前 N 位', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: -5, max: 200 }),
        fc.integer({ min: 0, max: 200 }),
        (total, loaded) => {
          const out = queueHint(total, loaded)
          if (total <= 0) expect(out).toBe('')
          else if (total > loaded) {
            expect(out).toBe(`共 ${total} 位待评博主（本次载入前 ${loaded} 位）`)
          } else expect(out).toBe(`共 ${total} 位待评博主`)
        },
      ),
    )
  })
})
