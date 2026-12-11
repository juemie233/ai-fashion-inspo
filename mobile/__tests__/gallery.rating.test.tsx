/** 素材库评分入口：评分胶囊（可与收藏叠加）、评分排序、批量打星。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert } from 'react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    apiClient: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() },
    fetchInspirationPage: jest.fn(),
    // rateInspiration 在 actual 模块里闭包引用真实 apiClient，mock apiClient 拦不住它
    rateInspiration: jest.fn(),
    fetchCollections: jest.fn(),
    createCollection: jest.fn(),
    addToCollection: jest.fn(),
    batchFavorite: jest.fn(),
    batchTrash: jest.fn(),
  }
})

import GalleryScreen from '../app/(tabs)/index'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  rateInspiration: jest.Mock
  fetchInspirationPage: jest.Mock
  fetchCollections: jest.Mock
}

function makeItem(over: Record<string, unknown> = {}) {
  return {
    id: 'i1',
    source_type: 'douyin',
    file_path: 'images/a.webp',
    thumbnail_path: 'thumbnails/a.jpg',
    media_type: 'image',
    is_favorite: false,
    created_at: '2026-10-01T00:00:00Z',
    tags: [],
    rating: 0,
    ...over,
  }
}

const ITEMS = [makeItem({ id: 'i1' }), makeItem({ id: 'i2' }), makeItem({ id: 'i3', rating: 4 })]

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  api.fetchInspirationPage.mockResolvedValue({ items: ITEMS, total: 3, page: 1, size: 30 })
  api.fetchCollections.mockResolvedValue([])
  api.rateInspiration.mockResolvedValue(undefined)
  useInspirationStore.setState({
    items: ITEMS as never,
    total: 3,
    page: 1,
    loading: false,
    error: null,
    filter: {},
    sort: 'newest',
    ratingFilter: 'all',
  })
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('评分筛选胶囊', () => {
  it('渲染「≥3 星」「未评分」两个胶囊', () => {
    render(<GalleryScreen />)
    expect(screen.getByText('≥3 星')).toBeTruthy()
    expect(screen.getByText('未评分')).toBeTruthy()
  })

  it('点「≥3 星」带 rating_min=3（与基础筛选叠加，不是替换）', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('rating-filter-gte3'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ rating_min: 3 }),
        'newest',
      ),
    )
  })

  it('「收藏 + ≥3 星」可以同时生效（评分筛选与基础胶囊正交）', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('filter-fav'))
    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ is_favorite: true }),
        'newest',
      ),
    )

    fireEvent.press(screen.getByTestId('rating-filter-gte3'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ is_favorite: true, rating_min: 3 }),
        'newest',
      ),
    )
  })

  it('再点一次当前评分胶囊 = 取消（不带评分条件）', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('rating-filter-unrated'))
    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ unrated: true }),
        'newest',
      ),
    )

    fireEvent.press(screen.getByTestId('rating-filter-unrated'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(1, 30, {}, 'newest'),
    )
  })
})

describe('评分排序', () => {
  it('排序弹层里能选「评分」，请求带 sort=rating', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('sort-button'))
    await waitFor(() => expect(screen.getByTestId('sort-option-rating')).toBeTruthy())
    fireEvent.press(screen.getByTestId('sort-option-rating'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(1, 30, {}, 'rating'),
    )
  })
})

describe('批量打星', () => {
  it('多选后打星：逐条 PATCH，汇总提示并退出多选', async () => {
    render(<GalleryScreen />)

    fireEvent(screen.getByTestId('card-i1'), 'longPress')
    fireEvent.press(screen.getByTestId('card-i2'))
    await waitFor(() => expect(screen.getByText('已选 2 张')).toBeTruthy())

    fireEvent.press(screen.getByTestId('batch-rate'))
    await waitFor(() => expect(screen.getByTestId('rating-sheet')).toBeTruthy())

    // 选 4 星并提交
    fireEvent.press(screen.getByTestId('rating-sheet-stars-4'))
    fireEvent.press(screen.getByTestId('rating-sheet-submit'))

    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledTimes(2))
    expect(api.rateInspiration).toHaveBeenCalledWith('i1', 4)
    expect(api.rateInspiration).toHaveBeenCalledWith('i2', 4)
    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith('已打星', '已更新 2 张'))
    // 提交后退出多选，避免继续误操作
    await waitFor(() => expect(screen.queryByText('已选 2 张')).toBeNull())
  })

  it('选 0 星（不点星直接提交）= 清除评分，按钮文案跟着变', async () => {
    render(<GalleryScreen />)

    fireEvent(screen.getByTestId('card-i1'), 'longPress')
    await waitFor(() => expect(screen.getByText('已选 1 张')).toBeTruthy())

    fireEvent.press(screen.getByTestId('batch-rate'))
    await waitFor(() => expect(screen.getByText('清除评分（1 张）')).toBeTruthy())

    fireEvent.press(screen.getByTestId('rating-sheet-submit'))

    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledWith('i1', 0))
  })

  it('部分失败给「部分成功」提示，不中断其余条目', async () => {
    api.rateInspiration
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('network'))

    render(<GalleryScreen />)

    fireEvent(screen.getByTestId('card-i1'), 'longPress')
    fireEvent.press(screen.getByTestId('card-i2'))
    await waitFor(() => expect(screen.getByText('已选 2 张')).toBeTruthy())

    fireEvent.press(screen.getByTestId('batch-rate'))
    await waitFor(() => expect(screen.getByTestId('rating-sheet')).toBeTruthy())
    fireEvent.press(screen.getByTestId('rating-sheet-stars-5'))
    fireEvent.press(screen.getByTestId('rating-sheet-submit'))

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('部分成功', '已更新 1 张，失败 1 张'),
    )
  })
})
