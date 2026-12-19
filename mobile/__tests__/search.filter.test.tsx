/** H 项：搜索页来源筛选 + 评分下限筛选（关键词模式自动重搜；语义模式禁用）。 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    apiClient: { get: jest.fn(), post: jest.fn(), patch: jest.fn(), delete: jest.fn() },
    fetchTagGroups: jest.fn().mockResolvedValue([]),
    vectorSearchByImage: jest.fn(),
    vectorSearchByText: jest.fn(),
  }
})

import SearchScreen from '../app/(tabs)/search'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as { apiClient: { get: jest.Mock } }

function makeItem(id: string) {
  return {
    id,
    source_type: 'generated',
    file_path: `images/${id}.webp`,
    thumbnail_path: `thumbnails/${id}.jpg`,
    media_type: 'image',
    is_favorite: false,
    created_at: '2026-10-01T00:00:00Z',
    tags: [],
    rating: 3,
  }
}

beforeEach(() => {
  jest.clearAllMocks()
  api.apiClient.get.mockImplementation((url: string) => {
    if (url === '/search') return Promise.resolve({ data: { items: [makeItem('i1')], total: 1 } })
    return Promise.resolve({ data: {} })
  })
})

async function renderAndSearch() {
  render(<SearchScreen />)
  fireEvent.changeText(screen.getByPlaceholderText('搜标签名 / 作者 / 文件名'), '白裙')
  fireEvent.press(screen.getByTestId('search-submit'))
  await waitFor(() =>
    expect(api.apiClient.get).toHaveBeenCalledWith('/search', {
      params: { page: 1, size: 30, keyword: '白裙' },
    }),
  )
}

describe('搜索页筛选（H 项）', () => {
  it('选「来源 → AI 生成」后自动按当前关键词重搜并带 source_type', async () => {
    await renderAndSearch()

    fireEvent.press(screen.getByTestId('cond-source'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))

    await waitFor(() =>
      expect(api.apiClient.get).toHaveBeenLastCalledWith('/search', {
        params: { page: 1, size: 30, keyword: '白裙', source_type: 'generated' },
      }),
    )
    // chip 变为选中（显示当前来源名）
    expect(screen.getByTestId('cond-source').props.accessibilityState.selected).toBe(true)
    expect(within(screen.getByTestId('cond-source')).getByText('AI 生成')).toBeTruthy()
  })

  it('「≥3 星」切换：选中带 rating_min=3，再点取消恢复不带', async () => {
    await renderAndSearch()

    fireEvent.press(screen.getByTestId('cond-rating'))
    await waitFor(() =>
      expect(api.apiClient.get).toHaveBeenLastCalledWith('/search', {
        params: { page: 1, size: 30, keyword: '白裙', rating_min: 3 },
      }),
    )

    fireEvent.press(screen.getByTestId('cond-rating'))
    await waitFor(() =>
      expect(api.apiClient.get).toHaveBeenLastCalledWith('/search', {
        params: { page: 1, size: 30, keyword: '白裙' },
      }),
    )
  })

  it('来源 + ≥3 星叠加：两个参数同时带上', async () => {
    await renderAndSearch()

    fireEvent.press(screen.getByTestId('cond-source'))
    await waitFor(() => expect(screen.getByTestId('source-option-generated')).toBeTruthy())
    fireEvent.press(screen.getByTestId('source-option-generated'))
    await waitFor(() =>
      expect(api.apiClient.get).toHaveBeenLastCalledWith('/search', {
        params: { page: 1, size: 30, keyword: '白裙', source_type: 'generated' },
      }),
    )

    fireEvent.press(screen.getByTestId('cond-rating'))
    await waitFor(() =>
      expect(api.apiClient.get).toHaveBeenLastCalledWith('/search', {
        params: {
          page: 1,
          size: 30,
          keyword: '白裙',
          source_type: 'generated',
          rating_min: 3,
        },
      }),
    )
  })

  it('语义模式下筛选禁用（点来源不弹层、点星级不重搜）', async () => {
    await renderAndSearch()
    fireEvent.press(screen.getByTestId('mode-semantic'))
    await waitFor(() =>
      expect(screen.getByTestId('cond-source').props.accessibilityState.disabled).toBe(true),
    )
    expect(screen.getByTestId('cond-rating').props.accessibilityState.disabled).toBe(true)

    const callsBefore = api.apiClient.get.mock.calls.length
    fireEvent.press(screen.getByTestId('cond-source'))
    fireEvent.press(screen.getByTestId('cond-rating'))
    expect(screen.queryByTestId('source-option-generated')).toBeNull()
    expect(api.apiClient.get.mock.calls.length).toBe(callsBefore)
  })
})
