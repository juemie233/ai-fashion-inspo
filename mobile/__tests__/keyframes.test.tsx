/** F 项：视频关键帧区 —— 帧条 / 选中帧标签 / 分析摘要 / 无分析 / 空帧 / 失败重试。 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react-native'

jest.mock('../services/api', () => {
  const actual = jest.requireActual('../services/api')
  return {
    ...actual,
    fetchKeyframes: jest.fn(),
  }
})

import VideoKeyframesSection from '../components/VideoKeyframesSection'
import { findBareText } from '../test-utils/noBareText'
import { useInspirationStore } from '../hooks/useInspirations'
// eslint-disable-next-line @typescript-eslint/no-var-requires
const api = require('../services/api') as { fetchKeyframes: jest.Mock }

const BASE = 'http://192.168.1.3:18888'

function makeFrame(over: Record<string, unknown> = {}) {
  return {
    name: 'frame_001.jpg',
    url: '/api/files/keyframes/v1/frame_001.jpg',
    timestamp_seconds: 0,
    in_analysis: true,
    analysis_frame_index: 0,
    analysis_status: 'success',
    tags: [],
    error: null,
    ...over,
  }
}

beforeEach(() => {
  jest.clearAllMocks()
  useInspirationStore.setState({ apiBaseUrl: BASE })
})

describe('VideoKeyframesSection（视频关键帧）', () => {
  it('有帧级分析：显示关键帧条、时间戳、选中帧标签与百分比，点另一帧切换标签', async () => {
    api.fetchKeyframes.mockResolvedValue({
      inspiration_id: 'v1',
      media_type: 'video',
      count: 2,
      frames: [
        '/api/files/keyframes/v1/frame_001.jpg',
        '/api/files/keyframes/v1/frame_002.jpg',
      ],
      items: [
        makeFrame({
          tags: [{ name: '连衣裙', category: '服装', confidence: 0.92 }],
        }),
        makeFrame({
          name: 'frame_002.jpg',
          url: '/api/files/keyframes/v1/frame_002.jpg',
          timestamp_seconds: 12.5,
          tags: [{ name: '外套', category: '服装', confidence: 0.8 }],
        }),
      ],
      analysis: {
        log_id: 7,
        model_name: 'qwen3-vl:8b',
        created_at: '2026-12-18T00:00:00Z',
        duration_seconds: 12.5,
        frame_count: 2,
        success_count: 2,
        failed_count: 0,
      },
    })

    const utils = render(<VideoKeyframesSection inspirationId="v1" />)

    await waitFor(() => expect(screen.getByTestId('keyframe-0')).toBeTruthy())
    expect(findBareText(utils.toJSON())).toEqual([])
    expect(api.fetchKeyframes).toHaveBeenCalledWith('v1')
    // 帧时间戳
    expect(screen.getByText('0:00')).toBeTruthy()
    expect(screen.getByText('0:12')).toBeTruthy()
    // 默认选第一帧：显示它的标签与置信度
    expect(screen.getByText('连衣裙')).toBeTruthy()
    // 分类（tagCategoryLabel）也展示
    expect(screen.getByText('服装 ·')).toBeTruthy()
    expect(screen.getByText(/92%/)).toBeTruthy()
    // 分析摘要
    expect(screen.getByText(/qwen3-vl:8b/)).toBeTruthy()
    expect(screen.getByText(/2 帧/)).toBeTruthy()

    // 切到第二帧：标签跟着换
    fireEvent.press(screen.getByTestId('keyframe-1'))
    expect(screen.getByText('外套')).toBeTruthy()
    expect(screen.getByText(/80%/)).toBeTruthy()
  })

  it('无帧级分析（analysis 为 null、帧无标签）：显示「这个视频还没有做帧级分析」', async () => {
    api.fetchKeyframes.mockResolvedValue({
      inspiration_id: 'v1',
      media_type: 'video',
      count: 1,
      frames: ['/api/files/keyframes/v1/frame_001.jpg'],
      items: [
        makeFrame({ in_analysis: false, analysis_frame_index: null, analysis_status: null }),
      ],
      analysis: null,
    })

    render(<VideoKeyframesSection inspirationId="v1" />)

    await waitFor(() => expect(screen.getByTestId('keyframe-0')).toBeTruthy())
    expect(screen.getByText('这个视频还没有做帧级分析')).toBeTruthy()
  })

  it('这一帧分析失败：显示失败原因', async () => {
    api.fetchKeyframes.mockResolvedValue({
      inspiration_id: 'v1',
      media_type: 'video',
      count: 1,
      frames: ['/api/files/keyframes/v1/frame_001.jpg'],
      items: [makeFrame({ analysis_status: 'failed', error: '图片读取失败' })],
      analysis: {
        log_id: 7,
        model_name: 'qwen3-vl:8b',
        created_at: null,
        duration_seconds: null,
        frame_count: 1,
        success_count: 0,
        failed_count: 1,
      },
    })

    render(<VideoKeyframesSection inspirationId="v1" />)

    await waitFor(() => expect(screen.getByText('这一帧分析失败：图片读取失败')).toBeTruthy())
  })

  it('没有帧：显示「暂无关键帧」', async () => {
    api.fetchKeyframes.mockResolvedValue({
      inspiration_id: 'v1',
      media_type: 'video',
      count: 0,
      frames: [],
      items: [],
      analysis: null,
    })

    render(<VideoKeyframesSection inspirationId="v1" />)

    await waitFor(() => expect(screen.getByText('暂无关键帧')).toBeTruthy())
  })

  it('加载失败：显示错误与重试，点重试重新请求并恢复', async () => {
    api.fetchKeyframes.mockRejectedValueOnce(new Error('timeout'))
    api.fetchKeyframes.mockResolvedValue({
      inspiration_id: 'v1',
      media_type: 'video',
      count: 1,
      frames: ['/api/files/keyframes/v1/frame_001.jpg'],
      items: [makeFrame()],
      analysis: null,
    })

    render(<VideoKeyframesSection inspirationId="v1" />)

    await waitFor(() => expect(screen.getByText('关键帧加载失败')).toBeTruthy())
    fireEvent.press(screen.getByTestId('keyframes-retry'))

    await waitFor(() => expect(screen.getByTestId('keyframe-0')).toBeTruthy())
    expect(api.fetchKeyframes).toHaveBeenCalledTimes(2)
  })
})
