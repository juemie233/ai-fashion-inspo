/** 采集历史公共卡片：标题/总数/刷新/插槽/分页事件接线。 */

/* eslint-disable vue/one-component-per-file -- 单文件内联最小桩组件，便于断言 */

import { defineComponent, h } from 'vue'
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import TaskHistoryCard from '../TaskHistoryCard.vue'

const TaskListStub = defineComponent({
  name: 'TaskList',
  props: {
    tasks: { type: Array, default: () => [] },
    loading: { type: Boolean, default: false },
    canViewResults: { type: Function, default: undefined },
  },
  emits: ['results'],
  render() {
    return h('div', { class: 'task-list-stub' })
  },
})

const CardStub = defineComponent({
  name: 'ACard',
  props: { title: { type: String, default: '' } },
  render() {
    return h('div', { class: 'card-stub' }, [
      h('span', { class: 'card-title' }, this.title),
      this.$slots.extra?.(),
      this.$slots.default?.(),
      this.$slots.results?.(),
    ])
  },
})

const stubs = {
  TaskList: TaskListStub,
  ACard: CardStub,
  ASpace: defineComponent({
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  AButton: defineComponent({
    emits: ['click'],
    render() {
      return h('button', { onClick: () => this.$emit('click') }, this.$slots.default?.())
    },
  }),
  AEmpty: defineComponent({
    props: { description: { type: String, default: '' } },
    render() {
      return h('div', { class: 'empty-stub' }, this.description as string)
    },
  }),
  APagination: defineComponent({
    emits: ['change'],
    render() {
      return h('button', { class: 'page-stub', onClick: () => this.$emit('change', 2) })
    },
  }),
}

describe('TaskHistoryCard', () => {
  it('渲染公共标题/总数/结果插槽并转发刷新与翻页事件', async () => {
    const tasks = [{ id: 1, title: 'Spider_XHS' }] as never
    const wrapper = mount(TaskHistoryCard, {
      props: {
        title: '小红书采集历史（Spider_XHS）',
        tasks,
        loading: false,
        total: 30,
        page: 1,
        pageSize: 10,
        hasActive: true,
        emptyText: '暂无任务',
      },
      slots: { results: () => h('div', { class: 'results-slot' }, '结果面板') },
      global: { stubs },
    })

    expect(wrapper.find('.card-title').text()).toBe('小红书采集历史（Spider_XHS）')
    expect(wrapper.text()).toContain('共 30 条')
    expect(wrapper.text()).toContain('有任务进行中')
    expect(wrapper.find('.task-list-stub').exists()).toBe(true)
    expect(wrapper.find('.results-slot').text()).toBe('结果面板')
    expect(wrapper.find('.page-stub').exists()).toBe(true)

    await wrapper.find('button').trigger('click')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    await wrapper.find('.page-stub').trigger('click')
    expect(wrapper.emitted('page-change')?.[0]).toEqual([2])
  })

  it('空列表展示传入空态，不渲染 TaskList', () => {
    const wrapper = mount(TaskHistoryCard, {
      props: {
        title: '采集历史',
        tasks: [],
        loading: false,
        total: 0,
        page: 1,
        pageSize: 10,
        hasActive: false,
        emptyText: '暂无 Spider_XHS 采集任务',
      },
      global: { stubs },
    })
    expect(wrapper.text()).toContain('暂无 Spider_XHS 采集任务')
    expect(wrapper.find('.task-list-stub').exists()).toBe(false)
  })
})
