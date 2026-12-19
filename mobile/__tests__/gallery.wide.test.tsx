/** 宽屏双栏（B 项）：素材库 ≥768dp 时左列表 + 右详情面板；窄屏保持跳详情页。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert } from 'react-native'

const mockPush = jest.fn()

jest.mock('expo-router', () => ({
  useRouter: () => ({ push: mockPush, back: jest.fn(), replace: jest.fn() }),
}))

// 用 mock isWideDetail 控制宽/窄屏，不必碰 RN 的 useWindowDimensions
jest.mock('../utils/layout', () => {
  const actual = jest.requireActual('../utils/layout')
  return { ...actual, isWideDetail: jest.fn() }
})

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    apiClient: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() },
    fetchInspirationPage: jest.fn(),
    rateInspiration: jest.fn(),
    fetchCollections: jest.fn(),
    createCollection: jest.fn(),
    addToCollection: jest.fn(),
    batchFavorite: jest.fn(),
    batchTrash: jest.fn(),
    fetchSimilarInspirations: jest.fn(async () => []),
    fetchTagGroups: jest.fn(async () => []),
  }
})

import GalleryScreen from '../app/(tabs)/index'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  apiClient: { get: jest.Mock; patch: jest.Mock }
  fetchInspirationPage: jest.Mock
  fetchCollections: jest.Mock
  rateInspiration: jest.Mock
}
// eslint-disable-next-line @typescript-eslint/no-var-requires
const layout = require('../utils/layout') as { isWideDetail: jest.Mock }

function makeItem(id: string) {
  return {
    id,
    source_type: 'douyin',
    file_path: `images/${id}.webp`,
    thumbnail_path: `thumbnails/${id}.jpg`,
    media_type: 'image',
    is_favorite: false,
    created_at: '2026-10-01T00:00:00Z',
    tags: [],
    rating: 2,
  }
}

const ITEMS = [makeItem('i1'), makeItem('i2')]

const DETAIL = {
  id: 'i1',
  source_type: 'douyin',
  source_url: null,
  source_author: null,
  source_platform_id: null,
  file_path: 'images/i1.webp',
  thumbnail_path: 'thumbnails/i1.jpg',
  media_type: 'image',
  dominant_colors: '#ccc,#ddd',
  is_favorite: false,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: null,
  tags: [],
  rating: 2,
}

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  layout.isWideDetail.mockReturnValue(true)
  api.fetchInspirationPage.mockResolvedValue({ items: ITEMS, total: 2, page: 1, size: 30 })
  api.fetchCollections.mockResolvedValue([])
  api.rateInspiration.mockResolvedValue(undefined)
  api.apiClient.get.mockImplementation((url: string) => {
    const id = url.split('/').pop() ?? 'i1'
    return Promise.resolve({ data: { ...DETAIL, id } })
  })
  api.apiClient.patch.mockResolvedValue({ data: {} })
  useInspirationStore.setState({
    items: ITEMS as never,
    total: 2,
    page: 1,
    loading: false,
    error: null,
    filter: {},
    sort: 'newest',
    ratingFilter: 'all',
    sourceFilter: 'all',
  })
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('宽屏双栏', () => {
  it('宽屏下右栏先显示引导，不显示任何详情', () => {
    render(<GalleryScreen />)

    expect(screen.getByText('点左侧素材查看详情')).toBeTruthy()
    expect(screen.queryByTestId('detail-stars')).toBeNull()
  })

  it('宽屏点卡片 = 选中进右栏（不跳详情页），右栏加载对应素材详情', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('card-i1'))

    await waitFor(() =>
      expect(api.apiClient.get).toHaveBeenCalledWith('/inspirations/i1'),
    )
    expect(mockPush).not.toHaveBeenCalled()
    // 右栏面板渲染出评分行（detail-stars 是详情面板里的五星条）
    await waitFor(() => expect(screen.getByTestId('detail-stars')).toBeTruthy())
    // 引导文案消失
    expect(screen.queryByText('点左侧素材查看详情')).toBeNull()
  })

  it('宽屏再点另一张卡片：右栏切换到新素材（重新拉详情）', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('card-i1'))
    await waitFor(() => expect(api.apiClient.get).toHaveBeenCalledWith('/inspirations/i1'))

    fireEvent.press(screen.getByTestId('card-i2'))
    await waitFor(() => expect(api.apiClient.get).toHaveBeenCalledWith('/inspirations/i2'))
    expect(mockPush).not.toHaveBeenCalled()
  })

  it('窄屏（非宽屏）：没有右栏引导，点卡片仍跳详情页', async () => {
    layout.isWideDetail.mockReturnValue(false)
    render(<GalleryScreen />)

    expect(screen.queryByText('点左侧素材查看详情')).toBeNull()

    fireEvent.press(screen.getByTestId('card-i1'))

    await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/detail/i1'))
    expect(api.apiClient.get).not.toHaveBeenCalled()
  })
})
