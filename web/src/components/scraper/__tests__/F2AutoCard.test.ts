/**
 * F2AutoCard 测试：收藏模式自动获取的收藏夹保存与检测修复按钮。
 *
 * 这里只锁交互接线：具体调度/持久化在后端测试；前端必须把选中的收藏夹 ID
 * 正确转成 collect_ids 下发，并区分「自动配置修复」与「收藏夹扫描修复」两个接口。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内联 Arco 桩组件 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { __resetF2ImportStateForTests } from '@/composables/useF2Import'
import F2AutoCard from '../F2AutoCard.vue'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

beforeEach(() => {
  vi.clearAllMocks()
  __resetF2ImportStateForTests()
})

const stubs = {
  ACard: defineComponent({
    name: 'ACard',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  ASpin: defineComponent({
    name: 'ASpin',
    render() {
      return h('div', this.$slots.default?.())
    },
  }),
  ASwitch: defineComponent({ name: 'ASwitch', template: '<span class="switch" />' }),
  AInputNumber: defineComponent({
    name: 'AInputNumber',
    props: { modelValue: { type: Number, default: 24 } },
    template: '<input class="interval" type="number" :value="modelValue" />',
  }),
  ASelect: defineComponent({
    name: 'ASelect',
    props: { modelValue: { type: [String, Array], default: '' } },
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
    emits: ['click'],
    render() {
      return h('button', { onClick: () => this.$emit('click') }, this.$slots.default?.())
    },
  }),
}

function statusResponse() {
  return {
    available: true,
    reason: '可用',
    authors: 1,
    unknown_authors: [],
    f2_dir: 'C:/f2',
    root: 'C:/f2/Download/douyin/post',
    like_root: 'C:/f2/Download/douyin/like',
    collect_root: 'C:/f2/Download/douyin/collect',
    like_user: 'https://www.douyin.com/user/sec',
    like_available: true,
    like_reason: '已配置主页链接',
    collect_available: true,
    collect_reason: '已配置主页链接',
    profiles_available: true,
    profiles_reason: '可用',
    like_max_counts: 0,
    fetch_since_days: 14,
    auto: {
      enabled: true,
      mode: 'collection',
      interval_hours: 24,
      skip_live: false,
      available: true,
      reason: '可用',
      like_available: true,
      like_reason: '已配置主页链接',
      collection_unsupported: false,
      collect_ids: ['111'],
      authors: 1,
      last_task_at: null,
      next_due_at: null,
      running_task_id: null,
      running: null,
    },
  }
}

describe('F2AutoCard 收藏模式', () => {
  it('保存自动收藏夹时把收藏夹 ID 转成 collect_ids 下发', async () => {
    mocks.get.mockResolvedValue({ data: statusResponse() })
    mocks.put.mockResolvedValue({
      data: { message: '已保存', auto: statusResponse().auto },
    })
    const wrapper = mount(F2AutoCard, { global: { stubs } })
    await flushPromises()

    const save = wrapper.findAll('button').find((b) => b.text().includes('保存自动收藏夹'))
    expect(save).toBeTruthy()
    await save!.trigger('click')
    await flushPromises()

    expect(mocks.put).toHaveBeenCalledWith('/scraper/f2-auto', null, {
      params: {
        enabled: true,
        interval_hours: 24,
        persist: true,
        mode: 'collection',
        collect_ids: '111',
      },
    })
    wrapper.unmount()
  })

  it('收藏夹检测/修复按钮调用扫描诊断接口，而不是自动配置修复接口', async () => {
    mocks.get.mockResolvedValue({ data: statusResponse() })
    mocks.post.mockResolvedValue({
      data: {
        state: 'ok',
        ok: true,
        cookie_source: 'conf/app.yaml',
        cookie_len: 1200,
        cookie_fields: 30,
        has_sessionid: true,
        folders_count: 2,
        issues: [],
        next_steps: [],
        repairs: [],
      },
    })
    const wrapper = mount(F2AutoCard, { global: { stubs } })
    await flushPromises()

    const repair = wrapper.findAll('button').find((b) => b.text().includes('检测并修复收藏夹'))
    expect(repair).toBeTruthy()
    await repair!.trigger('click')
    await flushPromises()

    expect(mocks.post).toHaveBeenCalledWith('/scraper/f2-collects/repair')
    wrapper.unmount()
  })
})
