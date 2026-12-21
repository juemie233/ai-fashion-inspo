/**
 * 分析历史卡片（AnalysisHistoryCard）回归测试：
 * - 可访问性：表格 aria-label、表头/行 checkbox aria-label、搜索按钮图标+aria-label、
 *   缩略图与全屏预览按钮键盘可操作（Enter/Space）；
 * - 表头全选按「当前页 ids 是否全部选中」判断（选中集合含页外 id 时仍应从当前页判断）；
 * - 翻页/勾选走既有事件契约，不破坏父级 useAnalysisHistory 的页码/选择逻辑。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import type { HistoryItem } from '@/types/analysis'

const mocks = vi.hoisted(() => ({
  openInspiration: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), resolve: vi.fn(() => ({ href: '/x' })) }),
}))

vi.mock('@/api/inspirations', () => ({
  getFileUrl: (path: string) => `/files/${path}`,
  moveToTrash: vi.fn(),
}))

vi.mock('@/utils/openInspiration', () => ({
  openInspiration: mocks.openInspiration,
}))

import AnalysisHistoryCard from '../AnalysisHistoryCard.vue'

function historyItem(id: number, over: Partial<HistoryItem> = {}): HistoryItem {
  return {
    id,
    inspiration_id: `insp-${id}`,
    model_name: 'qwen3-vl:8b',
    prompt_version: null,
    thumbnail_path: `thumb-${id}.jpg`,
    file_path: `file-${id}.jpg`,
    processing_time_ms: 1200,
    error: null,
    status: 'success',
    created_at: '2026-01-01T00:00:00Z',
    tags: [{ name: '通勤', category: 'scene' }],
    ...over,
  }
}

function baseProps(over: Record<string, unknown> = {}) {
  return {
    history: [historyItem(1), historyItem(2)],
    historyTotal: 2,
    historyPage: 1,
    historyPageSize: 20,
    historyFilter: null,
    historyModelFilter: null,
    historyPromptFilter: null,
    historyPromptNameFilter: null,
    historySearchId: '',
    historyStartDate: null,
    historyEndDate: null,
    historySortBy: null,
    historyLoading: false,
    selectedHistoryIds: new Set<number>(),
    historyModelNames: [],
    historyPromptVersions: [],
    historyPromptNames: [],
    clearingFailed: false,
    retryingAll: false,
    queueFailedCount: 0,
    ...over,
  }
}

function mountCard(over: Record<string, unknown> = {}) {
  return mount(AnalysisHistoryCard, {
    props: baseProps(over),
    global: {
      plugins: [ArcoVue],
      stubs: { TrashReasonModal: true },
    },
  })
}

describe('AnalysisHistoryCard 可访问性与全选口径', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('表格、选择框、搜索按钮具备可读 aria-label / 图标', async () => {
    const wrapper = mountCard()
    await flushPromises()

    // 表格包在带 aria-label 的 region 里（Arco Table 根节点是 div，不向内部 table 透传属性）
    const region = wrapper.find('[role="region"][aria-label="分析历史列表"]')
    expect(region.exists()).toBe(true)
    expect(region.find('table').exists()).toBe(true)
    const checkboxes = wrapper.findAll('input[type="checkbox"]')
    // 1 个表头全选 + 2 行
    expect(checkboxes).toHaveLength(3)
    expect(checkboxes[0]!.attributes('aria-label')).toBe('全选当前页记录')
    expect(checkboxes[1]!.attributes('aria-label')).toBe('选择记录 1')
    expect(checkboxes[2]!.attributes('aria-label')).toBe('选择记录 2')

    const searchBtn = wrapper.find('button[aria-label="按素材 ID 搜索"]')
    expect(searchBtn.exists()).toBe(true)
    expect(searchBtn.find('svg').exists()).toBe(true)
  })

  it('表头全选按当前页 ids 判断：全部选中才 checked，含页外 id 不误判', async () => {
    const all = mountCard({ selectedHistoryIds: new Set([1, 2]) })
    await flushPromises()
    expect((all.findAll('input[type="checkbox"]')[0]!.element as HTMLInputElement).checked).toBe(
      true,
    )
    // 含页外 id 99：当前页 1、2 全选中 → 表头仍应为 checked
    const withExtra = mountCard({ selectedHistoryIds: new Set([1, 2, 99]) })
    await flushPromises()
    expect(
      (withExtra.findAll('input[type="checkbox"]')[0]!.element as HTMLInputElement).checked,
    ).toBe(true)

    const partial = mountCard({ selectedHistoryIds: new Set([1]) })
    await flushPromises()
    expect(
      (partial.findAll('input[type="checkbox"]')[0]!.element as HTMLInputElement).checked,
    ).toBe(false)
  })

  it('勾选行/表头全选通过 change 事件发出既有契约', async () => {
    const wrapper = mountCard()
    await flushPromises()
    const checkboxes = wrapper.findAll('input[type="checkbox"]')

    await checkboxes[0]!.trigger('change')
    expect(wrapper.emitted('selectAll')).toHaveLength(1)

    await checkboxes[1]!.trigger('change')
    expect(wrapper.emitted('toggleSelect')?.[0]).toEqual([1])
  })

  it('缩略图可用键盘 Enter/Space 打开素材详情', async () => {
    const wrapper = mountCard()
    await flushPromises()
    const thumb = wrapper.find('.thumb-cell')
    expect(thumb.attributes('tabindex')).toBe('0')
    expect(thumb.attributes('role')).toBe('button')
    expect(thumb.attributes('aria-label')).toContain('insp-1')

    await thumb.trigger('keydown', { key: 'Enter' })
    expect(mocks.openInspiration).toHaveBeenCalledTimes(1)
    expect(mocks.openInspiration.mock.calls[0]?.[1]).toBe('insp-1')

    await thumb.trigger('keydown', { key: ' ' })
    expect(mocks.openInspiration).toHaveBeenCalledTimes(2)
  })

  it('全屏预览按钮键盘可操作且不触发详情跳转', async () => {
    const wrapper = mountCard()
    await flushPromises()
    const preview = wrapper.find('.thumb-preview-btn')
    expect(preview.attributes('role')).toBe('button')
    expect(preview.attributes('tabindex')).toBe('0')
    expect(preview.attributes('aria-label')).toBe('全屏预览')

    await preview.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('previewImage')?.[0]).toEqual(['file-1.jpg'])
    expect(mocks.openInspiration).not.toHaveBeenCalled()
  })

  it('操作列所有按钮统一使用 medium 尺寸', async () => {
    const wrapper = mountCard()
    await flushPromises()

    const buttons = wrapper.find('.history-action-cell').findAll('button')
    expect(buttons.length).toBeGreaterThanOrEqual(5)
    for (const button of buttons) {
      expect(button.classes()).toContain('arco-btn-size-medium')
    }
    const labels = buttons.map((button) => button.attributes('aria-label'))
    expect(labels).toEqual(
      expect.arrayContaining([
        '查看详情',
        '重新标签分析',
        '应用本次分析标签',
        '对比分析结果',
        '删除分析记录',
        '删除素材（移入垃圾桶）',
      ]),
    )
  })

  it('展示提示词名称列并提供按名称筛选', async () => {
    const wrapper = mountCard({
      history: [
        historyItem(1, { prompt_name: '通勤模板', prompt_version: 'abcd1234' }),
        historyItem(2, { prompt_name: null, prompt_version: null }),
      ],
      historyPromptNames: [{ prompt_name: '通勤模板', count: 1 }],
    })
    await flushPromises()

    const region = wrapper.find('[role="region"][aria-label="分析历史列表"]')
    expect(region.text()).toContain('提示词')
    expect(region.text()).toContain('通勤模板')
    expect(wrapper.html()).toContain('按提示词名称筛选')
  })
})
