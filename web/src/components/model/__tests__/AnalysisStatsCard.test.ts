/** 统计卡片口径：已成功 = total - unanalyzed（不能把 analyzed 尝试数当成功数）。 */

import { defineComponent, h } from 'vue'
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AnalysisStatsCard from '../AnalysisStatsCard.vue'

const StatCardGridStub = defineComponent({
  name: 'StatCardGrid',
  props: { items: { type: Array, default: () => [] } },
  render() {
    return h('div')
  },
})

describe('AnalysisStatsCard', () => {
  it('「已成功」使用 total - unanalyzed，不直接展示 analyzed（含失败尝试数）', () => {
    const wrapper = mount(AnalysisStatsCard, {
      props: { queueStats: { total: 130, analyzed: 110, unanalyzed: 30, failed: 5 } },
      global: { stubs: { StatCardGrid: StatCardGridStub } },
    })
    const items = wrapper.findComponent(StatCardGridStub).props('items') as Array<{
      title: string
      value: number
    }>
    expect(items.find((item) => item.title === '已成功')?.value).toBe(100)
    expect(items.find((item) => item.title === '未分析')?.value).toBe(30)
    expect(items.find((item) => item.title === '失败')?.value).toBe(5)
    // 不再出现把 analyzed 当「已分析」展示的旧卡片
    expect(items.some((item) => item.title === '已分析')).toBe(false)
  })

  it('字段短暂不一致（total < unanalyzed）时不出现负数', () => {
    const wrapper = mount(AnalysisStatsCard, {
      props: { queueStats: { total: 10, analyzed: 10, unanalyzed: 20, failed: 0 } },
      global: { stubs: { StatCardGrid: StatCardGridStub } },
    })
    const items = wrapper.findComponent(StatCardGridStub).props('items') as Array<{
      title: string
      value: number
    }>
    expect(items.find((item) => item.title === '已成功')?.value).toBe(0)
  })
})
