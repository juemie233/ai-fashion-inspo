/**
 * 分析记录批量对比弹窗（AnalysisCompareBatchModal）测试。
 *
 * 重点：后端在「成功记录不足 2 条」时返回 tag_diff=null；此时不能把每条记录的全部标签
 * 都标成「差异标签」（commonTagSet 为空会导致 every tag differing），而应提示
 * 「成功记录不足 2 条，无法计算差异」并保持普通标签样式。
 * 另外验证对比列在窄屏下可换行（compare-columns / compare-column 类）与弹窗宽度不固定 1080px。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内聚 Arco 桩组件，按引用查找更稳 */

import { defineComponent, h } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import AnalysisCompareBatchModal from '../AnalysisCompareBatchModal.vue'
import type { CompareBatchData, CompareBatchRecord } from '@/types/analysis'

vi.mock('@/api/inspirations', () => ({ getFileUrl: (path: string) => `/files/${path}` }))

const tagStub = defineComponent({
  name: 'ATag',
  props: { color: { type: String, default: '' } },
  render() {
    return h('span', { class: 'tag-stub', 'data-color': this.color }, this.$slots.default?.())
  },
})
const passthrough = (name: string) =>
  defineComponent({
    name,
    render() {
      return h('div', this.$slots.default?.())
    },
  })
const modalStub = defineComponent({
  name: 'AModal',
  props: { visible: Boolean, width: { type: [String, Number], default: '' } },
  render() {
    return h('div', { class: 'modal-stub', 'data-width': String(this.width) }, [
      this.$slots.default?.(),
      this.$slots.title?.(),
    ])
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
const emptyStub = defineComponent({
  name: 'AEmpty',
  props: { description: { type: String, default: '' } },
  render() {
    return h('div', { class: 'empty-stub' }, this.description)
  },
})
const tooltipStub = defineComponent({
  name: 'ATooltip',
  render() {
    return h('span', this.$slots.default?.())
  },
})

function record(id: number, over: Partial<CompareBatchRecord> = {}): CompareBatchRecord {
  return {
    id,
    inspiration_id: 'i1',
    model_name: `model-${id}`,
    prompt_version: null,
    processing_time_ms: 1200,
    error: null,
    status: 'success',
    created_at: '2026-01-01T00:00:00Z',
    tags: [
      { name: '通勤', category: 'scene', confidence: 0.9 },
      { name: '针织', category: 'material', confidence: 0.8 },
    ],
    ...over,
  }
}

function makeData(over: Partial<CompareBatchData> = {}): CompareBatchData {
  return {
    inspiration_id: 'i1',
    thumbnail_path: null,
    file_path: null,
    analyses: [record(1), record(2)],
    analyses_count: 2,
    tag_diff: null,
    time_comparison: [],
    ...over,
  }
}

function mountModal(data: CompareBatchData) {
  return mount(AnalysisCompareBatchModal, {
    props: { visible: true, loading: false, data },
    global: {
      stubs: {
        'a-modal': modalStub,
        'a-card': cardStub,
        'a-tag': tagStub,
        'a-tooltip': tooltipStub,
        'a-empty': emptyStub,
        'a-spin': passthrough('ASpin'),
      },
    },
  })
}

describe('AnalysisCompareBatchModal · tag_diff 为 null', () => {
  it('显示「成功记录不足 2 条，无法计算差异」，不把全部标签标成差异', () => {
    // 两个成功记录各 2 个标签；tag_diff=null 时 commonTagSet 为空，
    // 旧实现会把每个标签都标成 orangered（差异标签）
    const wrapper = mountModal(makeData({ tag_diff: null }))

    expect(wrapper.text()).toContain('成功记录不足 2 条，无法计算差异')
    const tags = wrapper.findAll('.tag-stub')
    expect(tags.length).toBeGreaterThan(0)
    expect(tags.filter((t) => t.attributes('data-color') === 'orangered')).toHaveLength(0)
    // 图例（共有标签/差异标签）与差异汇总卡片不应出现
    expect(wrapper.text()).not.toContain('差异汇总')
    expect(wrapper.text()).not.toContain('共有标签')
  })

  it('一成功一失败（成功记录不足 2 条）同样不标差异', () => {
    const failed = record(2, {
      status: 'failed',
      error: '模型超时',
      tags: [],
    })
    const wrapper = mountModal(
      makeData({ analyses: [record(1), failed], analyses_count: 2, tag_diff: null }),
    )

    expect(wrapper.text()).toContain('成功记录不足 2 条，无法计算差异')
    expect(
      wrapper.findAll('.tag-stub').filter((t) => t.attributes('data-color') === 'orangered'),
    ).toHaveLength(0)
  })
})

describe('AnalysisCompareBatchModal · 有 tag_diff 时', () => {
  it('共有标签与差异标签按 tag_diff 着色，并展示差异汇总', () => {
    const data = makeData({
      analyses: [
        record(1, {
          tags: [
            { name: '通勤', category: 'scene', confidence: 0.9 },
            { name: '针织', category: 'material', confidence: 0.8 },
          ],
        }),
        record(2, {
          tags: [
            { name: '通勤', category: 'scene', confidence: 0.9 },
            { name: '牛仔', category: 'material', confidence: 0.8 },
          ],
        }),
      ],
      tag_diff: {
        common: ['通勤'],
        differing: [
          { name: '针织', log_ids: [1] },
          { name: '牛仔', log_ids: [2] },
        ],
        common_analysis_ids: [1, 2],
      },
    })
    const wrapper = mountModal(data)

    expect(wrapper.text()).not.toContain('成功记录不足 2 条，无法计算差异')
    expect(wrapper.text()).toContain('差异汇总')
    const tags = wrapper.findAll('.tag-stub')
    const common = tags.filter((t) => t.text() === '通勤')
    expect(common.every((t) => t.attributes('data-color') === 'arcoblue')).toBe(true)
    const differing = tags.filter((t) => t.text() === '针织' || t.text() === '牛仔')
    expect(differing.every((t) => t.attributes('data-color') === 'orangered')).toBe(true)
  })
})

describe('AnalysisCompareBatchModal · 窄屏布局', () => {
  it('对比列使用可换行的 compare-columns / compare-column，弹窗宽度不写死 1080px', () => {
    const wrapper = mountModal(makeData())

    expect(wrapper.findAll('.compare-columns').length).toBeGreaterThanOrEqual(2)
    expect(wrapper.findAll('.compare-column').length).toBeGreaterThanOrEqual(4)
    const width = wrapper.find('.modal-stub').attributes('data-width') ?? ''
    expect(width).toContain('100vw')
  })
})

describe('AnalysisCompareBatchModal · 提示词展示', () => {
  it('有原文时并排展示提示词；版本原文缺失时给出说明', () => {
    const wrapper = mountModal(
      makeData({
        analyses: [
          record(1, {
            prompt_version: 'v1',
            prompt_name: '模板一',
            prompt_text: '请分析这张穿搭图并只输出 JSON',
          }),
          record(2, { prompt_version: 'v2', prompt_text: null }),
        ],
      }),
    )

    expect(wrapper.text()).toContain('模板一')
    expect(wrapper.find('.prompt-text').text()).toBe('请分析这张穿搭图并只输出 JSON')
    expect(wrapper.text()).toContain('未找到提示词（Prompt v2）的原文')
  })
})
