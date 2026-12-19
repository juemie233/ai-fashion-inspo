/**
 * 素材管理页「数据维护」Tab 测试。
 *
 * 验证：新增 tab 可从 URL 恢复 / 切换并同步 `?tab=maintenance`（保留其它 query）、
 * 非法值回退概览、维护面板真实渲染，以及重置成功后概览统计与模型 / 标签共享状态刷新。
 * 其余管理子组件会自行发请求，这里统一替身，只保留数据维护面板真实挂载。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
  replace: vi.fn(),
  push: vi.fn(),
  apiGet: vi.fn(),
  batchTrash: vi.fn(),
  resetAllData: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.query }),
  useRouter: () => ({ replace: mocks.replace, push: mocks.push }),
}))
vi.mock('@/api/client', () => ({
  default: { get: mocks.apiGet, post: vi.fn() },
}))
vi.mock('@/api/inspirations', () => ({ batchTrash: mocks.batchTrash }))
vi.mock('@/api/admin', async () => {
  const actual = await vi.importActual<typeof import('@/api/admin')>('@/api/admin')
  return { ...actual, resetAllData: mocks.resetAllData }
})
vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import AdminView from '../AdminView.vue'
import AdminMaintenancePanel from '@/components/admin/AdminMaintenancePanel.vue'

/** 会自行请求后端的管理子组件一律替身；只保留数据维护面板真实渲染 */
const STUBS = {
  AdminServiceHealth: true,
  AdminStatCards: true,
  AdminDistStats: true,
  AdminLargeFiles: true,
  AdminAiReview: true,
  AdminPhoneCrop: true,
  AdminTrash: true,
}

function mountView() {
  return mount(AdminView, {
    global: {
      plugins: [ArcoVue, createPinia()],
      stubs: STUBS,
    },
  })
}

type ViewWrapper = ReturnType<typeof mountView>

function activeTabOf(wrapper: ViewWrapper): string {
  return (wrapper.vm as unknown as { activeTab: string }).activeTab
}

function setActiveTab(wrapper: ViewWrapper, tab: string) {
  ;(wrapper.vm as unknown as { activeTab: string }).activeTab = tab
}

function statsCalls(): number {
  return mocks.apiGet.mock.calls.filter(([url]) => url === '/admin/stats').length
}

enableAutoUnmount(afterEach)

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
  setActivePinia(createPinia())
  mocks.query = {}
  mocks.resetAllData.mockReset()
  mocks.resetAllData.mockResolvedValue({
    message: '所有数据已重置',
    snapshot: '/storage/_pre_reset_snapshot/20261215_101010_000000',
  })
  mocks.apiGet.mockReset()
  mocks.apiGet.mockImplementation((url: string) => {
    if (url === '/admin/stats') return Promise.resolve({ data: { total_inspirations: 0 } })
    if (url.startsWith('/admin/largest-files')) return Promise.resolve({ data: [] })
    if (url === '/ai/models') {
      return Promise.resolve({ data: { models: [], active_model: '', embedding_model: '' } })
    }
    if (url === '/tags') return Promise.resolve({ data: [] })
    return Promise.resolve({ data: {} })
  })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('AdminView 数据维护 Tab', () => {
  it('Tab 栏包含「数据维护」，默认仍为概览；切到数据维护写入 URL 并保留其它 query', async () => {
    mocks.query = { foo: 'bar' }
    const wrapper = mountView()
    await flushPromises()

    expect(activeTabOf(wrapper)).toBe('overview')
    expect(mocks.replace).not.toHaveBeenCalled()
    const tabTitles = wrapper.findAll('.arco-tabs-tab').map((t) => t.text())
    expect(tabTitles).toEqual(
      expect.arrayContaining(['概览', '疑似 AI 素材', '手机图剪裁', '垃圾桶', '数据维护']),
    )

    setActiveTab(wrapper, 'maintenance')
    await flushPromises()

    expect(mocks.replace).toHaveBeenCalledWith({
      query: expect.objectContaining({ tab: 'maintenance', foo: 'bar' }),
    })
    expect(wrapper.find('.arco-tabs-content-item-active').text()).toContain('重置所有数据')
  })

  it('URL ?tab=maintenance 可恢复数据维护 Tab 并渲染重置入口与说明', async () => {
    mocks.query = { tab: 'maintenance' }
    const wrapper = mountView()
    await flushPromises()

    expect(activeTabOf(wrapper)).toBe('maintenance')
    const activePane = wrapper.find('.arco-tabs-content-item-active')
    expect(activePane.text()).toContain('重置所有数据')
    expect(activePane.text()).toContain('不可恢复')
    expect(wrapper.text()).toContain('概览、剪裁、垃圾桶与数据维护')
    expect(wrapper.findComponent(AdminMaintenancePanel).exists()).toBe(true)
  })

  it('非法 tab 回退概览；切回概览时删除 tab 但保留其它 query', async () => {
    mocks.query = { tab: 'oops', foo: 'bar' }
    const wrapper = mountView()
    await flushPromises()

    expect(activeTabOf(wrapper)).toBe('overview')

    setActiveTab(wrapper, 'maintenance')
    await flushPromises()
    mocks.replace.mockClear()

    setActiveTab(wrapper, 'overview')
    await flushPromises()
    const query = mocks.replace.mock.calls.at(-1)?.[0]?.query ?? {}
    expect(query.tab).toBeUndefined()
    expect(query.foo).toBe('bar')
  })

  it('数据维护中完成重置后刷新概览统计，并刷新模型 / 标签共享 store', async () => {
    mocks.query = { tab: 'maintenance' }
    const wrapper = mountView()
    await flushPromises()

    // 首屏只加载过一次概览统计
    expect(statsCalls()).toBe(1)
    expect(mocks.apiGet.mock.calls.some(([url]) => url === '/ai/models')).toBe(false)
    expect(mocks.apiGet.mock.calls.some(([url]) => url === '/tags')).toBe(false)

    const panel = wrapper.findComponent(AdminMaintenancePanel)
    const panelButton = (text: string) => {
      const hit = panel.findAll('button').find((b) => b.text().includes(text))
      expect(hit, `维护面板应存在按钮「${text}」`).toBeTruthy()
      return hit!
    }

    // 三步确认：按钮 → Popconfirm → 输入 DELETE
    await panelButton('重置所有数据').trigger('click')
    await nextTick()
    const popconfirm = panel.findComponent({ name: 'Popconfirm' })
    expect(popconfirm.exists()).toBe(true)
    popconfirm.vm.$emit('ok')
    await nextTick()
    const input = panel.find<HTMLInputElement>('input[placeholder="输入 DELETE"]')
    expect(input.exists()).toBe(true)
    await input.setValue('DELETE')
    await nextTick()
    await panelButton('确认重置').trigger('click')
    await flushPromises()

    expect(mocks.resetAllData).toHaveBeenCalledTimes(1)
    // 父页面重新加载概览统计（stats + largest-files），避免继续显示重置前的旧数字
    expect(statsCalls()).toBe(2)
    // 模型 store 与标签 store 均已刷新
    expect(mocks.apiGet.mock.calls.some(([url]) => url === '/ai/models')).toBe(true)
    expect(mocks.apiGet.mock.calls.some(([url]) => url === '/tags')).toBe(true)
    expect(String(mocks.message.success.mock.calls[0][0])).toContain('所有数据已重置')
  })
})
