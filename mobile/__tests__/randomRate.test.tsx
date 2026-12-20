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

  it('移入垃圾桶：先选原因（与 Web 端相同的 6 项）再提交并抽下一张', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rate-trash')).toBeTruthy())

    fireEvent.press(screen.getByTestId('random-rate-trash'))

    // 删除原因弹层（不再是 Alert 二次确认）
    await waitFor(() => expect(screen.getByText('选择删除原因')).toBeTruthy())
    for (const label of ['质量差', '重复', '不喜欢', '隐私', 'AI 生成', '其他']) {
      expect(screen.getByText(label)).toBeTruthy()
    }
    // 未选原因不能提交
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))
    expect(api.trashInspiration).not.toHaveBeenCalled()

    fireEvent.press(screen.getByTestId('trash-reason-quality'))
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))

    await waitFor(() => expect(api.trashInspiration).toHaveBeenCalledWith('a1', '质量差'))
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
    await waitFor(() => expect(screen.getByText('选择删除原因')).toBeTruthy())
    fireEvent.press(screen.getByTestId('trash-reason-other'))
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))

    const fetchInspirations = useInspirationStore.getState().fetchInspirations as unknown as jest.Mock
    await waitFor(() => expect(fetchInspirations).toHaveBeenCalled())
    await waitFor(() => expect(api.trashInspiration).toHaveBeenCalledWith('a1', '其他'))
  })

  it('评分范围：默认混合；切「只评分图片」/「只评分视频」带 media_type 重抽', async () => {
    render(<RandomRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('random-rating-stars')).toBeTruthy())
    expect(api.fetchInspirationPage).toHaveBeenCalledWith(1, 5, {}, 'random')
    expect(screen.getByTestId('rate-kind-mixed').props.accessibilityState.selected).toBe(true)

    fireEvent.press(screen.getByTestId('rate-kind-image'))
    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        5,
        { media_type: 'image' },
        'random',
      ),
    )
    expect(screen.getByTestId('rate-kind-image').props.accessibilityState.selected).toBe(true)
    await waitFor(() => expect(screen.getByTestId('random-rating-stars')).toBeTruthy())

    fireEvent.press(screen.getByTestId('rate-kind-video'))
    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(
        1,
        5,
        { media_type: 'video' },
        'random',
      ),
    )
    expect(screen.getByTestId('rate-kind-video').props.accessibilityState.selected).toBe(true)

    fireEvent.press(screen.getByTestId('rate-kind-mixed'))
    await waitFor(() =>
      expect(api.fetchInspirationPage).toHaveBeenLastCalledWith(1, 5, {}, 'random'),
    )
  })

  it('切范围时旧请求的响应被丢弃（最后发起的请求生效）', async () => {
    let resolveOld: (v: unknown) => void = () => {}
    api.fetchInspirationPage.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveOld = resolve
        }),
    )
    render(<RandomRatingScreen />)
    await waitFor(() => expect(api.fetchInspirationPage).toHaveBeenCalledTimes(1))

    // 旧请求（混合）还没回来时切到「只评分视频」
    api.fetchInspirationPage.mockResolvedValueOnce({
      items: [makeItem('v1', { media_type: 'video', source_type: 'douyin' })],
      total: 1,
      page: 1,
      size: 5,
    })
    fireEvent.press(screen.getByTestId('rate-kind-video'))
    await waitFor(() => expect(screen.getByText('抖音')).toBeTruthy())

    // 旧响应晚到：应按序号丢弃，不覆盖视频结果
    await act(async () => {
      resolveOld({
        items: [makeItem('i1', { source_type: 'xiaohongshu' })],
        total: 1,
        page: 1,
        size: 5,
      })
    })
    expect(screen.queryByText('小红书')).toBeNull()
    expect(screen.getByText('抖音')).toBeTruthy()
  })

  it('视频素材：渲染播放器（点击封面开始播放，原生控件可暂停）并显示标签', async () => {
    api.fetchInspirationPage.mockResolvedValue({
      items: [
        makeItem('v1', {
          media_type: 'video',
          tags: [
            { tag: { id: 1, name: '连衣裙', category: 'item' }, confidence: 0.9 },
            { tag: { id: 2, name: '通勤', category: 'style' }, confidence: 0.8 },
          ],
        }),
      ],
      total: 1,
      page: 1,
      size: 5,
    })
    const utils = render(<RandomRatingScreen />)

    await waitFor(() => expect(screen.getByTestId('video-player')).toBeTruthy())
    // 封面 + 播放按钮（点击后才播放；播放后由原生控件暂停/继续）
    expect(screen.getByTestId('video-poster')).toBeTruthy()
    expect(screen.getByText('标签')).toBeTruthy()
    expect(screen.getByText('连衣裙')).toBeTruthy()
    expect(screen.getByText('通勤')).toBeTruthy()
    expect(findBareText(utils.toJSON())).toEqual([])

    fireEvent.press(screen.getByTestId('video-poster'))
    await waitFor(() => expect(screen.queryByTestId('video-poster')).toBeNull())
  })

  it('视频素材没有标签：显示「这个视频还没有标签」', async () => {
    api.fetchInspirationPage.mockResolvedValue({
      items: [makeItem('v1', { media_type: 'video', tags: [] })],
      total: 1,
      page: 1,
      size: 5,
    })
    render(<RandomRatingScreen />)

    await waitFor(() => expect(screen.getByText('这个视频还没有标签')).toBeTruthy())
  })

  it('图片素材：不展示标签，也不挂视频播放器', async () => {
    api.fetchInspirationPage.mockResolvedValue({
      items: [
        makeItem('i1', {
          tags: [{ tag: { id: 1, name: '连衣裙', category: 'item' }, confidence: 0.9 }],
        }),
      ],
      total: 1,
      page: 1,
      size: 5,
    })
    render(<RandomRatingScreen />)

    await waitFor(() => expect(screen.getByTestId('random-rating-stars')).toBeTruthy())
    expect(screen.queryByTestId('video-player')).toBeNull()
    expect(screen.queryByText('标签')).toBeNull()
    expect(screen.queryByText('连衣裙')).toBeNull()
  })
})
