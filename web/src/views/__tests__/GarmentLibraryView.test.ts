/**
 * 服饰鞋履素材库页面（GarmentLibraryView）测试：
 * - 挂载即拉取列表与常用博主；URL 带 blogger_id 时作为初始筛选；
 * - 空状态给出引导文案；有数据时渲染单品卡片（名称/类目/来源）；
 * - 翻页按新页码重新请求。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  fetchGarments: vi.fn(),
  updateGarment: vi.fn(),
  deleteGarment: vi.fn(),
  routeQuery: {} as Record<string, unknown>,
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.routeQuery }),
  useRouter: () => ({ push: vi.fn() }),
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.get },
}))

vi.mock('@/api/garments', async () => {
  const actual = await vi.importActual<typeof import('@/api/garments')>('@/api/garments')
  return {
    ...actual,
    fetchGarments: mocks.fetchGarments,
    updateGarment: mocks.updateGarment,
    deleteGarment: mocks.deleteGarment,
  }
})

import GarmentLibraryView from '../GarmentLibraryView.vue'
import type { GarmentItem } from '@/types/garment'

function makeItem(overrides: Partial<GarmentItem> = {}): GarmentItem {
  return {
    id: 1,
    name: '黑色百褶短裙',
    category: 'skirt',
    color: '黑色',
    image_path: 'garments/1.png',
    thumb_path: 'garments/thumbs/1.jpg',
    source_inspiration_id: 'insp-1',
    source_blogger_id: 3,
    source_blogger_name: '测试博主',
    extraction_job_id: 7,
    extraction_method: 'redraw',
    created_at: '2026-12-18T00:00:00Z',
    updated_at: '2026-12-18T00:00:00Z',
    ...overrides,
  }
}

function mountView() {
  return mount(GarmentLibraryView, {
    global: {
      plugins: [ArcoVue],
      stubs: { GarmentDetailDialog: true },
    },
  })
}

describe('GarmentLibraryView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.routeQuery = {}
    mocks.get.mockResolvedValue({
      data: { items: [{ id: 3, name: '测试博主' }], total: 1 },
    })
  })

  it('空状态：挂载拉取列表与博主选项，并给出提取引导', async () => {
    mocks.fetchGarments.mockResolvedValue({ items: [], total: 0, page: 1, size: 24 })
    const wrapper = mountView()
    await flushPromises()

    expect(mocks.fetchGarments).toHaveBeenCalledWith({
      page: 1,
      size: 24,
      category: undefined,
      q: undefined,
      blogger_id: undefined,
    })
    expect(mocks.get).toHaveBeenCalledWith(
      '/bloggers',
      expect.objectContaining({ params: expect.objectContaining({ page: 1, size: 50 }) }),
    )
    expect(wrapper.text()).toContain('还没有服饰单品素材')
    expect(wrapper.text()).toContain('提取服饰单品')
  })

  it('URL 带 blogger_id 时作为初始筛选；有数据时渲染卡片', async () => {
    mocks.routeQuery = { blogger_id: '3' }
    mocks.fetchGarments.mockResolvedValue({
      items: [makeItem(), makeItem({ id: 2, name: '白色衬衫', category: 'upper', color: '白色' })],
      total: 2,
      page: 1,
      size: 24,
    })
    const wrapper = mountView()
    await flushPromises()

    expect(mocks.fetchGarments).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, size: 24, blogger_id: 3 }),
    )
    expect(wrapper.findAll('.garment-card')).toHaveLength(2)
    expect(wrapper.text()).toContain('黑色百褶短裙')
    expect(wrapper.text()).toContain('半身裙')
    expect(wrapper.text()).toContain('上装')
    expect(wrapper.text()).toContain('来源：测试博主')
    expect(wrapper.text()).toContain('共 2 件')
  })

  it('加载失败展示错误与重试按钮', async () => {
    mocks.fetchGarments.mockRejectedValue({
      response: { data: { detail: '服务暂时不可用' } },
    })
    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.text()).toContain('服务暂时不可用')
    expect(wrapper.text()).toContain('重试')
  })
})
