/** 素材库来源筛选（含「AI 生成」）：弹层单选、与收藏/评分叠加、空态文案。 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react-native'
import AsyncStorage from '@react-native-async-storage/async-storage'
import { Alert } from 'react-native'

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
  }
})

import GalleryScreen from '../app/(tabs)/index'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchInspirationPage: jest.Mock
  fetchCollections: jest.Mock
}

function makeItem(over: Record<string, unknown> = {}) {
  return {
    id: 'i1',
    source_type: 'generated',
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

const ITEMS = [makeItem({ id: 'i1' })]

beforeEach(async () => {
  jest.clearAllMocks()
  await AsyncStorage.clear()
  api.fetchInspirationPage.mockResolvedValue({ items: ITEMS, total: 1, page: 1, size: 30 })
  api.fetchCollections.mockResolvedValue([])
  useInspirationStore.setState({
    items: ITEMS as never,
    total: 1,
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

describe('来源筛选入口与弹层', () => {
  it('筛选栏有「来源」入口，点开弹层列出全部来源（含 AI 生成）', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('source-filter-open'))

    await waitFor(() => expect(screen.getByTestId('source-sheet')).toBeTruthy())
    expect(screen.getByText('全部来源')).toBeTruthy()
    expect(screen.getByTestId('source-option-generated')).toBeTruthy()
    // 弹层里「AI 生成」选项（用 within 避开素材卡片上的同文案来源标签）
    expect(
      within(screen.getByTestId('source-option-generated')).getByText('AI 生成'),
    ).toBeTruthy()
  })

  it('选「AI 生成」后带 source_type=generated 重拉第一页，入口显示当前来源', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('source-filter-open'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ source_type: 'generated' }),
        'newest',
      ),
    )
    // 入口胶囊显示当前来源（不再是「来源」）
    await waitFor(() =>
      expect(within(screen.getByTestId('source-filter-open')).getByText('AI 生成')).toBeTruthy(),
    )
  })

  it('「收藏 + AI 生成」可叠加（来源不是替换基础筛选）', async () => {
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

    fireEvent.press(screen.getByTestId('source-filter-open'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ is_favorite: true, source_type: 'generated' }),
        'newest',
      ),
    )
  })

  it('「≥3 星 + AI 生成」可叠加（来源与评分筛选互不覆盖）', async () => {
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

    fireEvent.press(screen.getByTestId('source-filter-open'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ rating_min: 3, source_type: 'generated' }),
        'newest',
      ),
    )
  })

  it('选回「全部来源」后不再带 source_type', async () => {
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('source-filter-open'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))
    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        30,
        expect.objectContaining({ source_type: 'generated' }),
        'newest',
      ),
    )

    fireEvent.press(screen.getByTestId('source-filter-open'))
    await waitFor(() => expect(screen.getByTestId('source-option-all')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-all'))

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(1, 30, {}, 'newest'),
    )
  })

  it('该来源没有素材时，空态文案点明来源', async () => {
    api.fetchInspirationPage.mockResolvedValue({ items: [], total: 0, page: 1, size: 30 })
    render(<GalleryScreen />)

    fireEvent.press(screen.getByTestId('source-filter-open'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))

    await waitFor(() => expect(screen.getByText('没有「AI 生成」来源的素材')).toBeTruthy())
  })
})
