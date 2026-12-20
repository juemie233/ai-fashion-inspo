/** 人物优先评分（2026-12-20 移植自 Web PersonRatingView + usePriorityRating）。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'

const mockRouter = { push: jest.fn(), back: jest.fn(), replace: jest.fn() }

jest.mock('expo-router', () => ({
  useRouter: () => mockRouter,
}))

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchBloggerRatingPriority: jest.fn(),
    fetchBloggerRandomUnratedImage: jest.fn(),
    rateInspiration: jest.fn(),
    trashInspiration: jest.fn(),
  }
})

import PersonRatingScreen from '../app/rate/person'
import { useInspirationStore } from '../hooks/useInspirations'
import { findBareText } from '../test-utils/noBareText'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as {
  fetchBloggerRatingPriority: jest.Mock
  fetchBloggerRandomUnratedImage: jest.Mock
  rateInspiration: jest.Mock
  trashInspiration: jest.Mock
}

/** 队列：B(2) 占比 0.2 最缺评分排第一；A(1)/C(3) 占比 0.25、已评数/图片数相同 → 按 id 升序 */
const BLOGGERS = [
  {
    blogger_id: 3,
    name: 'C博主',
    platform: 'douyin',
    avatar_path: null,
    image_count: 4,
    rated_count: 1,
    unrated_count: 3,
    rating_average: null,
    coverage: 0.25,
  },
  {
    blogger_id: 1,
    name: 'A博主',
    platform: 'xiaohongshu',
    avatar_path: null,
    image_count: 4,
    rated_count: 1,
    unrated_count: 3,
    rating_average: 3.5,
    coverage: 0.25,
  },
  {
    blogger_id: 2,
    name: 'B博主',
    platform: 'douyin',
    avatar_path: null,
    image_count: 10,
    rated_count: 2,
    unrated_count: 8,
    rating_average: 4,
    coverage: 0.2,
  },
]

let seq = 0
function makeImage(bloggerId: number) {
  seq += 1
  return {
    inspiration_id: `img-${bloggerId}-${seq}`,
    file_path: `images/${bloggerId}-${seq}.webp`,
    thumbnail_path: `thumbnails/${bloggerId}-${seq}.jpg`,
    media_type: 'image',
    created_at: '2026-10-01T00:00:00Z',
    quality_status: 'pending',
    rating: 0,
    is_favorite: false,
  }
}

beforeEach(() => {
  jest.clearAllMocks()
  seq = 0
  useInspirationStore.setState({
    apiBaseUrl: 'http://192.168.1.3:18888',
    fetchInspirations: jest.fn(async () => {}),
  } as never)
  api.fetchBloggerRatingPriority.mockResolvedValue({ items: BLOGGERS, total: 3 })
  api.fetchBloggerRandomUnratedImage.mockImplementation(async (id: number) => ({
    items: [makeImage(id)],
    total: 1,
  }))
  api.rateInspiration.mockResolvedValue(undefined)
  api.trashInspiration.mockResolvedValue({} as never)
})

describe('人物优先评分（移植 Web 端）', () => {
  it('加载队列：按已评占比排序，显示博主统计与队列位置，无裸字符串', async () => {
    const utils = render(<PersonRatingScreen />)

    await waitFor(() => expect(screen.getByText('B博主')).toBeTruthy())
    // 队列按占比排好：B(0.2) 第一，A(1) 第二，C(3) 第三
    expect(api.fetchBloggerRandomUnratedImage).toHaveBeenCalledWith(2)
    expect(screen.getByText(/队列 1\/3/)).toBeTruthy()
    expect(screen.getByText('未评 8')).toBeTruthy()
    expect(screen.getByText('图片 10')).toBeTruthy()
    expect(screen.getByText('已评 2')).toBeTruthy()
    expect(screen.getByText('覆盖率 20%')).toBeTruthy()
    expect(screen.getByText('均分 4.0')).toBeTruthy()
    expect(screen.getByText('本次已评 0 张')).toBeTruthy()
    expect(findBareText(utils.toJSON())).toEqual([])
  })

  it('点星即提交：评分后本地统计 +1，约 500ms 后自动换下一张未评分图片', async () => {
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rating-stars-4')).toBeTruthy())

    fireEvent.press(screen.getByTestId('person-rating-stars-4'))

    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledWith('img-2-1', 4))
    await waitFor(() => expect(screen.getByText('本次已评 1 张')).toBeTruthy())
    expect(screen.getByText('未评 7')).toBeTruthy()
    // 500ms 后自动抽下一张（同一博主）
    await waitFor(
      () => expect(api.fetchBloggerRandomUnratedImage).toHaveBeenCalledTimes(2),
      { timeout: 3000 },
    )
    expect(api.fetchBloggerRandomUnratedImage).toHaveBeenLastCalledWith(2)
  })

  it('换一位博主：跳到队列下一位（A博主）并抽他的未评分图', async () => {
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rate-next-blogger')).toBeTruthy())

    fireEvent.press(screen.getByTestId('person-rate-next-blogger'))

    await waitFor(() => expect(api.fetchBloggerRandomUnratedImage).toHaveBeenCalledWith(1))
    await waitFor(() => expect(screen.getByText('A博主')).toBeTruthy())
    expect(screen.getByText(/队列 2\/3/)).toBeTruthy()
  })

  it('移入垃圾桶：先选原因（与 Web 端同 6 项）再提交，成功后抽下一张并刷新素材库列表', async () => {
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rate-trash')).toBeTruthy())

    fireEvent.press(screen.getByTestId('person-rate-trash'))
    await waitFor(() => expect(screen.getByText('选择删除原因')).toBeTruthy())
    expect(screen.getByText('AI 生成')).toBeTruthy()

    fireEvent.press(screen.getByTestId('trash-reason-confirm'))
    expect(api.trashInspiration).not.toHaveBeenCalled()

    fireEvent.press(screen.getByTestId('trash-reason-quality'))
    fireEvent.press(screen.getByTestId('trash-reason-confirm'))

    await waitFor(() => expect(api.trashInspiration).toHaveBeenCalledWith('img-2-1', '质量差'))
    const fetchInspirations = useInspirationStore.getState().fetchInspirations as unknown as jest.Mock
    await waitFor(() => expect(fetchInspirations).toHaveBeenCalled())
    // 图片 -1、未评 -1，并抽下一张
    await waitFor(() => expect(screen.getByText('未评 7')).toBeTruthy())
    await waitFor(() => expect(api.fetchBloggerRandomUnratedImage).toHaveBeenCalledTimes(2))
  })

  it('当前博主最后一张评完 → 自动切下一位；队列走完显示完成空态', async () => {
    api.fetchBloggerRatingPriority.mockResolvedValue({
      items: [
        {
          blogger_id: 5,
          name: 'E博主',
          platform: 'douyin',
          avatar_path: null,
          image_count: 3,
          rated_count: 2,
          unrated_count: 1,
          rating_average: 4.5,
          coverage: 0.667,
        },
      ],
      total: 1,
    })
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rating-stars-5')).toBeTruthy())

    fireEvent.press(screen.getByTestId('person-rating-stars-5'))

    await waitFor(
      () =>
        expect(
          screen.getByText('本轮优先队列的未评分图片都评完了，稍后随新素材/新博主更新'),
        ).toBeTruthy(),
      { timeout: 3000 },
    )
    expect(api.rateInspiration).toHaveBeenCalledWith('img-5-1', 5)
  })

  it('队列加载失败：错误态 + 重试可恢复', async () => {
    api.fetchBloggerRatingPriority.mockRejectedValueOnce(new Error('boom'))
    render(<PersonRatingScreen />)

    await waitFor(() => expect(screen.getByText('人物评分加载失败')).toBeTruthy())
    fireEvent.press(screen.getByTestId('retry-button'))

    await waitFor(() => expect(screen.getByText('B博主')).toBeTruthy())
    expect(api.fetchBloggerRatingPriority).toHaveBeenCalledTimes(2)
  })

  it('队列为空：显示「还没有需要评分的博主」空态', async () => {
    api.fetchBloggerRatingPriority.mockResolvedValue({ items: [], total: 0 })
    render(<PersonRatingScreen />)

    await waitFor(() =>
      expect(
        screen.getByText('还没有需要评分的博主：等出现带未评分图片的穿搭博主后再来'),
      ).toBeTruthy(),
    )
    expect(api.fetchBloggerRandomUnratedImage).not.toHaveBeenCalled()
  })

  it('抽下一张失败（当前博主还在）：显示错误与重试，点重试恢复', async () => {
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rate-next-image')).toBeTruthy())
    api.fetchBloggerRandomUnratedImage.mockRejectedValueOnce(new Error('boom'))

    fireEvent.press(screen.getByTestId('person-rate-next-image'))

    await waitFor(() => expect(screen.getByTestId('person-rate-retry-image')).toBeTruthy())
    expect(screen.getByText('B博主')).toBeTruthy()

    fireEvent.press(screen.getByTestId('person-rate-retry-image'))
    await waitFor(() => expect(screen.getByTestId('person-rate-next-image')).toBeTruthy())
    expect(api.fetchBloggerRandomUnratedImage).toHaveBeenCalledTimes(3)
  })

  it('评分后 500ms 自动换图前再点星被忽略（不重复提交、不重复计数）', async () => {
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rating-stars-4')).toBeTruthy())

    fireEvent.press(screen.getByTestId('person-rating-stars-4'))
    await waitFor(() => expect(api.rateInspiration).toHaveBeenCalledTimes(1))
    // 自动换图定时器未触发前再点星：应被忽略
    fireEvent.press(screen.getByTestId('person-rating-stars-5'))
    await waitFor(() => expect(screen.getByText('本次已评 1 张')).toBeTruthy())
    expect(api.rateInspiration).toHaveBeenCalledTimes(1)
    expect(api.rateInspiration).toHaveBeenCalledWith('img-2-1', 4)
  })

  it('评分后立刻打开删除原因弹层：取消自动换图（弹层开着时不后台抽图）', async () => {
    render(<PersonRatingScreen />)
    await waitFor(() => expect(screen.getByTestId('person-rate-trash')).toBeTruthy())

    fireEvent.press(screen.getByTestId('person-rating-stars-4'))
    await waitFor(() => expect(screen.getByText('本次已评 1 张')).toBeTruthy())
    fireEvent.press(screen.getByTestId('person-rate-trash'))
    await waitFor(() => expect(screen.getByText('选择删除原因')).toBeTruthy())

    await new Promise((resolve) => setTimeout(resolve, 650))
    expect(api.fetchBloggerRandomUnratedImage).toHaveBeenCalledTimes(1)
  })
})
