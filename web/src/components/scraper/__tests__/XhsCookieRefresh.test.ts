/** XhsCookieRefresh：一键获取小红书 Cookie 的请求参数、成功事件与错误提示。 */

/* eslint-disable vue/one-component-per-file -- 单文件内联 Arco 桩组件 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { Message } from '@arco-design/web-vue'
import XhsCookieRefresh from '../XhsCookieRefresh.vue'

const mocks = vi.hoisted(() => ({
  post: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

const stubs = {
  ASelect: defineComponent({
    name: 'ASelect',
    props: { modelValue: { type: String, default: 'edge' } },
    render() {
      return h('div', { class: 'select' }, this.$slots.default?.())
    },
  }),
  AOption: defineComponent({
    name: 'AOption',
    render() {
      return h('span', this.$slots.default?.())
    },
  }),
  AButton: defineComponent({
    name: 'AButton',
    props: { loading: { type: Boolean, default: false } },
    emits: ['click'],
    render() {
      return h(
        'button',
        { disabled: this.loading, onClick: () => this.$emit('click') },
        this.$slots.default?.(),
      )
    },
  }),
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
})

describe('XhsCookieRefresh', () => {
  it('点击后按所选浏览器获取小红书 Cookie，并通知父组件刷新状态', async () => {
    mocks.post.mockResolvedValue({
      data: {
        ok: true,
        browser: 'edge',
        cookie_source: 'cookies/xiaohongshu_cookies.json',
        cookie_fields: 12,
        verified: true,
        state: 'valid',
      },
    })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const wrapper = mount(XhsCookieRefresh, { global: { stubs } })

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/scraper/xhs-cookie/refresh', null, {
      params: { browser: 'edge' },
    })
    expect(wrapper.emitted('refreshed')?.[0]?.[0]).toMatchObject({
      ok: true,
      browser: 'edge',
    })
    expect(success).toHaveBeenCalledWith('已从 edge 读取小红书 Cookie（12 个字段），登录态已验证')
    success.mockRestore()
    wrapper.unmount()
  })

  it('失败时提示后端原因，不发出 refreshed 事件', async () => {
    mocks.post.mockRejectedValue({
      response: { data: { detail: '浏览器未登录小红书' } },
    })
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    const wrapper = mount(XhsCookieRefresh, { global: { stubs } })

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(error).toHaveBeenCalledWith('浏览器未登录小红书')
    expect(wrapper.emitted('refreshed')).toBeUndefined()
    error.mockRestore()
    wrapper.unmount()
  })

  it('Cookie 已写入但接口暂时无法验证时给出 warning', async () => {
    mocks.post.mockResolvedValue({
      data: {
        ok: true,
        browser: 'edge',
        cookie_fields: 12,
        verified: false,
        state: 'unknown',
        message: 'Cookie 已写入，但暂时无法验证登录态（网络或风控）',
      },
    })
    const warning = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    const wrapper = mount(XhsCookieRefresh, { global: { stubs } })

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(warning).toHaveBeenCalled()
    expect(wrapper.emitted('refreshed')?.[0]?.[0]).toMatchObject({
      verified: false,
      state: 'unknown',
    })
    warning.mockRestore()
    wrapper.unmount()
  })
})
