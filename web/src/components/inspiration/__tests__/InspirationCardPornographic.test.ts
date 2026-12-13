/** 色情图片卡片：素材库中必须模糊缩略图并给出明确文字提示。 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

import InspirationCard from '../InspirationCard.vue'
import type { InspirationOut } from '@/api/inspirations'

function item(overrides: Partial<InspirationOut> = {}): InspirationOut {
  return {
    id: 'insp-porn',
    file_path: 'images/2026-12/a.jpg',
    thumbnail_path: 'thumbnails/2026-12/a.jpg',
    media_type: 'image',
    source_type: 'generated',
    is_favorite: false,
    created_at: '2026-12-13T12:00:00Z',
    tags: [],
    analysis_status: 'done',
    quality_status: 'approved',
    is_ai_generated: true,
    is_pornographic: false,
    ...overrides,
  } as InspirationOut
}

function mountCard(row: InspirationOut) {
  return mount(InspirationCard, {
    props: { item: row },
    global: { plugins: [ArcoVue] },
  })
}

describe('素材卡色情图片提示', () => {
  it('标记色情后缩略图模糊并显示明确提示', () => {
    const wrapper = mountCard(item({ is_pornographic: true }))
    expect(wrapper.find('.card-image.is-pornographic').exists()).toBe(true)
    expect(wrapper.find('.porn-label').text()).toBe('色情图片')
    expect(wrapper.find('.porn-hint').text()).toContain('模糊')
    wrapper.unmount()
  })

  it('未标记色情时不出现提示', () => {
    const wrapper = mountCard(item())
    expect(wrapper.find('.porn-overlay').exists()).toBe(false)
    wrapper.unmount()
  })
})
