/** 分析详情弹窗：视频帧级快照展示与点击标签定位视频时间点。 */

import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ArcoVue from '@arco-design/web-vue'
import AnalysisDetailModal from '../AnalysisDetailModal.vue'
import type { AnalysisDetail } from '@/types/analysis'

const routerPush = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push: routerPush }) }))

function videoDetail(overrides: Partial<AnalysisDetail> = {}): AnalysisDetail {
  return {
    id: 3,
    inspiration_id: 'v-shop',
    model_name: 'qwen3-vl:8b',
    raw_response: null,
    parsed_response: null,
    processing_time_ms: 1200,
    error: null,
    status: 'success',
    created_at: '2026-12-18T00:00:00Z',
    thumbnail_path: null,
    file_path: 'videos/x/v-shop.mp4',
    media_type: 'video',
    tags: [],
    extracted_tags: [
      { name: '极简', category: 'style', confidence: 0.9 },
      { name: '行走', category: 'action', confidence: 0.85 },
    ],
    frame_details: {
      version: 1,
      duration_seconds: 12,
      frames: [
        {
          frame_index: 1,
          frame_path: 'keyframes/v-shop/frame_001.jpg',
          frame_name: 'frame_001.jpg',
          timestamp_seconds: 3.5,
          success: true,
          error: null,
          tags: [
            { name: '针织开衫', category: 'item_type', confidence: 0.92 },
            { name: '极简', category: 'style', confidence: 0.8 },
          ],
        },
        {
          frame_index: 2,
          frame_path: 'keyframes/v-shop/frame_002.jpg',
          frame_name: 'frame_002.jpg',
          timestamp_seconds: 8,
          success: false,
          error: '超时',
          tags: [],
        },
      ],
    },
    ...overrides,
  }
}

describe('AnalysisDetailModal 视频帧级分析', () => {
  it('展示每帧时间戳、标签、置信度与失败原因', async () => {
    const wrapper = mount(AnalysisDetailModal, {
      props: { visible: true, loading: false, detail: videoDetail() },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await nextTick()
    await nextTick()

    const text = document.body.textContent || ''
    expect(text).toContain('视频帧级分析')
    expect(text).toContain('帧 1')
    expect(text).toContain('0:03')
    expect(text).toContain('针织开衫')
    expect(text).toContain('92%')
    // 新视频标签维度必须在「提取的标签」区显示，不能被硬编码类别列表隐藏
    expect(text).toContain('动作/步态')
    expect(text).toContain('行走')
    expect(text).toContain('分析失败：超时')
    wrapper.unmount()
  })

  it('点击帧级标签 → 跳转详情页并携带 t 查询参数定位时间点', async () => {
    routerPush.mockClear()
    const wrapper = mount(AnalysisDetailModal, {
      props: { visible: true, loading: false, detail: videoDetail() },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await nextTick()
    await nextTick()

    const tag = Array.from(document.body.querySelectorAll('.frame-tag')).find((el) =>
      (el.textContent || '').includes('针织开衫'),
    ) as HTMLElement | undefined
    expect(tag).toBeTruthy()
    tag!.click()
    await nextTick()

    expect(routerPush).toHaveBeenCalledWith({
      name: 'detail',
      params: { id: 'v-shop' },
      query: { t: '3.50' },
    })
    wrapper.unmount()
  })
})
