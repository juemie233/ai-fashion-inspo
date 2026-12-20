/** browseQuery 筛选/排序映射与本地持久化单测。 */

import { beforeEach, describe, expect, it } from 'vitest'
import {
  buildBrowseParams,
  firstQueryString,
  normalizeBrowseSort,
  normalizeRandomSeed,
  parseBrowsePage,
  storedBrowseMedia,
  storedBrowseSort,
  storedBrowsePageSize,
  MEDIA_STORAGE_KEY,
  SORT_STORAGE_KEY,
  PAGE_SIZE_STORAGE_KEY,
  parseFocusIds,
} from '../browseQuery'

describe('buildBrowseParams · 出图批次反查', () => {
  it('run_id → generation_run_id（数字）；空值不带参数', () => {
    expect(buildBrowseParams({ run_id: '42' }, 1, 50).generation_run_id).toBe(42)
    expect(buildBrowseParams({ run_id: '' }, 1, 50).generation_run_id).toBeUndefined()
    expect(buildBrowseParams({}, 1, 50).generation_run_id).toBeUndefined()
  })
})

describe('buildBrowseParams', () => {
  it('映射分页与基础字段', () => {
    const p = buildBrowseParams({}, 2, 50)
    expect(p.page).toBe(2)
    expect(p.size).toBe(50)
    expect(p.source_type).toBeUndefined()
  })

  it('映射来源/媒体/状态/质量筛选', () => {
    const p = buildBrowseParams(
      { source: 'xiaohongshu', media: 'video', status: 'done', quality: 'approved' },
      1,
      50,
    )
    expect(p.source_type).toBe('xiaohongshu')
    expect(p.media_type).toBe('video')
    expect(p.analysis_status).toBe('done')
    expect(p.quality_status).toBe('approved')
  })

  it('映射标签/颜色/日期筛选', () => {
    const p = buildBrowseParams(
      { tags: '法式,白色', color: '#FF0000', date_from: '2026-01-01', date_to: '2026-02-01' },
      1,
      50,
    )
    expect(p.include_tags).toBe('法式,白色')
    expect(p.dominant_color).toBe('#FF0000')
    expect(p.date_from).toBe('2026-01-01')
    expect(p.date_to).toBe('2026-02-01')
  })

  it('收藏/无标签/疑似 AI 映射为布尔与状态', () => {
    expect(buildBrowseParams({ status: 'favorites' }, 1, 50).is_favorite).toBe(true)
    expect(buildBrowseParams({ status: 'untagged' }, 1, 50).tag_status).toBe('untagged')

    const ai = buildBrowseParams({ quality: 'ai' }, 1, 50)
    expect(ai.is_ai_generated).toBe(true)
    expect(ai.quality_status).toBeUndefined()
  })

  it('all 来源/媒体/质量不传参', () => {
    const p = buildBrowseParams({ source: 'all', media: 'all', quality: 'all' }, 1, 50)
    expect(p.source_type).toBeUndefined()
    expect(p.media_type).toBeUndefined()
    expect(p.quality_status).toBeUndefined()
  })

  it('sort 使用 state.sort，缺失时回退本地持久化', () => {
    expect(buildBrowseParams({ sort: 'tag_count' }, 1, 50).sort).toBe('tag_count')
    expect(buildBrowseParams({}, 1, 50).sort).toBe(storedBrowseSort())
  })

  it('映射 ids 精确过滤（定位跳转），缺失时不传参', () => {
    const p = buildBrowseParams({ ids: 'id1,id2' }, 1, 50)
    expect(p.ids).toBe('id1,id2')
    expect(buildBrowseParams({}, 1, 50).ids).toBeUndefined()
  })

  it('定位模式：focus 转为 ids，详情页浏览上下文不会丢掉定位子集', () => {
    const p = buildBrowseParams({ focus: 'id1, id2,,id3', source: 'douyin' }, 2, 50)
    expect(p).toEqual({ page: 2, size: 50, ids: 'id1,id2,id3' })
  })

  it('随机排序种子映射为 random_seed；非法种子不下发', () => {
    expect(buildBrowseParams({ seed: 'seed_abc-1' }, 1, 50).random_seed).toBe('seed_abc-1')
    expect(buildBrowseParams({ seed: 'bad seed!' }, 1, 50).random_seed).toBeUndefined()
    expect(buildBrowseParams({}, 1, 50).random_seed).toBeUndefined()
  })

  it('非法排序/非数字筛选值回退，不把脏值发给后端', () => {
    expect(buildBrowseParams({ sort: 'not-a-sort' }, 1, 50).sort).toBe('newest')
    expect(buildBrowseParams({ rating_min: 'abc' }, 1, 50).rating_min).toBeUndefined()
    expect(buildBrowseParams({ run_id: 'xyz' }, 1, 50).generation_run_id).toBeUndefined()
  })
})

describe('URL query / 排序归一化工具', () => {
  it('firstQueryString 只取字符串或数组首项字符串', () => {
    expect(firstQueryString('abc')).toBe('abc')
    expect(firstQueryString(['a', 'b'])).toBe('a')
    expect(firstQueryString(['a', 1])).toBe('a')
    expect(firstQueryString(123)).toBe('')
    expect(firstQueryString(undefined)).toBe('')
  })

  it('normalizeBrowseSort 白名单校验，非法值回退 newest', () => {
    expect(normalizeBrowseSort('random')).toBe('random')
    expect(normalizeBrowseSort('rating_asc')).toBe('rating_asc')
    expect(normalizeBrowseSort('bogus')).toBe('newest')
    expect(normalizeBrowseSort(null)).toBe('newest')
  })

  it('parseBrowsePage 只接受正整数，负数/0/非数字回退 1', () => {
    expect(parseBrowsePage('3')).toBe(3)
    expect(parseBrowsePage(2)).toBe(2)
    expect(parseBrowsePage('-5')).toBe(1)
    expect(parseBrowsePage('0')).toBe(1)
    expect(parseBrowsePage('abc')).toBe(1)
    expect(parseBrowsePage('2.5')).toBe(1)
    expect(parseBrowsePage(undefined)).toBe(1)
    expect(parseBrowsePage(['4', '5'])).toBe(4)
  })

  it('normalizeRandomSeed 校验字符集与长度', () => {
    expect(normalizeRandomSeed('abc_123-XYZ')).toBe('abc_123-XYZ')
    expect(normalizeRandomSeed('bad seed')).toBe('')
    expect(normalizeRandomSeed('x'.repeat(65))).toBe('')
    expect(normalizeRandomSeed(undefined)).toBe('')
  })
})

describe('parseFocusIds', () => {
  it('解析逗号分隔的定位 ID，去空去空格', () => {
    expect(parseFocusIds({ focus: 'id1, id2 ,,id3' })).toEqual(['id1', 'id2', 'id3'])
  })

  it('无 focus 参数或为空时返回空数组', () => {
    expect(parseFocusIds({})).toEqual([])
    expect(parseFocusIds({ focus: '' })).toEqual([])
    expect(parseFocusIds({ focus: 123 })).toEqual([])
  })
})

describe('storedBrowseSort / storedBrowseMedia / storedBrowsePageSize', () => {
  beforeEach(() => localStorage.clear())

  it('无持久化时回退默认', () => {
    expect(storedBrowseSort()).toBe('newest')
    expect(storedBrowseMedia()).toBe('all')
    expect(storedBrowsePageSize()).toBe(50)
  })

  it('读取持久化值', () => {
    localStorage.setItem(SORT_STORAGE_KEY, 'random')
    localStorage.setItem(MEDIA_STORAGE_KEY, 'image')
    localStorage.setItem(PAGE_SIZE_STORAGE_KEY, '100')
    expect(storedBrowseSort()).toBe('random')
    expect(storedBrowseMedia()).toBe('image')
    expect(storedBrowsePageSize()).toBe(100)
  })

  it('非法媒体类型回退 all', () => {
    localStorage.setItem(MEDIA_STORAGE_KEY, 'audio')
    expect(storedBrowseMedia()).toBe('all')
  })

  it('非法每页数量回退 50', () => {
    localStorage.setItem(PAGE_SIZE_STORAGE_KEY, 'abc')
    expect(storedBrowsePageSize()).toBe(50)
  })

  it('非法排序偏好回退 newest（避免旧版本脏值导致后端 422）', () => {
    localStorage.setItem(SORT_STORAGE_KEY, 'old-removed-sort')
    expect(storedBrowseSort()).toBe('newest')
  })
})
