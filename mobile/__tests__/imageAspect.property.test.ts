/** 图片宽高比纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import {
  MAX_RATIO,
  MIN_RATIO,
  cacheAspectRatio,
  clampRatio,
  clearAspectRatioCache,
  detailImageHeight,
  getCachedAspectRatio,
  ratioFromSize,
} from '../utils/imageAspect'

const finite = (min: number, max: number) =>
  fc.double({ min, max, noNaN: true, noDefaultInfinity: true })

describe('imageAspect 属性测试', () => {
  beforeEach(() => {
    clearAspectRatioCache()
  })

  it('clampRatio 对任意有限数都落在 [MIN_RATIO, MAX_RATIO]', () => {
    fc.assert(
      fc.property(finite(-1e6, 1e6), (ratio) => {
        const out = clampRatio(ratio)
        expect(out).toBeGreaterThanOrEqual(MIN_RATIO)
        expect(out).toBeLessThanOrEqual(MAX_RATIO)
        if (ratio <= 0) {
          expect(out).toBe(0.75)
        } else {
          expect(out).toBe(Math.min(MAX_RATIO, Math.max(MIN_RATIO, ratio)))
        }
      }),
    )
  })

  it('clampRatio 对 NaN / 无穷 / 负数回退默认比例 0.75', () => {
    for (const ratio of [NaN, Infinity, -Infinity, 0, -1]) {
      expect(clampRatio(ratio)).toBe(0.75)
    }
  })

  it('ratioFromSize 对非法尺寸返回 null，对正尺寸返回钳制后的比例', () => {
    fc.assert(
      fc.property(finite(-1e6, 1e6), finite(-1e6, 1e6), (width, height) => {
        const out = ratioFromSize(width, height)
        if (width <= 0 || height <= 0) {
          expect(out).toBeNull()
        } else {
          expect(out).toBe(clampRatio(width / height))
        }
      }),
    )
  })

  it('detailImageHeight 在合法输入下不超过高度上限且至少 1', () => {
    fc.assert(
      fc.property(
        finite(-10, 10),
        finite(-1e4, 1e4),
        finite(-100, 100000),
        (ratio, containerWidth, maxHeight) => {
          const out = detailImageHeight(ratio, containerWidth, maxHeight)
          expect(Number.isFinite(out)).toBe(true)
          expect(out).toBeGreaterThanOrEqual(0)
          const safeMax = Number.isFinite(maxHeight) && maxHeight > 0 ? maxHeight : 0
          if (!Number.isFinite(containerWidth) || containerWidth <= 0) {
            expect(out).toBe(safeMax)
            return
          }
          const r = clampRatio(ratio)
          if (safeMax <= 0) {
            expect(out).toBeCloseTo(containerWidth / r, 6)
            return
          }
          expect(out).toBeGreaterThanOrEqual(1)
          expect(out).toBeLessThanOrEqual(Math.max(1, safeMax))
        },
      ),
    )
  })

  it('缓存写入后再读出一致，非法 uri/比例不写入', () => {
    fc.assert(
      fc.property(
        fc.string({ minLength: 1, maxLength: 24 }),
        finite(-100, 100),
        (uri, ratio) => {
          clearAspectRatioCache()
          cacheAspectRatio(uri, ratio)
          const cached = getCachedAspectRatio(uri)
          if (ratio > 0) {
            expect(cached).toBe(clampRatio(ratio))
          } else {
            expect(cached).toBeUndefined()
          }
        },
      ),
    )
    cacheAspectRatio('', 1.2)
    expect(getCachedAspectRatio('')).toBeUndefined()
    expect(getCachedAspectRatio(null)).toBeUndefined()
  })
})
