/** 素材库浏览参数与定位参数解析的属性测试（fast-check）。 */

import fc from 'fast-check'
import { beforeEach, describe, expect, it } from 'vitest'
import {
  FOCUS_QUERY_KEY,
  buildBrowseParams,
  parseFocusIds,
  storedBrowsePageSize,
} from '../browseQuery'

describe('browseQuery 属性测试', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('parseFocusIds 去空白去空项、保持顺序且可往返', () => {
    fc.assert(
      fc.property(fc.array(fc.string({ maxLength: 8 }), { maxLength: 12 }), (tokens) => {
        const raw = tokens.join(',')
        const ids = parseFocusIds({ [FOCUS_QUERY_KEY]: raw })
        expect(ids.every((id) => id.length > 0 && id === id.trim())).toBe(true)
        expect(ids).toEqual(
          raw
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean),
        )
        expect(parseFocusIds({ [FOCUS_QUERY_KEY]: ids.join(',') })).toEqual(ids)
      }),
    )
  })

  it('parseFocusIds 非字符串或空白输入返回空数组', () => {
    for (const raw of [undefined, null, 123, ['a'], {}, '   ']) {
      expect(parseFocusIds({ [FOCUS_QUERY_KEY]: raw })).toEqual([])
    }
  })

  it('storedBrowsePageSize 对任意整数偏好钳制在 [1, 200]，非法值回退 50', () => {
    fc.assert(
      fc.property(fc.integer({ min: -1000, max: 10000 }), (n) => {
        localStorage.setItem('masonry-page-size', String(n))
        const value = storedBrowsePageSize()
        expect(Number.isInteger(value)).toBe(true)
        if (n > 0) {
          expect(value).toBe(Math.min(Math.max(n, 1), 200))
        } else {
          expect(value).toBe(50)
        }
      }),
    )
    localStorage.setItem('masonry-page-size', 'abc')
    expect(storedBrowsePageSize()).toBe(50)
    localStorage.removeItem('masonry-page-size')
    expect(storedBrowsePageSize()).toBe(50)
  })

  it('buildBrowseParams 按筛选状态映射参数，all 值不下发', () => {
    const stateArb = fc.record({
      source: fc.option(fc.constantFrom('all', 'douyin', 'generated'), {
        nil: undefined,
      }),
      media: fc.option(fc.constantFrom('all', 'image', 'video'), {
        nil: undefined,
      }),
      status: fc.option(fc.constantFrom('favorites', 'done', 'pending', 'untagged', 'other'), {
        nil: undefined,
      }),
      quality: fc.option(fc.constantFrom('all', 'ai', 'approved', 'rejected'), {
        nil: undefined,
      }),
      tags: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
      color: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
      date_from: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
      date_to: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
      ids: fc.option(fc.string({ minLength: 1 }), { nil: undefined }),
      rating_min: fc.option(fc.constantFrom('0', '3', '5'), { nil: undefined }),
      run_id: fc.option(fc.constantFrom('0', '12'), { nil: undefined }),
      sort: fc.option(fc.constantFrom('newest', 'oldest', 'rating'), {
        nil: undefined,
      }),
    })
    fc.assert(
      fc.property(
        stateArb,
        fc.integer({ min: 1, max: 100 }),
        fc.integer({ min: 1, max: 200 }),
        (state, page, size) => {
          const params = buildBrowseParams(state, page, size)
          expect(params.page).toBe(page)
          expect(params.size).toBe(size)
          expect(params.source_type).toBe(
            state.source && state.source !== 'all' ? state.source : undefined,
          )
          expect(params.media_type).toBe(
            state.media && state.media !== 'all' ? state.media : undefined,
          )
          expect(params.is_favorite).toBe(state.status === 'favorites' ? true : undefined)
          expect(params.analysis_status).toBe(
            state.status === 'done' || state.status === 'pending' ? state.status : undefined,
          )
          expect(params.tag_status).toBe(state.status === 'untagged' ? 'untagged' : undefined)
          expect(params.quality_status).toBe(
            state.quality && state.quality !== 'all' && state.quality !== 'ai'
              ? state.quality
              : undefined,
          )
          expect(params.is_ai_generated).toBe(state.quality === 'ai' ? true : undefined)
          expect(params.rating_min).toBe(state.rating_min ? Number(state.rating_min) : undefined)
          expect(params.generation_run_id).toBe(state.run_id ? Number(state.run_id) : undefined)
          expect(params.sort).toBe(state.sort || 'newest')
        },
      ),
    )
  })
})
