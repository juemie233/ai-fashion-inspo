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
})
