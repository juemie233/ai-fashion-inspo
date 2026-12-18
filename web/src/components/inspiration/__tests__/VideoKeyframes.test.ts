/** 视频关键帧条带：时间戳、AI 分析帧标记与帧级标签点击定位。 */

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import VideoKeyframes from '../VideoKeyframes.vue'
import { fetchKeyframes } from '@/api/keyframes'

vi.mock('@/api/keyframes', () => ({ fetchKeyframes: vi.fn() }))
const mockedFetch = vi.mocked(fetchKeyframes)

const RESPONSE = {
  inspiration_id: 'v1',
  media_type: 'video',
  count: 3,
  frames: [
    '/api/files/keyframes/v1/frame_001.jpg',
    '/api/files/keyframes/v1/frame_002.jpg',
    '/api/files/keyframes/v1/frame_003.jpg',
  ],
  duration_seconds: 12,
  items: [
    {
      name: 'frame_001.jpg',
      url: '/api/files/keyframes/v1/frame_001.jpg',
      timestamp_seconds: 2.5,
      in_analysis: true,
      analysis_frame_index: 1,
      analysis_status: 'success' as const,
      tags: [
        { name: '针织开衫', category: 'item_type', confidence: 0.9 },
        { name: '极简', category: 'style', confidence: 0.8 },
      ],
      error: null,
    },
    {
      name: 'frame_002.jpg',
      url: '/api/files/keyframes/v1/frame_002.jpg',
      timestamp_seconds: 6,
      in_analysis: true,
      analysis_frame_index: 2,
      analysis_status: 'failed' as const,
      tags: [],
      error: '超时',
    },
    {
      name: 'frame_003.jpg',
      url: '/api/files/keyframes/v1/frame_003.jpg',
      timestamp_seconds: 10,
      in_analysis: false,
      analysis_frame_index: null,
      analysis_status: null,
      tags: [],
      error: null,
    },
  ],
  analysis: {
    log_id: 9,
    model_name: 'qwen3-vl:8b',
    created_at: '2026-12-18T00:00:00Z',
    duration_seconds: 12,
    frame_count: 2,
    success_count: 1,
    failed_count: 1,
  },
}

function mountComponent() {
  return mount(VideoKeyframes, {
    props: { inspirationId: 'v1' },
    global: { plugins: [ArcoVue] },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  mockedFetch.mockResolvedValue(RESPONSE)
})

describe('VideoKeyframes 帧级分析展示', () => {
  it('标出参与 AI 分析的帧、时间戳与失败状态', async () => {
    const wrapper = mountComponent()
    await flushPromises()

    expect(mockedFetch).toHaveBeenCalledWith('v1')
    expect(wrapper.findAll('.keyframe-item')).toHaveLength(3)
    expect(wrapper.findAll('.keyframe-item.in-analysis')).toHaveLength(2)
    expect(wrapper.findAll('.keyframe-item.analysis-failed')).toHaveLength(1)
    expect(wrapper.text()).toContain('0:02')
    expect(wrapper.text()).toContain('AI 分析帧 1')
    expect(wrapper.text()).toContain('分析失败')
    expect(wrapper.text()).toContain('2 帧参与分析')
    expect(wrapper.text()).toContain('1 帧成功')
    expect(wrapper.text()).toContain('1 帧失败')
    expect(wrapper.text()).toContain('针织开衫')
    expect(wrapper.text()).toContain('90%')
  })

  it('点击帧级标签或带时间戳的缩略图 → emit seek 到对应时间点', async () => {
    const wrapper = mountComponent()
    await flushPromises()

    const chip = wrapper.find('.frame-tag-chip')
    expect(chip.exists()).toBe(true)
    await chip.trigger('click')
    expect(wrapper.emitted('seek')?.[0]).toEqual([2.5])

    const thumbs = wrapper.findAll('.keyframe-thumb')
    await thumbs[0].trigger('click')
    expect(wrapper.emitted('seek')?.[1]).toEqual([2.5])
  })
})
