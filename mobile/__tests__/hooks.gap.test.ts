/** hooks 补缺：`useInspirations` 单条打分的乐观更新/回滚/防连点 + `useAspectRatio` 默认参数。
 *
 * 既有 `hooks.useInspirations.test.ts` 覆盖列表/筛选/批量/分页/收藏，但 `rateItem`
 * 只被页面测试间接打到，且并发防连点分支（`pendingRateIds.has(id)` 直接返回）未覆盖。
 */

import { act, renderHook } from '@testing-library/react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    apiClient: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
    fetchInspirationPage: jest.fn(),
    batchFavorite: jest.fn(),
    batchTrash: jest.fn(),
    uploadInspirationImage: jest.fn(),
    rateInspiration: jest.fn(),
    loadApiBaseUrl: jest.fn(async () => 'http://127.0.0.1:18888'),
    loadApiKey: jest.fn(async () => ''),
    getApiBaseUrl: jest.fn(() => 'http://127.0.0.1:18888'),
  }
})

import { useInspirationStore } from '../hooks/useInspirations'
import { useAspectRatio } from '../hooks/useAspectRatio'
import { clearAspectRatioCache, getCachedAspectRatio } from '../utils/imageAspect'
import type { Inspiration } from '../services/api'
import { mockedApi } from '../test-utils/mockedApi'

const api = mockedApi()

type StoreState = ReturnType<typeof useInspirationStore.getState>

function item(id: string, rating?: number): Inspiration {
  return {
    id,
    source_type: 'douyin',
    file_path: `images/${id}.webp`,
    media_type: 'image',
    is_favorite: false,
    rating,
    created_at: '2026-12-11T00:00:00Z',
    tags: [],
  }
}

function resetStore(overrides: Partial<StoreState> = {}): void {
  useInspirationStore.setState({
    items: [],
    total: 0,
    page: 1,
    loading: false,
    error: null,
    favoriteRevision: 0,
    filter: {},
    sort: 'newest',
    ...overrides,
  })
}

beforeEach(() => {
  jest.clearAllMocks()
  resetStore()
  clearAspectRatioCache()
})

describe('useInspirations.rateItem 单条打分', () => {
  it('先乐观更新评分，成功后递增版本号（让排序/搜索列表回到页面时刷新）', async () => {
    let resolveRate!: () => void
    api.rateInspiration.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        resolveRate = resolve
      }),
    )
    resetStore({ items: [item('a', 2), item('b', 3)], total: 2 })

    const pending = useInspirationStore.getState().rateItem('a', 4)

    // 请求还没回来，本地已经先变成新评分
    expect(useInspirationStore.getState().items[0].rating).toBe(4)
    expect(useInspirationStore.getState().favoriteRevision).toBe(0)

    resolveRate()
    await pending

    expect(api.rateInspiration).toHaveBeenCalledWith('a', 4)
    expect(useInspirationStore.getState().favoriteRevision).toBe(1)
    expect(useInspirationStore.getState().items.map((i) => i.rating)).toEqual([4, 3])
  })

  it('同一素材打分进行中重复点击只发一次请求（防连点）', async () => {
    let resolveRate!: () => void
    api.rateInspiration.mockReturnValueOnce(
      new Promise<void>((resolve) => {
        resolveRate = resolve
      }),
    )
    resetStore({ items: [item('a', 0)], total: 1 })
    const store = useInspirationStore.getState()

    const first = store.rateItem('a', 3)
    const second = store.rateItem('a', 5)

    expect(api.rateInspiration).toHaveBeenCalledTimes(1)
    expect(api.rateInspiration).toHaveBeenCalledWith('a', 3)
    // 第二次被防连点直接挡掉，不会把乐观值覆盖成 5
    expect(useInspirationStore.getState().items[0].rating).toBe(3)

    resolveRate()
    await Promise.all([first, second])
  })

  it('打分失败回滚到原评分并抛出异常（详情页要提示用户）；失败后可重试', async () => {
    api.rateInspiration
      .mockRejectedValueOnce(new Error('network'))
      .mockResolvedValueOnce(undefined)
    resetStore({ items: [item('a', 2), item('b', 3)], total: 2 })
    const store = useInspirationStore.getState()

    await expect(store.rateItem('a', 5)).rejects.toThrow('network')

    const afterFail = useInspirationStore.getState()
    expect(afterFail.items.map((i) => i.rating)).toEqual([2, 3])
    expect(afterFail.favoriteRevision).toBe(0)

    await store.rateItem('a', 5)

    const afterRetry = useInspirationStore.getState()
    expect(afterRetry.items.map((i) => i.rating)).toEqual([5, 3])
    expect(afterRetry.favoriteRevision).toBe(1)
    expect(api.rateInspiration).toHaveBeenCalledTimes(2)
  })

  it('给不在当前列表里的素材打分：不崩、其余素材不受影响', async () => {
    api.rateInspiration.mockResolvedValueOnce(undefined)
    resetStore({ items: [item('b', 3)], total: 1 })

    await useInspirationStore.getState().rateItem('missing', 4)

    expect(api.rateInspiration).toHaveBeenCalledWith('missing', 4)
    expect(useInspirationStore.getState().items).toEqual([item('b', 3)])
    expect(useInspirationStore.getState().favoriteRevision).toBe(1)
  })
})

describe('useAspectRatio 默认兜底比例', () => {
  it('不传 fallback 时默认 0.8（4:5）；onLoad 后按真实尺寸修正并写缓存', () => {
    const { result } = renderHook(() => useAspectRatio('uri-default'))

    expect(result.current.ratio).toBe(0.8)

    act(() => {
      result.current.onLoad({ source: { width: 1200, height: 600 } })
    })

    expect(result.current.ratio).toBeCloseTo(2)
    expect(getCachedAspectRatio('uri-default')).toBeCloseTo(2)
  })
})
