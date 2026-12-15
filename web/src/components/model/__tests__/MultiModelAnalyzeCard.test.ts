/**
 * 多模型 × 多提示词组合分析卡片测试。
 *
 * 后端契约：组合分析只写分析历史/对比，拒绝 apply_tags=true（400），且不自动删图。
 * 因此前端必须：
 * - 不再提供「应用标签」勾选，提交始终 applyTags=false；
 * - 空模型 / 空提示词选择也按组合分析提交对象体（后端回退默认模型/默认提示词，is_multi=true）；
 * - 文案明确「仅写入分析历史，不修改素材标签」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({ get: vi.fn() }))

vi.mock('@/api/client', () => ({ default: { get: mocks.get } }))

import MultiModelAnalyzeCard from '../MultiModelAnalyzeCard.vue'

function mountCard() {
  return mount(MultiModelAnalyzeCard, {
    props: { submitting: false },
    global: { plugins: [ArcoVue] },
  })
}

function submitButton(wrapper: ReturnType<typeof mountCard>) {
  return wrapper.findAll('button').find((b) => b.text().includes('提交组合分析'))!
}

describe('MultiModelAnalyzeCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.get.mockImplementation((url: string) => {
      if (url === '/ai/models') {
        return Promise.resolve({
          data: {
            models: [{ name: 'qwen3-vl:8b', is_embedding: false, is_active: true }],
            active_model: 'qwen3-vl:8b',
          },
        })
      }
      if (url === '/ai/prompt-options') {
        return Promise.resolve({
          data: {
            model: 'qwen3-vl:8b',
            options: [{ id: 0, label: '当前默认提示词', source: 'current' }],
          },
        })
      }
      return Promise.resolve({ data: [] })
    })
  })

  it('默认提交当前模型 + 默认提示词，始终 applyTags=false', async () => {
    const wrapper = mountCard()
    await flushPromises()

    await submitButton(wrapper).trigger('click')

    expect(wrapper.emitted('submit')?.[0]).toEqual([
      { models: ['qwen3-vl:8b'], promptIds: [0], applyTags: false },
    ])
  })

  it('空模型/空提示词选择仍提交对象体（空数组 + applyTags=false），由后端回退默认', async () => {
    const wrapper = mountCard()
    await flushPromises()
    const vm = wrapper.vm as unknown as {
      selectedModels: string[]
      selectedPromptIds: number[]
    }
    vm.selectedModels = []
    vm.selectedPromptIds = []
    await wrapper.vm.$nextTick()

    await submitButton(wrapper).trigger('click')

    expect(wrapper.emitted('submit')?.[0]).toEqual([
      { models: [], promptIds: [], applyTags: false },
    ])
    // combinations 缺失时按 1 计，不出现 undefined 个组合
    expect(wrapper.text()).toContain('组合数：1')
  })

  it('不再提供「应用标签」勾选，文案说明仅写历史、不改素材标签、不删图', async () => {
    const wrapper = mountCard()
    await flushPromises()

    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('分析完成后把标签合并到素材')
    expect(wrapper.text()).toContain('仅写入分析历史，不修改素材标签')
    expect(wrapper.text()).toContain('不会自动删除图片')
  })
})
