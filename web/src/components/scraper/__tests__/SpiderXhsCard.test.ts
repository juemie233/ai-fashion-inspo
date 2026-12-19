/**
 * SpiderXhsCard：环境状态检查、搜索/链接两种模式提交参数、不可用状态拦截。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内联 Arco 桩组件 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { Message } from '@arco-design/web-vue'
import SpiderXhsCard from '../SpiderXhsCard.vue'

const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))

vi.mock('@/api/client', () => ({ default: mocks }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const AVAILABLE_STATUS = {
  available: true,
  dir: 'C:/Spider_XHS',
  dir_ok: true,
  python: 'D:/miniconda/envs/spider_xhs/python.exe',
  python_ok: true,
  bridge_script: 'backend/scripts/spider_xhs_bridge.py',
  bridge_script_ok: true,
  cookie_ok: true,
  node_ok: true,
  node: 'D:/nodejs/node.exe',
  warnings: [],
  reasons: [],
}

const stubs = {
  XhsCookieRefresh: true,
  ACard: defineComponent({
    name: 'ACard',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  ATag: defineComponent({
    name: 'ATag',
    render() {
      return h('span', this.$slots.default?.())
    },
  }),
  ASpace: defineComponent({
    name: 'ASpace',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  AAlert: defineComponent({
    name: 'AAlert',
    props: { title: { type: String, default: '' } },
    render() {
      return h('div', { class: 'alert-stub' }, [
        this.title,
        this.$slots.title?.(),
        this.$slots.default?.(),
      ])
    },
  }),
  AButton: defineComponent({
    name: 'AButton',
    props: {
      loading: { type: Boolean, default: false },
      disabled: { type: Boolean, default: false },
    },
    emits: ['click'],
    render() {
      return h(
        'button',
        {
          disabled: this.disabled || this.loading,
          onClick: () => {
            if (!this.disabled && !this.loading) this.$emit('click')
          },
        },
        this.$slots.default?.(),
      )
    },
  }),
  AInput: defineComponent({
    name: 'AInput',
    props: { modelValue: { type: String, default: '' } },
    emits: ['update:modelValue'],
    render() {
      return h('input', {
        class: 'input-stub',
        value: this.modelValue,
        onInput: (e: Event) => {
          this.$emit('update:modelValue', (e.target as HTMLInputElement).value)
        },
      })
    },
  }),
  AInputNumber: defineComponent({
    name: 'AInputNumber',
    props: { modelValue: { type: Number, default: 20 } },
    emits: ['update:modelValue'],
    render() {
      return h('input', { class: 'number-stub', type: 'number', value: this.modelValue })
    },
  }),
  ASelect: defineComponent({
    name: 'ASelect',
    props: { modelValue: { type: [String, Number], default: '' } },
    emits: ['update:modelValue'],
    render() {
      return h('div', { class: 'select-stub' })
    },
  }),
}

function mountCard() {
  return mount(SpiderXhsCard, { global: { stubs } })
}

function findStartButton(wrapper: ReturnType<typeof mountCard>) {
  const button = wrapper.findAll('button').find((item) => item.text().includes('开始采集'))
  expect(button, '应渲染「开始采集」按钮').toBeTruthy()
  return button!
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.get.mockResolvedValue({ data: AVAILABLE_STATUS })
  mocks.post.mockResolvedValue({
    data: { task_id: 42, status: 'pending', message: '已创建 Spider_XHS 采集任务 #42（search）' },
  })
})

describe('SpiderXhsCard', () => {
  it('挂载时检查运行环境，关键词搜索提交完整参数并提示任务号', async () => {
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const wrapper = mountCard()
    await flushPromises()

    expect(mocks.get).toHaveBeenCalledWith('/spider-xhs/status')
    expect(wrapper.text()).toContain('运行环境就绪')

    // 未填关键词时按钮禁用
    expect(findStartButton(wrapper).attributes('disabled')).toBeDefined()

    await wrapper.find('input.input-stub').setValue('秋冬通勤穿搭')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/spider-xhs/fetch', {
      mode: 'search',
      limit: 20,
      query: '秋冬通勤穿搭',
      sort_type: 0,
      note_type: 0,
    })
    expect(wrapper.emitted('submitted')?.[0]).toEqual([42])
    expect(wrapper.text()).toContain('已创建 Spider_XHS 采集任务 #42')
    expect(success).toHaveBeenCalled()
    success.mockRestore()
  })

  it('切到单篇笔记模式时提交 url，不携带搜索参数', async () => {
    const wrapper = mountCard()
    await flushPromises()

    const selects = wrapper.findAllComponents({ name: 'ASelect' })
    selects[0].vm.$emit('update:modelValue', 'note')
    await flushPromises()

    await wrapper.find('input.input-stub').setValue('https://www.xiaohongshu.com/explore/abc123')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/spider-xhs/fetch', {
      mode: 'note',
      limit: 20,
      url: 'https://www.xiaohongshu.com/explore/abc123',
    })
  })

  it('环境未就绪时展示原因并禁用提交', async () => {
    mocks.get.mockResolvedValue({
      data: {
        ...AVAILABLE_STATUS,
        available: false,
        python: null,
        python_ok: false,
        reasons: ['未找到 Spider_XHS 独立环境 Python'],
      },
    })
    const wrapper = mountCard()
    await flushPromises()

    expect(wrapper.text()).toContain('Spider_XHS 运行环境未就绪')
    expect(wrapper.text()).toContain('未找到 Spider_XHS 独立环境 Python')
    expect(findStartButton(wrapper).attributes('disabled')).toBeDefined()

    await wrapper.find('input.input-stub').setValue('秋冬通勤穿搭')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mocks.post).not.toHaveBeenCalled()
  })
})
