/** 智能合集条件序列化纯函数的属性测试（fast-check）。 */

import fc from 'fast-check'
import { describe, expect, it } from 'vitest'

import type { SmartCollectionQuery } from '@/api/collections'
import {
  buildSmartQuery,
  describeSmartQuery,
  hasActiveFilters,
  unsupportedSmartFilterLabels,
  type BrowseFilterState,
} from '../collectionQuery'

const STATUS_LABELS: Record<string, string> = {
  done: '已分析',
  pending: '未分析',
  untagged: '无标签',
}
const QUALITY_LABELS: Record<string, string> = {
  pending: '待审核',
  approved: '已通过',
  rejected: '已拒绝',
  ai: 'AI 标记',
}

const stateArb = fc.record({
  source: fc.constantFrom('all', 'douyin', 'xiaohongshu', ''),
  media: fc.constantFrom('all', 'image', 'video'),
  status: fc.constantFrom('all', 'done', 'pending', 'untagged', 'favorites'),
  quality: fc.constantFrom('all', 'pending', 'approved', 'rejected', 'ai', 'custom'),
  tags: fc.array(fc.string({ maxLength: 8 }), { maxLength: 4 }),
  color: fc.oneof(fc.constant(''), fc.constant('#ffffff')),
  ratingMin: fc.constantFrom('', '0', '1', '3', '5', 'abc', '-1', '2x'),
  keyword: fc.string({ maxLength: 10 }),
})

describe('collectionQuery 属性测试', () => {
  it('unsupportedSmartFilterLabels：按状态/质量/主色调映射，顺序与真源一致', () => {
    fc.assert(
      fc.property(stateArb, (f) => {
        const labels: string[] = []
        const statusLabel = STATUS_LABELS[f.status]
        if (statusLabel) labels.push(statusLabel)
        if (f.quality && f.quality !== 'all') {
          labels.push(QUALITY_LABELS[f.quality] ?? f.quality)
        }
        if (f.color) labels.push('主色调')
        expect(unsupportedSmartFilterLabels(f)).toEqual(labels)
      }),
    )
  })

  it('buildSmartQuery：字段映射、关键词 trim、评分解析与标签 AND 映射与筛选状态一致', () => {
    const mapping = fc.array(
      fc.tuple(fc.string({ maxLength: 8 }), fc.integer({ min: 1, max: 100 })),
      { maxLength: 5 },
    )
    fc.assert(
      fc.property(stateArb, mapping, (f, pairs) => {
        const nameToId = new Map(pairs)
        const resolve = (name: string) => nameToId.get(name)
        const q = buildSmartQuery(f, resolve)
        const expected: SmartCollectionQuery = {}
        if (f.keyword && f.keyword.trim()) expected.keyword = f.keyword.trim()
        if (f.source && f.source !== 'all') expected.source_types = [f.source]
        if (f.media && f.media !== 'all') {
          expected.media_type = f.media as 'image' | 'video'
        }
        if (f.status === 'favorites') expected.is_favorite = true
        const rating = Number.parseInt(f.ratingMin, 10)
        if (!Number.isNaN(rating) && rating > 0) expected.min_rating = rating
        const tagIds = f.tags
          .map((name) => resolve(name))
          .filter((id): id is number => id !== undefined)
        if (tagIds.length > 0) {
          expected.tag_ids = tagIds
          expected.tag_mode = 'and'
        }
        expect(q).toEqual(expected)
      }),
    )
  })

  it('hasActiveFilters：仅空白关键词不激活，不可映射标签/质量/状态/颜色仍算有条件', () => {
    fc.assert(
      fc.property(stateArb, (f) => {
        const q = buildSmartQuery(f, () => undefined)
        const expected =
          !!q.keyword ||
          (q.source_types?.length ?? 0) > 0 ||
          !!q.media_type ||
          q.is_favorite === true ||
          (q.min_rating ?? 0) > 0 ||
          f.tags.length > 0 ||
          (!!f.status && f.status !== 'all') ||
          (!!f.quality && f.quality !== 'all') ||
          !!f.color
        expect(hasActiveFilters(f)).toBe(expected)
      }),
    )
    const base: BrowseFilterState = {
      source: 'all',
      media: 'all',
      status: 'all',
      quality: 'all',
      tags: [],
      color: '',
      ratingMin: '',
      keyword: '   ',
    }
    expect(hasActiveFilters(base)).toBe(false)
    expect(hasActiveFilters({ ...base, tags: ['不存在的标签'] })).toBe(true)
  })

  it('describeSmartQuery：null 返回空串，否则按字段顺序拼接人读摘要', () => {
    const queryArb = fc.oneof(
      fc.constant(null),
      fc.record({
        keyword: fc.oneof(fc.string({ maxLength: 6 }), fc.constant(null)),
        tag_ids: fc.oneof(
          fc.array(fc.integer({ min: 1, max: 20 }), { maxLength: 3 }),
          fc.constant(null),
        ),
        tag_mode: fc.oneof(fc.constantFrom('and' as const, 'or' as const), fc.constant(null)),
        source_types: fc.oneof(
          fc.array(fc.constantFrom('douyin', 'xiaohongshu'), { maxLength: 2 }),
          fc.constant(null),
        ),
        media_type: fc.oneof(
          fc.constantFrom('image' as const, 'video' as const),
          fc.constant(null),
        ),
        is_favorite: fc.oneof(fc.boolean(), fc.constant(null)),
        min_rating: fc.oneof(fc.integer({ min: 0, max: 5 }), fc.constant(null)),
        start_date: fc.oneof(fc.string({ maxLength: 10 }), fc.constant(null)),
        end_date: fc.oneof(fc.string({ maxLength: 10 }), fc.constant(null)),
      }),
    )
    const idToName = (id: number) => (id % 3 === 0 ? `标签${id}` : undefined)
    const sourceLabel = (value: string) => `[${value}]`
    fc.assert(
      fc.property(queryArb, (raw) => {
        const q = raw as SmartCollectionQuery | null
        const out = describeSmartQuery(q, idToName, sourceLabel)
        if (!q) {
          expect(out).toBe('')
          return
        }
        const parts: string[] = []
        if (q.keyword) parts.push(`关键词「${q.keyword}」`)
        const tagNames = (q.tag_ids || [])
          .map(idToName)
          .filter((name): name is string => Boolean(name))
        if (tagNames.length > 0) {
          const joiner = q.tag_mode === 'or' ? ' 或 ' : ' + '
          parts.push(`标签 ${tagNames.join(joiner)}`)
        }
        if (q.source_types?.length) {
          parts.push(q.source_types.map(sourceLabel).join('、'))
        }
        if (q.media_type) parts.push(q.media_type === 'image' ? '图片' : '视频')
        if (q.is_favorite) parts.push('仅收藏')
        if (q.min_rating) parts.push(`${q.min_rating} 星及以上`)
        if (q.start_date || q.end_date) {
          parts.push(`${q.start_date || '…'} ~ ${q.end_date || '…'}`)
        }
        expect(out).toBe(parts.length > 0 ? parts.join(' · ') : '全部素材')
      }),
    )
    expect(
      describeSmartQuery(
        {
          keyword: '法式',
          tag_ids: [3, 6],
          tag_mode: 'and',
          source_types: ['douyin'],
          media_type: 'image',
          is_favorite: true,
          min_rating: 3,
        },
        idToName,
        sourceLabel,
      ),
    ).toBe('关键词「法式」 · 标签 标签3 + 标签6 · [douyin] · 图片 · 仅收藏 · 3 星及以上')
  })
})
