/** 详情页打星：点星即提交、乐观更新、失败回滚。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import { Alert } from 'react-native'

jest.mock('expo-router', () => ({
  useLocalSearchParams: () => ({ id: 'i1' }),
  useRouter: () => ({ push: jest.fn(), back: jest.fn(), replace: jest.fn() }),
  Stack: ({ children }: { children?: unknown }) => children ?? null,
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    apiClient: { get: jest.fn(), patch: jest.fn(), post: jest.fn(), delete: jest.fn() },
    // rateInspiration 在 actual 模块里闭包引用真实 apiClient：要 mock 它本身
    rateInspiration: jest.fn(),
    fetchSimilarInspirations: jest.fn(async () => []),
    fetchTagGroups: jest.fn(async () => []),
  }
})

import DetailScreen from '../app/detail/[id]'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  apiClient: { get: jest.Mock }
  rateInspiration: jest.Mock
}

const DETAIL = {
  id: 'i1',
  source_type: 'douyin',
  source_url: null,
  source_author: null,
  source_platform_id: null,
  file_path: 'images/a.webp',
  thumbnail_path: 'thumbnails/a.jpg',
  media_type: 'image',
  dominant_colors: '#ccc,#ddd',
  is_favorite: false,
  created_at: '2026-10-01T00:00:00Z',
  updated_at: null,
  tags: [],
  rating: 2,
}

beforeEach(() => {
  jest.clearAllMocks()
  api.apiClient.get.mockResolvedValue({ data: DETAIL })
  api.rateInspiration.mockResolvedValue(undefined)
  useInspirationStore.setState({ items: [], total: 0, page: 1, loading: false, error: null })
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('详情页评分', () => {
  it('展示当前评分与五星条', async () => {
    render(<DetailScreen />)

    await waitFor(() => expect(screen.getByTestId('detail-stars')).toBeTruthy())
    expect(screen.getByText('2 星')).toBeTruthy()
    expect(screen.getByTestId('detail-stars').props.accessibilityLabel).toBe('评分：2 星')
  })

  it('点第 4 颗星：乐观更新文案并提交 rating=4', async () => {
    render(<DetailScreen />)
    await waitFor(() => expect(screen.getByTestId('detail-stars-4')).toBeTruthy())

    fireEvent.press(screen.getByTestId('detail-stars-4'))

    // 乐观更新：不等请求回来，界面先变
    await waitFor(() => expect(screen.getByText('4 星')).toBeTruthy())
    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledWith('i1', 4))
  })

  it('再点当前分值 = 取消评分（提交 0，文案变未评分）', async () => {
    render(<DetailScreen />)
    await waitFor(() => expect(screen.getByTestId('detail-stars-2')).toBeTruthy())

    fireEvent.press(screen.getByTestId('detail-stars-2'))

    await waitFor(() => expect(screen.getByText('未评分')).toBeTruthy())
    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledWith('i1', 0))
  })

  it('提交失败：回滚到原评分并提示', async () => {
    api.rateInspiration.mockRejectedValue(new Error('network'))
    render(<DetailScreen />)
    await waitFor(() => expect(screen.getByTestId('detail-stars-5')).toBeTruthy())

    fireEvent.press(screen.getByTestId('detail-stars-5'))

    await waitFor(() => expect(Alert.alert).toHaveBeenCalledWith(
      '打星失败',
      '评分没有更新成功，请检查网络后重试',
    ))
    // 回滚：仍是原来的 2 星
    await waitFor(() => expect(screen.getByText('2 星')).toBeTruthy())
  })
})
