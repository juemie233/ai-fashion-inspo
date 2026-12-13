/** F2CookieRefresh：一键 Cookie 刷新按钮的请求参数、成功事件与错误提示。 */

/* eslint-disable vue/one-component-per-file -- 单文件内联 Arco 桩组件 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { Message } from '@arco-design/web-vue'
import F2CookieRefresh from '../F2CookieRefresh.vue'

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

describe('F2CookieRefresh', () => {
  it('点击后按所选浏览器读取 Cookie，并通知父组件刷新状态', async () => {
    mocks.post.mockResolvedValue({
      data: {
        ok: true,
        browser: 'edge',
        cookie_source: 'conf/app.yaml',
        cookie_fields: 68,
        cookie_len: 7582,
      },
    })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const wrapper = mount(F2CookieRefresh, { global: { stubs } })

    const btn = wrapper.find('button')
    await btn.trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/scraper/f2-cookie/refresh', null, {
      params: { browser: 'edge' },
    })
    expect(wrapper.emitted('refreshed')?.[0]?.[0]).toMatchObject({
      ok: true,
      browser: 'edge',
    })
    expect(success).toHaveBeenCalled()
    success.mockRestore()
    wrapper.unmount()
  })

  it('失败时提示后端原因，不发出 refreshed 事件', async () => {
    mocks.post.mockRejectedValue({
      response: { data: { detail: '浏览器未登录抖音' } },
    })
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    const wrapper = mount(F2CookieRefresh, { global: { stubs } })

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(error).toHaveBeenCalledWith('浏览器未登录抖音')
    expect(wrapper.emitted('refreshed')).toBeUndefined()
    error.mockRestore()
    wrapper.unmount()
  })

  it('Cookie 已写入但接口暂时无法验证时给出 warning', async () => {
    mocks.post.mockResolvedValue({
      data: {
        ok: true,
        browser: 'edge',
        cookie_source: 'conf/app.yaml',
        cookie_fields: 68,
        cookie_len: 7582,
        verified: false,
        state: 'api_error',
        message: 'Cookie 已写入，但暂时无法通过抖音接口验证',
      },
    })
    const warning = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    const wrapper = mount(F2CookieRefresh, { global: { stubs } })

    await wrapper.find('button').trigger('click')
    await flushPromises()

    expect(warning).toHaveBeenCalled()
    expect(wrapper.emitted('refreshed')?.[0]?.[0]).toMatchObject({
      verified: false,
      state: 'api_error',
    })
    warning.mockRestore()
    wrapper.unmount()
  })
})
