/**
 * 分析结果对比弹窗（AnalysisCompareModal）测试：
 * - 默认选首末两条成功记录，可切换并交换左右；
 * - 展示两条记录实际使用的提示词（缺失时给出明确提示）；
 * - 标签共同/独有差异与数量对比随选择更新。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内聚 Arco 桩组件，按引用查找更稳 */

import { defineComponent, h } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import AnalysisCompareModal from '../AnalysisCompareModal.vue'
import type { CompareData } from '@/types/analysis'

vi.mock('@/api/inspirations', () => ({ getFileUrl: (path: string) => `/files/${path}` }))

const selectStub = defineComponent({
  name: 'ASelect',
  props: {
    modelValue: { type: [Number, String], default: undefined },
    options: { type: Array, default: () => [] },
    disabled: Boolean,
  },
  emits: ['update:modelValue', 'change'],
  render() {
    return h(
      'select',
      {
        class: 'select-stub',
        disabled: this.disabled,
        value: this.modelValue ?? '',
        onChange: (event: Event) => {
          const value = Number((event.target as HTMLSelectElement).value)
          this.$emit('update:modelValue', value)
          this.$emit('change', value)
        },
      },
      (this.options as Array<{ label: string; value: number }>).map((option) =>
        h('option', { value: option.value }, option.label),
      ),
    )
  },
})

const modalStub = defineComponent({
  name: 'AModal',
  props: { visible: Boolean },
  render() {
    return h('div', { class: 'modal-stub' }, this.$slots.default?.())
  },
})
const cardStub = defineComponent({
  name: 'ACard',
  props: { title: { type: String, default: '' } },
  render() {
    return h('section', { class: 'card-stub' }, [
      h('div', { class: 'card-title' }, this.title),
      this.$slots.extra?.(),
      this.$slots.default?.(),
    ])
  },
})
const tagStub = defineComponent({
  name: 'ATag',
  props: { color: { type: String, default: '' } },
  render() {
    return h('span', { class: 'tag-stub', 'data-color': this.color }, this.$slots.default?.())
  },
})
const buttonStub = defineComponent({
  name: 'AButton',
  props: { disabled: Boolean },
  emits: ['click'],
  render() {
    return h(
      'button',
      {
        class: 'button-stub',
        disabled: this.disabled,
        onClick: (event: Event) => this.$emit('click', event),
      },
      this.$slots.default?.(),
    )
  },
})
const emptyStub = defineComponent({
  name: 'AEmpty',
  props: { description: { type: String, default: '' } },
  render() {
    return h('div', { class: 'empty-stub' }, this.description)
  },
})
const spinStub = defineComponent({
  name: 'ASpin',
  render() {
    return h('div', this.$slots.default?.())
  },
})

function analysis(id: number, over: Partial<CompareData['analyses'][number]> = {}) {
  return {
    id,
    model_name: `model-${id}`,
    prompt_version: `v${id}`,
    prompt_name: `模板${id}`,
    prompt_text: `提示词 ${id}`,
    processing_time_ms: 1000 * id,
    error: null,
    status: 'success',
    created_at: '2026-01-01T00:00:00Z',
    parsed_response: { style: [`风格${id}`] },
    structured_tags: ['通勤', '针织'],
    tags_count: { style: 2, color: 1 },
    ...over,
  }
}

function makeData(analyses: CompareData['analyses']): CompareData {
  return {
    inspiration_id: 'i1',
    thumbnail_path: null,
    file_path: null,
    analyses,
    analyses_count: analyses.length,
    tag_diff: null,
    time_comparison: analyses.map((item) => ({
      analysis_id: item.id,
      model_name: item.model_name,
      processing_time_ms: item.processing_time_ms,
      created_at: item.created_at,
    })),
  }
}

function mountModal(data: CompareData) {
  return mount(AnalysisCompareModal, {
    props: { visible: true, loading: false, data },
    global: {
      stubs: {
        'a-modal': modalStub,
        'a-card': cardStub,
        'a-select': selectStub,
        'a-tag': tagStub,
        'a-button': buttonStub,
        'a-empty': emptyStub,
        'a-spin': spinStub,
      },
    },
  })
}

describe('AnalysisCompareModal · 选择两条结果并对比', () => {
  it('默认选首末成功记录，展示两侧提示词与共同/独有标签', () => {
    const failed = analysis(2, { status: 'error', error: '模型超时', prompt_text: null })
    const wrapper = mountModal(
      makeData([
        analysis(1, { structured_tags: ['通勤', '针织'] }),
        failed,
        analysis(3, { structured_tags: ['通勤', '牛仔'] }),
      ]),
    )

    const selects = wrapper.findAll('.select-stub')
    expect((selects[0]!.element as HTMLSelectElement).value).toBe('1')
    expect((selects[1]!.element as HTMLSelectElement).value).toBe('3')
    expect(selects[0]!.attributes('aria-label')).toBe('左侧分析结果')
    expect(selects[1]!.attributes('aria-label')).toBe('右侧分析结果')
    expect(selects[0]!.text()).toContain('模板1')
    expect(wrapper.findAll('.prompt-code').map((node) => node.text())).toEqual([
      '提示词 1',
      '提示词 3',
    ])
    expect(wrapper.text()).toContain('共同 1')
    expect(wrapper.text()).toContain('模板1')
    expect(wrapper.text()).toContain('模板3')
    expect(wrapper.text()).toContain('仅左侧 1')
    expect(wrapper.text()).toContain('仅右侧 1')
    // 共同标签与两侧独有标签按图例着色
    expect(
      wrapper
        .findAll('.tag-stub')
        .some((tag) => tag.text() === '针织' && tag.attributes('data-color') === 'green'),
    ).toBe(true)
    expect(
      wrapper
        .findAll('.tag-stub')
        .some((tag) => tag.text() === '牛仔' && tag.attributes('data-color') === 'orangered'),
    ).toBe(true)
  })

  it('交换左右后提示词与差异方向互换', async () => {
    const wrapper = mountModal(
      makeData([
        analysis(1, { structured_tags: ['通勤', '针织'] }),
        analysis(2, { structured_tags: ['通勤', '牛仔'] }),
      ]),
    )

    const swap = wrapper.findAll('button').find((button) => button.text().includes('交换左右'))
    expect(swap).toBeTruthy()
    await swap!.trigger('click')

    expect(wrapper.findAll('.prompt-code').map((node) => node.text())).toEqual([
      '提示词 2',
      '提示词 1',
    ])
    expect(wrapper.text()).toContain('仅右侧 1')
    expect(wrapper.text()).toContain('仅左侧 1')
  })

  it('只有一条记录时提示至少需要两条，不渲染提示词对比', () => {
    const wrapper = mountModal(makeData([analysis(1)]))

    expect(wrapper.text()).toContain('至少需要两条才能对比')
    expect(wrapper.findAll('.prompt-code')).toHaveLength(0)
  })

  it('提示词原文缺失时显示明确说明，不拿空串冒充', () => {
    const wrapper = mountModal(
      makeData([analysis(1, { prompt_text: null }), analysis(2, { prompt_text: null })]),
    )

    expect(wrapper.text()).toContain('未找到该提示词的原文（可能提示词快照缺失或来自更早版本）')
    expect(wrapper.findAll('.prompt-code')).toHaveLength(0)
  })

  it('任选左右记录：切换后对比内容更新，且左右选项互斥', async () => {
    const wrapper = mountModal(makeData([analysis(1), analysis(2), analysis(3)]))
    const selects = wrapper.findAll('.select-stub')

    await selects[0]!.setValue('2')
    await wrapper.vm.$nextTick()

    expect(wrapper.findAll('.prompt-code').map((node) => node.text())).toEqual([
      '提示词 2',
      '提示词 3',
    ])
    const rightValues = wrapper
      .findAll('.select-stub')[1]!
      .findAll('option')
      .map((option) => option.attributes('value'))
    expect(rightValues).not.toContain('2')
  })

  it('成功记录不足两条时提示默认取前两条', () => {
    const wrapper = mountModal(
      makeData([
        analysis(1),
        analysis(2, { status: 'error', error: '模型超时', structured_tags: [] }),
      ]),
    )

    expect(wrapper.text()).toContain('成功记录不足两次，默认选中前两条')
    const selects = wrapper.findAll('.select-stub')
    expect((selects[0]!.element as HTMLSelectElement).value).toBe('1')
    expect((selects[1]!.element as HTMLSelectElement).value).toBe('2')
  })

  it('不完整提示词关系标灰；全零类别隐藏；空 structured_tags 回退 tags_count 计数', () => {
    const wrapper = mountModal(
      makeData([
        analysis(1, {
          prompt_version: null,
          prompt_name: null,
          prompt_text: null,
          structured_tags: [],
          tags_count: { style: 3, material: 0, colors: 0 },
        }),
        analysis(2, {
          prompt_version: null,
          prompt_name: null,
          prompt_text: null,
          structured_tags: [],
          tags_count: { style: 0, material: 3, colors: 0 },
        }),
      ]),
    )

    const incomplete = wrapper.findAll('.tag-stub').find((tag) => tag.text() === '提示词信息不完整')
    expect(incomplete?.attributes('data-color')).toBe('gray')
    expect(wrapper.text()).toContain('标签数量：3')
    const rows = wrapper.findAll('.category-row').map((row) => row.text())
    expect(rows.some((text) => text.includes('风格'))).toBe(true)
    expect(rows.some((text) => text.includes('面料'))).toBe(true)
    expect(rows.some((text) => text.includes('主色'))).toBe(false)
  })
})
