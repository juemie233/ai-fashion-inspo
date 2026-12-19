/** 随机评分（D 项）：抽随机素材、点星即提交并自动下一张、跳过、移入垃圾桶、空态。 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native'
import { Alert } from 'react-native'

const mockRouter = { push: jest.fn(), back: jest.fn(), replace: jest.fn() }

jest.mock('expo-router', () => ({
  useRouter: () => mockRouter,
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchInspirationPage: jest.fn(),
    rateInspiration: jest.fn(),
    trashInspiration: jest.fn(),
  }
})

import RandomRatingScreen from '../app/rate/random'
import { findBareText } from '../test-utils/noBareText'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchInspirationPage: jest.Mock
  rateInspiration: jest.Mock
  trashInspiration: jest.Mock
}

function makeItem(id: string, over: Record<string, unknown> = {}) {
  return {
    id,
    source_type: 'douyin',
    file_path: `images/${id}.webp`,
    thumbnail_path: `thumbnails/${id}.jpg`,
    media_type: 'image',
    is_favorite: false,
    created_at: '2026-10-01T00:00:00Z',
    tags: [],
    rating: 0,
    ...over,
  }
}

beforeEach(() => {
  jest.clearAllMocks()
  useInspirationStore.setState({
    apiBaseUrl: 'http://192.168.1.3:18888',
    fetchInspirations: jest.fn(async () => {}),
  } as never)
  api.fetchInspirationPage.mockResolvedValue({
    items: [makeItem('a1')],
    total: 1,
    page: 1,
    size: 5,
  })
  api.rateInspiration.mockResolvedValue(undefined)
  api.trashInspiration.mockResolvedValue(makeItem('a1') as never)
  jest.spyOn(Alert, 'alert').mockImplementation(() => {})
})

afterEach(() => {
  jest.restoreAllMocks()
})

describe('随机评分（D 项）', () => {
  it('进入即抽一张随机素材（sort=random，一次抽 5 张避开重复）', async () => {
    const utils = render(<RandomRatingScreen />)

    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenCalledWith(1, 5, {}, 'random'),
    )
    await waitFor(() => expect(screen.getByText('已评 0 张')).toBeTruthy())
    expect(screen.getByText('未评分')).toBeTruthy()
    expect(screen.getByTestId('random-rating-stars')).toBeTruthy()
    // 裸字符串检查（防原生 Text strings must be rendered within a <Text> 白屏）
    expect(findBareText(utils.toJSON())).toEqual([])
  })

  it('点星即提交：PATCH 评分并自动抽下一张，计数 +1', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rating-stars-4')).toBeTruthy())

    fireEvent.press(screen.getByTestId('random-rating-stars-4'))

    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledWith('a1', 4))
    // 评完自动下一张（再次请求随机列表）
    await waitFor(() => expect(api.fetchInspirationPage).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByText('已评 1 张')).toBeTruthy())
  })

  it('打星失败：弹提示且不前进（不额外抽下一张）', async () => {
    api.rateInspiration.mockRejectedValue(new Error('network'))
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rating-stars-5')).toBeTruthy())

    fireEvent.press(screen.getByTestId('random-rating-stars-5'))

    await waitFor(() =>
      expect(Alert.alert).toHaveBeenCalledWith('打星失败', '评分没有更新成功，请检查网络后重试'),
    )
    expect(api.fetchInspirationPage).toHaveBeenCalledTimes(1)
  })

  it('跳过：不发评分请求，直接抽下一张', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rate-skip')).toBeTruthy())

    fireEvent.press(screen.getByTestId('random-rate-skip'))

    await waitFor(() => expect(api.fetchInspirationPage).toHaveBeenCalledTimes(2))
    expect(api.rateInspiration).not.toHaveBeenCalled()
  })

  it('移入垃圾桶：二次确认后提交并抽下一张', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rate-trash')).toBeTruthy())

    fireEvent.press(screen.getByTestId('random-rate-trash'))
    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())

    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void | Promise<void>
    }[]
    expect(buttons.map((b) => b.text)).toEqual(['取消', '移入'])

    await act(async () => {
      await buttons.find((b) => b.text === '移入')?.onPress?.()
    })

    await waitFor(() => expect(api.trashInspiration).toHaveBeenCalledWith('a1'))
    await waitFor(() => expect(api.fetchInspirationPage).toHaveBeenCalledTimes(2))
  })

  it('抽不到素材时给空态与「重新抽一张」', async () => {
    api.fetchInspirationPage.mockResolvedValue({ items: [], total: 0, page: 1, size: 5 })

    render(<RandomRatingScreen />)

    await waitFor(() => expect(screen.getByText('没有可评分的素材')).toBeTruthy())
    expect(screen.getByText('重新抽一张')).toBeTruthy()
  })

  it('已加载素材后抽下一张失败：顶部提示错误，当前素材保留（不整页报错）', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rate-skip')).toBeTruthy())
    api.fetchInspirationPage.mockRejectedValueOnce(new Error('boom'))

    fireEvent.press(screen.getByTestId('random-rate-skip'))

    await waitFor(() =>
      expect(screen.getByText('抽素材失败，请检查网络或后端服务')).toBeTruthy(),
    )
    expect(screen.getByTestId('random-rating-stars')).toBeTruthy()
    expect(screen.queryByTestId('random-rate-error')).toBeNull()
  })

  it('移入垃圾桶成功后刷新素材库列表（store.fetchInspirations）', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rate-trash')).toBeTruthy())

    fireEvent.press(screen.getByTestId('random-rate-trash'))
    await waitFor(() => expect(Alert.alert).toHaveBeenCalled())
    const buttons = (Alert.alert as jest.Mock).mock.calls[0][2] as {
      text: string
      onPress?: () => void | Promise<void>
    }[]
    await act(async () => {
      await buttons.find((b) => b.text === '移入')?.onPress?.()
    })

    const fetchInspirations = useInspirationStore.getState().fetchInspirations as unknown as jest.Mock
    await waitFor(() => expect(fetchInspirations).toHaveBeenCalled())
  })
})
