/**
 * 素材 store 的色情标记同步（`setPornographic`）。
 *
 * 12-11 新增：详情页 PATCH `is_pornographic` 后要把结果回写列表缓存与当前详情，
 * 否则返回素材库/人物作品页时仍显示旧的模糊状态（或反过来：取消标记后仍模糊）。
 * 既有测试只断言了列表项；本文件补详情同步、取消标记与无关 id 的边界。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const apiMocks = vi.hoisted(() => ({
  fetchInspirations: vi.fn(),
  fetchInspiration: vi.fn(),
  uploadInspiration: vi.fn(),
  toggleFavorite: vi.fn(),
  updateRating: vi.fn(),
  moveToTrash: vi.fn(),
}))

vi.mock('@/api/inspirations', () => apiMocks)

import { useInspirationsStore } from '@/stores/inspirations'

function item(id: string, isPornographic = false) {
  return { id, is_favorite: false, is_pornographic: isPornographic }
}

function list(items: unknown[]) {
  return { items, total: items.length, page: 1, size: 50 }
}

describe('inspirations store 色情标记同步', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('标记详情对应素材：列表项与当前详情同时更新，其他素材不受影响', async () => {
    apiMocks.fetchInspirations.mockResolvedValue(list([item('a'), item('b')]))
    apiMocks.fetchInspiration.mockResolvedValue({ id: 'a', is_pornographic: false })
    const store = useInspirationsStore()
    await store.load()
    await store.loadDetail('a')

    store.setPornographic('a', true)

    expect(store.items.find((i) => i.id === 'a')?.is_pornographic).toBe(true)
    expect(store.currentDetail?.is_pornographic).toBe(true)
    expect(store.items.find((i) => i.id === 'b')?.is_pornographic).toBe(false)
  })

  it('取消标记：列表与详情都回到 false（不残留旧模糊状态）', async () => {
    apiMocks.fetchInspirations.mockResolvedValue(list([item('a', true)]))
    apiMocks.fetchInspiration.mockResolvedValue({ id: 'a', is_pornographic: true })
    const store = useInspirationsStore()
    await store.load()
    await store.loadDetail('a')

    store.setPornographic('a', false)

    expect(store.items[0].is_pornographic).toBe(false)
    expect(store.currentDetail?.is_pornographic).toBe(false)
  })

  it('素材只在详情里（不在当前列表）：仍同步当前详情', async () => {
    apiMocks.fetchInspirations.mockResolvedValue(list([item('a')]))
    apiMocks.fetchInspiration.mockResolvedValue({ id: 'c', is_pornographic: false })
    const store = useInspirationsStore()
    await store.load()
    await store.loadDetail('c')

    store.setPornographic('c', true)

    expect(store.currentDetail?.is_pornographic).toBe(true)
    // 列表里没有 c，不应误改 a
    expect(store.items[0].is_pornographic).toBe(false)
  })

  it('id 不在列表也不在详情：安全空操作，不抛错', async () => {
    apiMocks.fetchInspirations.mockResolvedValue(list([item('a')]))
    apiMocks.fetchInspiration.mockResolvedValue({ id: 'a', is_pornographic: false })
    const store = useInspirationsStore()
    await store.load()
    await store.loadDetail('a')

    expect(() => store.setPornographic('missing', true)).not.toThrow()
    expect(store.items[0].is_pornographic).toBe(false)
    expect(store.currentDetail?.is_pornographic).toBe(false)
  })
})
