/** 评分、来源筛选、链接提取与主色解析纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { dominantColor } from '../utils/dominantColor'
import { extractUrl, looksLikeImageUrl } from '../utils/extractUrl'
import {
  mergeRatingFilter,
  ratingLabel,
  summarizeRateResult,
  toggleRating,
  type RatingFilterKey,
} from '../utils/rating'
import { SOURCE_TYPE_LABELS, sourceLabel } from '../utils/sourceLabel'
import {
  SOURCE_FILTER_OPTIONS,
  mergeSourceFilter,
  sourceFilterLabel,
} from '../utils/sourceFilter'

describe('rating 属性测试', () => {
  it('ratingLabel 只输出 1..5 星或未评分', () => {
    fc.assert(
      fc.property(
        fc.oneof(fc.double({ noNaN: true, noDefaultInfinity: true }), fc.constantFrom(null, undefined)),
        (value) => {
          const out = ratingLabel(value as number | null | undefined)
          expect(out).toMatch(/^([1-5] 星|未评分)$/)
          const num = typeof value === 'number' && Number.isFinite(value) ? Math.round(value) : 0
          if (num > 0) expect(out).toBe(`${Math.min(5, num)} 星`)
          else expect(out).toBe('未评分')
        },
      ),
    )
  })

  it('toggleRating 结果在 0..5 之间，点当前星取消、再点同一星再取消', () => {
    fc.assert(
      fc.property(finiteScore(), finiteScore(), (current, n) => {
        const out = toggleRating(current, n)
        expect(Number.isInteger(out)).toBe(true)
        expect(out).toBeGreaterThanOrEqual(0)
        expect(out).toBeLessThanOrEqual(5)
        const nv = Number.isFinite(n)
          ? Math.min(5, Math.max(0, Math.round(n)))
          : 0
        const cv = Number.isFinite(current) ? Math.round(current) : 0
        if (cv === nv) expect(out).toBe(0)
        else expect(out).toBe(nv)
        if (out > 0) expect(toggleRating(out, n)).toBe(0)
      }),
    )
  })

  it('summarizeRateResult 按成功/部分失败/全失败给出对应标题', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 0, max: 50 }),
        fc.integer({ min: 0, max: 50 }),
        fc.integer({ min: 0, max: 50 }),
        (total, ok, failed) => {
          const out = summarizeRateResult(total, ok, failed)
          expect(out.title.length).toBeGreaterThan(0)
          expect(out.message.length).toBeGreaterThan(0)
          if (total <= 0) {
            expect(out.title).toBe('没有选中素材')
          } else if (failed > 0 && ok === 0) {
            expect(out.title).toBe('打星失败')
            expect(out.message).toContain(`${failed}`)
          } else if (failed > 0) {
            expect(out.title).toBe('部分成功')
            expect(out.message).toContain(`已更新 ${ok} 张`)
            expect(out.message).toContain(`失败 ${failed} 张`)
          } else {
            expect(out.title).toBe('已打星')
            expect(out.message).toContain(`已更新 ${ok} 张`)
          }
        },
      ),
    )
  })
})

function finiteScore() {
  return fc.oneof(
    fc.double({ min: -10, max: 10, noNaN: true, noDefaultInfinity: true }),
    fc.constantFrom(Number.NaN, Infinity, -Infinity),
  )
}

describe('source 属性测试', () => {
  it('sourceLabel 已知类型返回映射，未知类型原样回退', () => {
    const known = new Set(Object.keys(SOURCE_TYPE_LABELS))
    fc.assert(
      fc.property(fc.string(), (type) => {
        const out = sourceLabel(type)
        if (known.has(type)) expect(out).toBe(SOURCE_TYPE_LABELS[type])
        else expect(out).toBe(type)
      }),
    )
    for (const key of ['valueOf', 'toString', 'constructor', '__proto__', 'hasOwnProperty']) {
      expect(sourceLabel(key)).toBe(key)
      expect(sourceFilterLabel(key)).toBe(key)
    }
    expect(sourceLabel(null)).toBe('未知来源')
    expect(sourceLabel({})).toBe('未知来源')
  })

  it('sourceFilterLabel 的 all/空回退全部来源，已知类型映射中文', () => {
    for (const key of [null, undefined, '', 'all'] as const) {
      expect(sourceFilterLabel(key)).toBe('全部来源')
    }
    for (const [key, label] of Object.entries(SOURCE_TYPE_LABELS)) {
      expect(sourceFilterLabel(key)).toBe(label)
    }
  })

  it('mergeSourceFilter 不修改入参，all 保持原值，其它 key 写入 source_type', () => {
    fc.assert(
      fc.property(
        fc.record({ rating_min: fc.option(fc.integer({ min: 0, max: 5 }), { nil: undefined }) }),
        fc.constantFrom<string | undefined>('all', 'douyin', 'generated', ''),
        (base, key) => {
          const snapshot = { ...base }
          const out = mergeSourceFilter(base, key ?? 'all')
          expect(base).toEqual(snapshot)
          if (key && key !== 'all') expect(out.source_type).toBe(key)
          else expect(out.source_type).toBeUndefined()
        },
      ),
    )
    expect(SOURCE_FILTER_OPTIONS[0]).toEqual({ key: 'all', label: '全部来源' })
  })

  it('mergeRatingFilter 不修改入参并正确写入评分条件', () => {
    fc.assert(
      fc.property(
        fc.record({ source_type: fc.option(fc.string(), { nil: undefined }) }),
        fc.constantFrom<RatingFilterKey>('all', 'gte3', 'unrated'),
        (base, key) => {
          const snapshot = { ...base }
          const out = mergeRatingFilter(base, key)
          expect(base).toEqual(snapshot)
          if (key === 'gte3') expect(out.rating_min).toBe(3)
          if (key === 'unrated') expect(out.unrated).toBe(true)
        },
      ),
    )
  })
})

describe('extractUrl / dominantColor 属性测试', () => {
  const chars = (alphabet: string) =>
    fc.array(fc.constantFrom(...alphabet.split('')), { maxLength: 24 }).map((xs) => xs.join(''))
  const fixedChars = (alphabet: string, length: number) =>
    fc
      .array(fc.constantFrom(...alphabet.split('')), {
        minLength: length,
        maxLength: length,
      })
      .map((xs) => xs.join(''))
  const safeUrlArb = fc
    .tuple(
      fc.constantFrom('http://', 'https://'),
      chars('abcdefghijklmnopqrstuvwxyz0123456789').filter((s) => s.length > 0),
      chars('abcdefghijklmnopqrstuvwxyz0123456789/_-='),
    )
    .map(([scheme, host, path]) => `${scheme}${host}.example.com/${path}`)

  it('从中文分享文案里提取 URL 并去掉尾部标点', () => {
    fc.assert(
      fc.property(safeUrlArb, (url) => {
        expect(extractUrl(`看看这个 ${url} 很好看`)).toBe(url)
        expect(extractUrl(`看看这个 ${url}，谢谢`)).toBe(url)
        expect(extractUrl(url)).toBe(url)
      }),
    )
    expect(extractUrl(null)).toBeNull()
    expect(extractUrl('')).toBeNull()
    expect(extractUrl('没有链接的文本')).toBeNull()
  })

  it('looksLikeImageUrl 只对图片扩展名返回 true（可带 query）', () => {
    fc.assert(
      fc.property(
        fc.constantFrom('jpg', 'jpeg', 'png', 'webp', 'gif', 'bmp'),
        fc.option(chars('abc=123&').filter((s) => s.length > 0), { nil: undefined }),
        (ext, query) => {
          const url = `https://example.com/img/photo.${ext}${query ? `?${query}` : ''}`
          expect(looksLikeImageUrl(url)).toBe(true)
        },
      ),
    )
    expect(looksLikeImageUrl('https://example.com/doc.pdf')).toBe(false)
    expect(looksLikeImageUrl(null)).toBe(false)
  })

  it('dominantColor 从任意大小写 6 位色值输出大写，3 位缩写展开', () => {
    fc.assert(
      fc.property(
        fixedChars('0123456789abcdefABCDEF', 6),
        (hex) => {
          expect(dominantColor(`#${hex}`)).toBe(`#${hex.toUpperCase()}`)
          expect(dominantColor(JSON.stringify([`#${hex} 藏青`]))).toBe(
            `#${hex.toUpperCase()}`,
          )
        },
      ),
    )
    const triple = fixedChars('0123456789abcdef', 3)
    fc.assert(
      fc.property(triple, (hex) => {
        const expanded = hex
          .split('')
          .map((c) => c + c)
          .join('')
          .toUpperCase()
        expect(dominantColor(`#${hex}`)).toBe(`#${expanded}`)
      }),
    )
    expect(dominantColor(null)).toBeNull()
    expect(dominantColor('not-a-color')).toBeNull()
    expect(dominantColor('[invalid json')).toBeNull()
  })
})
