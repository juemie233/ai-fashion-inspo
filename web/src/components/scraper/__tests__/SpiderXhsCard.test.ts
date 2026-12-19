/**
 * SpiderXhsCard：环境状态检查、搜索/链接两种模式提交参数、不可用状态拦截。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内联 Arco 桩组件 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { Message } from '@arco-design/web-vue'
import SpiderXhsCard from '../SpiderXhsCard.vue'

const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), push: vi.fn() }))

vi.mock('@/api/client', () => ({ default: mocks }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: mocks.push }) }))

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

const cookieRefreshStub = defineComponent({
  name: 'XhsCookieRefresh',
  emits: ['refreshed'],
  render() {
    return h(
      'button',
      {
        class: 'cookie-refresh-stub',
        onClick: () => this.$emit('refreshed', { ok: true }),
      },
      '一键获取小红书 Cookie',
    )
  },
})

const stubs = {
  XhsCookieRefresh: cookieRefreshStub,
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
      return h('input', {
        class: 'number-stub',
        type: 'number',
        value: this.modelValue,
        onInput: (e: Event) => {
          this.$emit('update:modelValue', Number((e.target as HTMLInputElement).value))
        },
      })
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

  it('搜索模式可提交排序与笔记类型参数', async () => {
    const wrapper = mountCard()
    await flushPromises()

    const selects = wrapper.findAllComponents({ name: 'ASelect' })
    selects[1].vm.$emit('update:modelValue', 2)
    selects[2].vm.$emit('update:modelValue', 1)
    await flushPromises()
    await wrapper.find('input.input-stub').setValue('通勤穿搭')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/spider-xhs/fetch', {
      mode: 'search',
      limit: 20,
      query: '通勤穿搭',
      sort_type: 2,
      note_type: 1,
    })
  })

  it('评论模式隐藏数量输入且提交不携带 limit', async () => {
    const wrapper = mountCard()
    await flushPromises()

    const selects = wrapper.findAllComponents({ name: 'ASelect' })
    selects[0].vm.$emit('update:modelValue', 'comments')
    await flushPromises()

    expect(wrapper.find('.number-stub').exists()).toBe(false)
    await wrapper.find('input.input-stub').setValue('https://www.xiaohongshu.com/explore/abc123')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/spider-xhs/fetch', {
      mode: 'comments',
      url: 'https://www.xiaohongshu.com/explore/abc123',
    })
  })

  it('状态检测失败时展示错误、标记检测失败并禁用提交', async () => {
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    mocks.get.mockRejectedValue({ response: { data: { detail: '后端服务不可达' } } })
    const wrapper = mountCard()
    await flushPromises()

    expect(wrapper.text()).toContain('后端服务不可达')
    expect(wrapper.text()).toContain('检测失败')
    expect(findStartButton(wrapper).attributes('disabled')).toBeDefined()
    error.mockRestore()
  })

  it('已有运行状态时手动刷新失败应清空旧状态并展示错误', async () => {
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    mocks.get
      .mockResolvedValueOnce({ data: AVAILABLE_STATUS })
      .mockRejectedValueOnce({ response: { data: { detail: '刷新失败' } } })
    const wrapper = mountCard()
    await flushPromises()
    expect(wrapper.text()).toContain('运行环境就绪')

    const refresh = wrapper.findAll('button').find((item) => item.text().includes('刷新状态'))
    await refresh!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('运行环境就绪')
    expect(wrapper.text()).toContain('刷新失败')
    expect(wrapper.text()).toContain('检测失败')
    error.mockRestore()
  })

  it('提交冲突（409）展示后端原因且不显示任务入口', async () => {
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    mocks.post.mockRejectedValue({
      response: { data: { detail: '已有进行中的 Spider_XHS 采集任务（#7），请等待完成后再试' } },
    })
    const wrapper = mountCard()
    await flushPromises()
    await wrapper.find('input.input-stub').setValue('穿搭')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(error).toHaveBeenCalledWith('已有进行中的 Spider_XHS 采集任务（#7），请等待完成后再试')
    expect(wrapper.text()).not.toContain('去任务中心查看')
    error.mockRestore()
  })

  it('Cookie 刷新成功后重新检测环境状态', async () => {
    const wrapper = mountCard()
    await flushPromises()
    expect(mocks.get).toHaveBeenCalledTimes(1)

    await wrapper.find('.cookie-refresh-stub').trigger('click')
    await flushPromises()
    expect(mocks.get).toHaveBeenCalledTimes(2)
  })

  it('展示状态接口返回的警告信息', async () => {
    mocks.get.mockResolvedValue({
      data: {
        ...AVAILABLE_STATUS,
        node_ok: false,
        warnings: ['未找到 Node.js（Spider_XHS 的 JS 签名脚本需要 Node.js 20+）'],
      },
    })
    const wrapper = mountCard()
    await flushPromises()

    expect(wrapper.text()).toContain('运行环境就绪')
    expect(wrapper.text()).toContain('未找到 Node.js')
  })

  it('提交中禁用按钮，重复点击不会创建多个任务', async () => {
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    let resolvePost: ((value: unknown) => void) | undefined
    mocks.post.mockReturnValue(
      new Promise((resolve) => {
        resolvePost = resolve
      }),
    )
    const wrapper = mountCard()
    await flushPromises()
    await wrapper.find('input.input-stub').setValue('穿搭')
    const button = findStartButton(wrapper)
    await button.trigger('click')
    await wrapper.vm.$nextTick()

    expect(button.attributes('disabled')).toBeDefined()
    await button.trigger('click')
    expect(mocks.post).toHaveBeenCalledTimes(1)

    resolvePost?.({ data: { task_id: 7, status: 'pending', message: '任务 #7' } })
    await flushPromises()
    expect(wrapper.emitted('submitted')?.[0]).toEqual([7])
    success.mockRestore()
  })

  it.each(['user', 'likes', 'collects'] as const)('%s 模式提交 url 与 limit', async (mode) => {
    const wrapper = mountCard()
    await flushPromises()
    const selects = wrapper.findAllComponents({ name: 'ASelect' })
    selects[0].vm.$emit('update:modelValue', mode)
    await flushPromises()

    await wrapper.find('input.input-stub').setValue('https://www.xiaohongshu.com/user/profile/uid1')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/spider-xhs/fetch', {
      mode,
      limit: 20,
      url: 'https://www.xiaohongshu.com/user/profile/uid1',
    })
  })

  it('创建成功后点击「去任务中心查看」跳转 /tasks', async () => {
    const wrapper = mountCard()
    await flushPromises()
    await wrapper.find('input.input-stub').setValue('穿搭')
    await findStartButton(wrapper).trigger('click')
    await flushPromises()

    const link = wrapper.findAll('button').find((item) => item.text().includes('去任务中心查看'))
    expect(link).toBeTruthy()
    await link!.trigger('click')
    expect(mocks.push).toHaveBeenCalledWith('/tasks')
  })

  it('数量输入按 1~200 夹紧后提交', async () => {
    const wrapper = mountCard()
    await flushPromises()
    await wrapper.find('input.input-stub').setValue('穿搭')

    await wrapper.find('input.number-stub').setValue('999')
    await flushPromises()
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mocks.post).toHaveBeenLastCalledWith('/spider-xhs/fetch', {
      mode: 'search',
      limit: 200,
      query: '穿搭',
      sort_type: 0,
      note_type: 0,
    })

    mocks.post.mockClear()
    await wrapper.find('input.number-stub').setValue('0')
    await flushPromises()
    await findStartButton(wrapper).trigger('click')
    await flushPromises()
    expect(mocks.post).toHaveBeenLastCalledWith('/spider-xhs/fetch', {
      mode: 'search',
      limit: 1,
      query: '穿搭',
      sort_type: 0,
      note_type: 0,
    })
  })
})
