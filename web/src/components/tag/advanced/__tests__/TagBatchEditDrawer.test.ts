/** 批量高级编辑抽屉回归：规则/范围一变，旧预览必须失效，空范围不得提交。 */

/* eslint-disable vue/one-component-per-file -- Arco 测试桩集中在本文件 */

import { defineComponent, h, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { Message } from '@arco-design/web-vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TagBatchEditDrawer from '../TagBatchEditDrawer.vue'
import { batchEditTags } from '@/api/tagAdvanced'
import type { BatchEditResult, BatchEditRule } from '@/types/tagAdvanced'

vi.mock('@/api/tagAdvanced', () => ({
  batchEditTags: vi.fn(),
}))

const slotDiv = defineComponent({
  name: 'SlotDiv',
  render() {
    return h('div', this.$slots.default?.())
  },
})

const buttonStub = defineComponent({
  name: 'AButton',
  emits: ['click'],
  render() {
    return h(
      'button',
      { type: 'button', onClick: () => this.$emit('click') },
      this.$slots.default?.(),
    )
  },
})

const ruleFormStub = defineComponent({
  name: 'TagRuleFormStub',
  emits: ['change', 'remove'],
  render() {
    return h('div', { class: 'rule-form-stub' })
  },
})

const PREVIEW: BatchEditResult = {
  dry_run: true,
  preview: [
    {
      tag_id: 1,
      from: '白色毛衣',
      to: '白色',
      action: 'rename',
      conflict: false,
      target: null,
    },
  ],
  preview_total: 1,
  summary: { renamed: 1, merged: 0, skipped: 0, errors: 0 },
}

function mountDrawer(opts: { category?: string } = {}) {
  return mount(TagBatchEditDrawer, {
    props: {
      visible: false,
      initialCategory: opts.category,
    },
    global: {
      stubs: {
        'a-drawer': slotDiv,
        'a-space': slotDiv,
        'a-table': slotDiv,
        'a-table-column': slotDiv,
        'a-tag': slotDiv,
        'a-spin': slotDiv,
        'a-button': buttonStub,
        TagRuleForm: ruleFormStub,
      },
    },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('TagBatchEditDrawer（批量高级编辑）', () => {
  it('规则变化后清空旧预览，执行前要求重新预览', async () => {
    vi.mocked(batchEditTags).mockResolvedValue(PREVIEW)
    const wrapper = mountDrawer({ category: 'style' })
    await wrapper.setProps({ visible: true })
    await nextTick()

    const previewBtn = wrapper.findAllComponents(buttonStub).find((b) => b.text().includes('预览'))
    expect(previewBtn).toBeTruthy()
    await previewBtn!.trigger('click')
    await flushPromises()
    expect(batchEditTags).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.preview-area').exists()).toBe(true)

    const ruleForm = wrapper.findComponent(ruleFormStub)
    ruleForm.vm.$emit('change', {
      type: 'regex_replace',
      pattern: '毛衣$',
      replacement: '',
      scope: { category: 'style' },
    } satisfies BatchEditRule)
    await nextTick()
    expect(wrapper.find('.preview-area').exists()).toBe(false)

    const warningSpy = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    const executeBtn = wrapper.findAllComponents(buttonStub).find((b) => b.text().includes('执行'))
    await executeBtn!.trigger('click')
    expect(warningSpy).toHaveBeenCalledWith('请先预览确认影响范围')
    expect(batchEditTags).toHaveBeenCalledTimes(1)
    warningSpy.mockRestore()
  })

  it('选择了范围但未填具体值时禁止预览，避免退化为全库编辑', async () => {
    const warningSpy = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    const wrapper = mountDrawer()
    await wrapper.setProps({ visible: true })
    await nextTick()
    const ruleForm = wrapper.findComponent(ruleFormStub)
    ruleForm.vm.$emit('change', {
      type: 'regex_replace',
      pattern: '毛衣$',
      replacement: '',
      scope: { category: undefined },
    } satisfies BatchEditRule)
    await nextTick()

    const previewBtn = wrapper.findAllComponents(buttonStub).find((b) => b.text().includes('预览'))
    await previewBtn!.trigger('click')
    expect(warningSpy).toHaveBeenCalledWith('请补全每条规则的作用范围，或选择「全部标签」后再操作')
    expect(batchEditTags).not.toHaveBeenCalled()
    warningSpy.mockRestore()
  })
})
