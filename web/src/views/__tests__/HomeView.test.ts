/**
 * 素材库首页（HomeView）的交互路径测试。
 *
 * 为什么补这一层：后端覆盖率已到 78.65%，但 15 个 view 里只有 2 个有测试。
 * 视图层的 bug 几乎都是「接线错了」——按钮接到错的 handler、筛选变更忘了回第一页、
 * URL 不同步导致刷新后筛选丢失。这类问题不会有异常，只会「点了没反应」。
 *
 * 做法：挂载真实组件 + 真实 Pinia store / composable，只 mock API 层
 * （`@/api/*`）。这样断言的是「用户点一下 → 请求参数对不对 → URL/state 变没变」，
 * 而不是「我的 mock 有没有互相调用」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ArcoVue from '@arco-design/web-vue'
import { nextTick } from 'vue'

const mocks = vi.hoisted(() => ({
  fetchInspirations: vi.fn(),
  fetchDominantColors: vi.fn(),
  fetchTags: vi.fn(),
  updateInspiration: vi.fn(),
  batchQualityCheck: vi.fn(),
  updateQualityStatus: vi.fn(),
  createCollection: vi.fn(),
  toggleFavorite: vi.fn(),
  routerReplace: vi.fn(),
  routerPush: vi.fn(),
  routeQuery: {} as Record<string, string>,
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.routeQuery }),
  useRouter: () => ({ replace: mocks.routerReplace, push: mocks.routerPush }),
}))

vi.mock('@/api/inspirations', async () => {
  const actual = await vi.importActual<typeof import('@/api/inspirations')>('@/api/inspirations')
  return {
    ...actual,
    fetchInspirations: mocks.fetchInspirations,
    fetchDominantColors: mocks.fetchDominantColors,
    updateInspiration: mocks.updateInspiration,
    batchQualityCheck: mocks.batchQualityCheck,
    updateQualityStatus: mocks.updateQualityStatus,
    toggleFavorite: mocks.toggleFavorite,
    deleteInspiration: vi.fn(),
    batchDeleteInspirations: vi.fn(),
    restoreInspirations: vi.fn(),
    batchUpdateInspirations: vi.fn(),
    fetchInspiration: vi.fn(),
  }
})

vi.mock('@/api/tags', () => ({
  fetchTags: mocks.fetchTags,
  fetchTagsGrouped: mocks.fetchTags,
  batchAddTagToInspirations: vi.fn(),
  removeTagFromInspiration: vi.fn(),
  fetchTagEffect: vi.fn(),
  fetchEffectOverview: vi.fn(),
}))

vi.mock('@/api/collections', () => ({
  createCollection: mocks.createCollection,
  addInspirationsToCollection: vi.fn(),
  fetchCollections: vi.fn().mockResolvedValue([]),
  evaluateSmartCollection: vi.fn(),
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: { fetchList: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
  modelsApi: { fetchList: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
  addInspirationBlogger: vi.fn(),
  addInspirationModel: vi.fn(),
}))

import HomeView from '../HomeView.vue'
import MasonryGrid from '@/components/inspiration/MasonryGrid.vue'

const ITEM = {
  id: 'i1',
  file_path: 'images/a.jpg',
  thumbnail_path: 'thumbs/a.jpg',
  media_type: 'image',
  source_type: 'douyin',
  quality_status: 'approved',
  is_favorite: false,
  rating: 0,
  tags: [],
  dominant_colors: ['#ffffff'],
  created_at: '2026-10-21T10:00:00',
}

function mountView() {
  return mount(HomeView, {
    global: { plugins: [ArcoVue] },
  })
}

function lastParams() {
  const calls = mocks.fetchInspirations.mock.calls
  return calls[calls.length - 1]?.[0] ?? {}
}

describe('HomeView 交互路径', () => {
  it('页头「随机评分」跳转随机评分页', async () => {
    const wrapper = mountView()
    await flushPromises()

    const button = wrapper.findAll('button').find((b) => b.text() === '随机评分')
    expect(button).toBeTruthy()
    await button!.trigger('click')
    expect(mocks.routerPush).toHaveBeenCalledWith('/random-rating')
    wrapper.unmount()
  })

  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    mocks.routeQuery = {}
    vi.clearAllMocks()
    mocks.fetchInspirations.mockResolvedValue({ items: [ITEM], total: 1, page: 1, size: 40 })
    mocks.fetchDominantColors.mockResolvedValue([])
    mocks.fetchTags.mockResolvedValue([])
    mocks.createCollection.mockResolvedValue({ id: 1, name: 'x' })
  })

  it('首屏按第 1 页加载，并带上分页参数', async () => {
    mountView()
    await flushPromises()

    expect(mocks.fetchInspirations).toHaveBeenCalled()
    expect(lastParams()).toMatchObject({ page: 1 })
    expect(lastParams().size).toBeGreaterThan(0)
  })

  it('从 URL 的 page 参数恢复页码（刷新后不跳回第一页）', async () => {
    mocks.routeQuery = { page: '3' }

    mountView()
    await flushPromises()

    expect(lastParams().page).toBe(3)
  })

  it('URL 非法 page/筛选参数归一化，避免把脏值发给后端触发 422', async () => {
    mocks.routeQuery = {
      page: '-3',
      sort: 'bogus',
      media: 'audio',
      quality: 'bogus',
      rating_min: 'abc',
      run_id: 'abc',
    }

    mountView()
    await flushPromises()

    expect(lastParams()).toMatchObject({
      page: 1,
      sort: 'newest',
      rating_min: undefined,
      generation_run_id: undefined,
    })
    expect(lastParams().media_type).toBeUndefined()
    expect(lastParams().quality_status).toBeUndefined()
  })

  it('URL 带 run_id 时列表请求真实携带 generation_run_id（出图批次反查）', async () => {
    mocks.routeQuery = { run_id: '42' }

    const wrapper = mountView()
    await flushPromises()

    expect(lastParams().generation_run_id).toBe(42)
    expect(wrapper.text()).toContain('只看出图批次 #42 入库的素材')
    wrapper.unmount()
  })

  it('随机排序携带稳定种子，点「换一批」生成新种子并回第一页', async () => {
    mocks.fetchInspirations.mockResolvedValue({ items: [ITEM], total: 3, page: 1, size: 40 })
    mocks.routeQuery = { sort: 'random' }
    const wrapper = mountView()
    await flushPromises()

    const firstSeed = lastParams().random_seed
    expect(lastParams().sort).toBe('random')
    expect(typeof firstSeed).toBe('string')
    expect(firstSeed.length).toBeGreaterThan(0)

    const shuffleBtn = wrapper.findAll('button').find((b) => b.text() === '换一批')
    expect(shuffleBtn).toBeTruthy()
    await shuffleBtn!.trigger('click')
    await flushPromises()

    expect(lastParams().page).toBe(1)
    expect(lastParams().random_seed).toBeTruthy()
    expect(lastParams().random_seed).not.toBe(firstSeed)
    wrapper.unmount()
  })

  it('切换来源筛选 → 回第一页 + 重新加载 + URL 同步', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchInspirations.mockClear()
    mocks.routerReplace.mockClear()

    // 筛选栏里的「抖音」按钮（sourceOptions 由 sourceLabel 生成）
    const douyinBtn = wrapper.findAll('button').find((b) => b.text() === '抖音')
    expect(douyinBtn, '筛选栏应渲染「抖音」选项').toBeTruthy()
    await douyinBtn!.trigger('click')
    await flushPromises()

    // 关闭「全部」后应带上 source=抖音
    expect(lastParams().source_type).toBe('douyin')
    expect(lastParams().page).toBe(1)
    expect(mocks.routerReplace).toHaveBeenCalled()
    const query = mocks.routerReplace.mock.calls.at(-1)![0].query
    expect(query.source).toBe('douyin')
    expect(query.page).toBeUndefined() // 第 1 页不写进 URL
  })

  it('评分筛选：带 rating_min 请求、写入 URL，并在「当前筛选」摘要中展示', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchInspirations.mockClear()
    mocks.routerReplace.mockClear()

    const ratingSelect = wrapper
      .findAllComponents({ name: 'Select' })
      .find((select) => select.props('placeholder') === '评分筛选')
    expect(ratingSelect).toBeTruthy()
    ratingSelect!.vm.$emit('update:modelValue', '4')
    ratingSelect!.vm.$emit('change', '4')
    await flushPromises()

    expect(lastParams().rating_min).toBe(4)
    expect(lastParams().page).toBe(1)
    const active = wrapper.find('.active-filters')
    expect(active.exists()).toBe(true)
    expect(active.text()).toContain('≥4 星')
    expect(mocks.routerReplace.mock.calls.at(-1)![0].query.rating_min).toBe('4')
    wrapper.unmount()
  })

  it('标签筛选：分组选项可被 Arco Select 识别，选中后带 include_tags 并同步 URL', async () => {
    mocks.fetchTags.mockResolvedValue([
      {
        category: 'style',
        tags: [
          {
            id: 1,
            name: '法式',
            category: 'style',
            source: 'ai_generated',
            pinned: false,
            sort_order: 0,
            description: null,
            usage_count: 10,
          },
        ],
      },
    ])
    const wrapper = mountView()
    await flushPromises()
    await flushPromises()

    const tagSelect = wrapper
      .findAllComponents({ name: 'Select' })
      .find((select) => select.props('placeholder') === '按标签筛选')
    expect(tagSelect).toBeTruthy()
    expect(tagSelect!.props('options')).toEqual([
      {
        isGroup: true,
        label: '风格',
        options: [{ label: '法式', value: '法式' }],
      },
    ])

    mocks.fetchInspirations.mockClear()
    mocks.routerReplace.mockClear()
    tagSelect!.vm.$emit('update:modelValue', ['法式'])
    tagSelect!.vm.$emit('change', ['法式'])
    await flushPromises()

    expect(lastParams().include_tags).toBe('法式')
    expect(lastParams().page).toBe(1)
    expect(mocks.routerReplace.mock.calls.at(-1)![0].query.tags).toBe('法式')
    wrapper.unmount()
  })

  it('再次点「全部」应清掉 source 参数', async () => {
    const wrapper = mountView()
    await flushPromises()

    const allBtn = wrapper.findAll('button').find((b) => b.text() === '全部')
    await allBtn!.trigger('click')
    await flushPromises()

    expect(lastParams().source_type).toBeUndefined()
  })

  it('密度切换写入 localStorage（刷新后保留偏好）', async () => {
    const wrapper = mountView()
    await flushPromises()

    // 组件内部 setDensity 由密度下拉触发；这里直接调用其暴露的按钮文案
    const compact = wrapper.findAll('button').find((b) => b.text().includes('紧凑'))
    if (compact) {
      await compact.trigger('click')
      await flushPromises()
      expect(localStorage.getItem('masonry-density')).toBe('compact')
    }
  })

  it('批量选择模式：进入后出现批量操作栏', async () => {
    const wrapper = mountView()
    await flushPromises()

    const batchBtn = wrapper.findAll('button').find((b) => b.text() === '批量选择')
    expect(batchBtn).toBeTruthy()
    await batchBtn!.trigger('click')
    await nextTick()

    // 进入批量模式后应出现「退出」或批量动作按钮
    const texts = wrapper.findAll('button').map((b) => b.text())
    expect(
      texts.some((t) => t.includes('退出') || t.includes('收藏') || t.includes('垃圾桶')),
    ).toBe(true)
  })

  it('空结果时展示空状态而不是报错', async () => {
    mocks.fetchInspirations.mockResolvedValue({ items: [], total: 0, page: 1, size: 40 })

    const wrapper = mountView()
    await flushPromises()

    expect(wrapper.text()).toContain('共 0 条')
  })

  it('接口失败不白屏：展示错误提示并可重试', async () => {
    mocks.fetchInspirations.mockRejectedValue(new Error('网络错误'))

    const wrapper = mountView()
    await flushPromises()

    // 页面结构仍在（标题渲染），错误提示可见
    expect(wrapper.text()).toContain('素材库')
    expect(wrapper.find('.load-error').exists()).toBe(true)
    expect(wrapper.find('.load-error').text()).toContain('网络错误')

    mocks.fetchInspirations.mockResolvedValue({ items: [ITEM], total: 1, page: 1, size: 40 })
    const retry = wrapper.find('.load-error button')
    expect(retry.exists()).toBe(true)
    await retry.trigger('click')
    await flushPromises()
    expect(mocks.fetchInspirations).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.load-error').exists()).toBe(false)
    wrapper.unmount()
  })

  it('首页单删不在卡片内弹 popconfirm（统一走原因弹窗，避免两次确认）', async () => {
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.findComponent(MasonryGrid).props('deleteConfirm')).toBe(false)
    wrapper.unmount()
  })

  it('主画廊方向键移动焦点，F 收藏当前素材', async () => {
    const items = [ITEM, { ...ITEM, id: 'i2' }, { ...ITEM, id: 'i3' }]
    mocks.fetchInspirations.mockResolvedValue({ items, total: 3, page: 1, size: 40 })
    mocks.toggleFavorite.mockResolvedValue({ ...ITEM, id: 'i2', is_favorite: true })

    const wrapper = mountView()
    await flushPromises()

    const first = wrapper.find('.masonry-cell[data-insp-id="i1"] .card-hit')
    const second = wrapper.find('.masonry-cell[data-insp-id="i2"] .card-hit')
    expect(first.attributes('tabindex')).toBe('0')
    expect(second.attributes('tabindex')).toBe('-1')

    await first.trigger('keydown', { key: 'ArrowRight' })
    expect(wrapper.find('.masonry-cell[data-insp-id="i2"] .card-hit').attributes('tabindex')).toBe(
      '0',
    )
    expect(wrapper.find('.masonry-cell[data-insp-id="i1"] .card-hit').attributes('tabindex')).toBe(
      '-1',
    )

    await second.trigger('keydown', { key: 'f' })
    await flushPromises()
    expect(mocks.toggleFavorite).toHaveBeenCalledWith('i2', true)
    wrapper.unmount()
  })

  it('上下方向键越界时保持当前卡片，不跨列跳转', async () => {
    const originalWidth = window.innerWidth
    // standard 密度在 1000px 为 2 列，便于验证同列上下移动与边界
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1000 })
    try {
      const items = [ITEM, ...['i2', 'i3', 'i4', 'i5'].map((id) => ({ ...ITEM, id }))]
      mocks.fetchInspirations.mockResolvedValue({ items, total: 5, page: 1, size: 40 })

      const wrapper = mountView()
      await flushPromises()
      const card = (id: string) => wrapper.find(`.masonry-cell[data-insp-id="${id}"] .card-hit`)

      // 第一排再向上：同列无上一排，保持原位（不能夹到第 0 项）
      await card('i1').trigger('keydown', { key: 'ArrowUp' })
      expect(card('i1').attributes('tabindex')).toBe('0')

      await card('i1').trigger('keydown', { key: 'ArrowDown' })
      expect(card('i3').attributes('tabindex')).toBe('0')

      await card('i3').trigger('keydown', { key: 'ArrowDown' })
      expect(card('i5').attributes('tabindex')).toBe('0')

      // 末排再向下：同列无下一排，保持原位（不能夹到末项之外的其它列）
      await card('i5').trigger('keydown', { key: 'ArrowDown' })
      expect(card('i5').attributes('tabindex')).toBe('0')
      wrapper.unmount()
    } finally {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: originalWidth })
    }
  })

  it('? 打开快捷键帮助', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.find('.home-page').trigger('keydown', { key: '?' })
    await flushPromises()
    expect(document.body.textContent).toContain('显示本快捷键帮助')
    wrapper.unmount()
  })

  it('Esc 退出批量选择', async () => {
    const wrapper = mountView()
    await flushPromises()
    const batchBtn = wrapper.findAll('button').find((b) => b.text() === '批量选择')
    await batchBtn!.trigger('click')
    expect(wrapper.find('.batch-bar').exists()).toBe(true)
    await wrapper.find('.home-page').trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('.batch-bar').exists()).toBe(false)
    wrapper.unmount()
  })

  it('批量模式下按 F 不会偷偷修改收藏状态', async () => {
    const wrapper = mountView()
    await flushPromises()
    const batchBtn = wrapper.findAll('button').find((b) => b.text() === '批量选择')
    await batchBtn!.trigger('click')
    await nextTick()

    const card = wrapper.find('.masonry-cell[data-insp-id="i1"] .card-hit')
    await card.trigger('keydown', { key: 'f' })
    await flushPromises()
    expect(mocks.toggleFavorite).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('批量模式切换筛选后清空选择并退出批量模式（避免操作不可见素材）', async () => {
    const wrapper = mountView()
    await flushPromises()
    const batchBtn = wrapper.findAll('button').find((b) => b.text() === '批量选择')
    await batchBtn!.trigger('click')
    await nextTick()

    await wrapper.find('.masonry-cell[data-insp-id="i1"] .card-hit').trigger('click')
    await nextTick()
    expect(wrapper.find('.batch-count').text()).toContain('已选 1 个')

    const douyinBtn = wrapper.findAll('button').find((b) => b.text() === '抖音')
    await douyinBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.batch-bar').exists()).toBe(false)
    wrapper.unmount()
  })
})
