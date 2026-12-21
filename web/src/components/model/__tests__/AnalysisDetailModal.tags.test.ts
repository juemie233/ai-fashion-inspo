/** 历史分析详情弹窗必须展示该日志提取的标签，而不是素材当前标签。 */

import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ArcoVue from '@arco-design/web-vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

import AnalysisDetailModal from '../AnalysisDetailModal.vue'
import type { AnalysisDetail } from '@/types/analysis'

function detail(overrides: Partial<AnalysisDetail> = {}): AnalysisDetail {
  return {
    id: 1,
    inspiration_id: 'i1',
    model_name: 'qwen3-vl:8b',
    raw_response: null,
    parsed_response: null,
    processing_time_ms: 100,
    error: null,
    status: 'success',
    created_at: '2026-12-16T00:00:00Z',
    thumbnail_path: null,
    file_path: 'images/a.jpg',
    tags: [{ name: '素材当前标签', category: 'style', confidence: 0.9 }],
    extracted_tags: [
      { name: '日志提取标签', category: 'style', confidence: 0.8 },
      { name: '通勤穿搭', category: 'outfit', confidence: 0.95 },
    ],
    ...overrides,
  }
}

describe('AnalysisDetailModal 标签来源', () => {
  it('展示 extracted_tags（含 outfit），不展示素材当前 tags', async () => {
    const wrapper = mount(AnalysisDetailModal, {
      props: { visible: true, loading: false, detail: detail() },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await nextTick()
    await nextTick()

    const text = document.body.textContent || ''
    expect(text).toContain('日志提取标签')
    expect(text).toContain('通勤穿搭')
    expect(text).toContain('穿搭大标签')
    expect(text).not.toContain('素材当前标签')
    wrapper.unmount()
  })

  it('图片详情隐藏视频专属维度、已移除的身体部位类别，并只显示一次腿部姿态', async () => {
    const wrapper = mount(AnalysisDetailModal, {
      props: {
        visible: true,
        loading: false,
        detail: detail({
          media_type: 'image',
          file_path: 'images/a.jpg',
          extracted_tags: [
            { name: '通勤穿搭', category: 'outfit', confidence: 0.95 },
            { name: '跪姿', category: 'leg_posture', confidence: 0.9 },
            { name: '行走', category: 'action', confidence: 0.8 },
            { name: '中景', category: 'shot_type', confidence: 0.8 },
            { name: '街道', category: 'scene', confidence: 0.8 },
            { name: '换装', category: 'outfit_change', confidence: 0.8 },
            { name: '身体标签', category: 'body_part', confidence: 0.8 },
          ],
        }),
      },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await nextTick()
    await nextTick()

    const text = document.body.textContent || ''
    expect(text).toContain('通勤穿搭')
    expect(text).toContain('跪姿')
    expect(text.split('腿部姿态').length - 1).toBe(1)
    for (const hidden of [
      '动作/步态',
      '镜头类型/转场',
      '场景',
      '穿搭变化',
      '身体部位/穿着方式',
      '行走',
      '中景',
      '街道',
      '换装',
      '身体标签',
    ]) {
      expect(text).not.toContain(hidden)
    }
    wrapper.unmount()
  })

  it('旧 PascalCase 腿部姿态类别与现行类别合并展示，不重复出现', async () => {
    const wrapper = mount(AnalysisDetailModal, {
      props: {
        visible: true,
        loading: false,
        detail: detail({
          media_type: 'image',
          extracted_tags: [{ name: '交叉腿', category: 'Leg_Posture', confidence: 0.9 }],
        }),
      },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await nextTick()
    await nextTick()

    const text = document.body.textContent || ''
    expect(text).toContain('交叉腿')
    expect(text.split('腿部姿态').length - 1).toBe(1)
    wrapper.unmount()
  })
})
