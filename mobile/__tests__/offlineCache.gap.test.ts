/** 离线缓存（补缺）：脏数据过滤、缺 total 回退、默认参数与存储失败静默。
 *
 * 既有 `offlineCache.test.ts` 覆盖正常读写、过期与损坏；这里补它没打到的分支：
 * 非数组/脏项、缓存里缺 total、非法 JSON 的常用标签、默认 TTL 参数、写入失败静默。
 */

import AsyncStorage from '@react-native-async-storage/async-storage'
import {
  clearOfflineCache,
  isCacheFresh,
  loadGalleryCache,
  loadPopularTags,
  saveGalleryCache,
  savePopularTags,
} from '../utils/offlineCache'
import type { Inspiration } from '../services/api'

function item(id: string): Inspiration {
  return {
    id,
    source_type: 'douyin',
    file_path: `images/${id}.webp`,
    thumbnail_path: null,
    media_type: 'image',
    is_favorite: false,
    created_at: '2026-12-11T00:00:00Z',
    tags: [],
  } as Inspiration
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
})

describe('isCacheFresh 默认参数', () => {
  it('只传 savedAt 时用默认 now 与 7 天 TTL', () => {
    expect(isCacheFresh(Date.now())).toBe(true)
    expect(isCacheFresh(Date.now() - 1000)).toBe(true)
    expect(isCacheFresh(0)).toBe(false)
  })
})

describe('saveGalleryCache 脏数据过滤', () => {
  it('非数组入参、都是脏项时不写缓存', async () => {
    await saveGalleryCache(null as unknown as Inspiration[], 0)
    await saveGalleryCache([null, { file_path: 'x' }] as unknown as Inspiration[], 3)

    expect(await AsyncStorage.getItem('offline:gallery')).toBeNull()
  })

  it('混入脏项时只保留有字符串 id 的素材', async () => {
    await saveGalleryCache(
      [item('a'), null, { id: 123 }, item('b')] as unknown as Inspiration[],
      2,
    )

    const entry = await loadGalleryCache()
    expect(entry?.items.map((i) => i.id)).toEqual(['a', 'b'])
  })
})

describe('loadGalleryCache 结构兜底', () => {
  it('缓存里缺 total 时用 items.length', async () => {
    await AsyncStorage.setItem(
      'offline:gallery',
      JSON.stringify({ savedAt: Date.now(), items: [item('a')] }),
    )

    const entry = await loadGalleryCache()

    expect(entry?.total).toBe(1)
    expect(entry?.items).toHaveLength(1)
  })

  it('items 不是数组时返回 null（不把脏缓存当列表展示）', async () => {
    await AsyncStorage.setItem(
      'offline:gallery',
      JSON.stringify({ savedAt: Date.now(), items: { bad: true } }),
    )

    await expect(loadGalleryCache()).resolves.toBeNull()
  })
})

describe('常用标签缓存边界', () => {
  it('存储内容是非法 JSON 时返回空数组，不抛错', async () => {
    await AsyncStorage.setItem('offline:popular-tags', '{not-json')

    await expect(loadPopularTags()).resolves.toEqual([])
  })

  it('非数组/脏标签项被过滤；保存时只留非空字符串', async () => {
    await savePopularTags(null as unknown as string[])
    expect(await AsyncStorage.getItem('offline:popular-tags')).toBeNull()

    await savePopularTags([null, '', 123, '法式', '通勤'] as unknown as string[])
    expect(await loadPopularTags()).toEqual(['法式', '通勤'])
  })
})

describe('存储失败静默', () => {
  it('写素材库缓存 / 标签缓存 / 清理缓存失败都不抛给页面', async () => {
    ;(AsyncStorage.setItem as jest.Mock).mockRejectedValueOnce(new Error('disk full'))
    await expect(saveGalleryCache([item('a')], 1)).resolves.toBeUndefined()

    ;(AsyncStorage.setItem as jest.Mock).mockRejectedValueOnce(new Error('disk full'))
    await expect(savePopularTags(['法式'])).resolves.toBeUndefined()

    ;(AsyncStorage.multiRemove as jest.Mock).mockRejectedValueOnce(new Error('disk error'))
    await expect(clearOfflineCache()).resolves.toBeUndefined()
  })
})
