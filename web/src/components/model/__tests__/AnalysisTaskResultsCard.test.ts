/**
 * 组合分析结果卡片（AnalysisTaskResultsCard）测试。
 *
 * 验证：
 * - 加载 GET /tasks?type=multi_analyze&size=20，展示任务 id/状态/素材与组合数/成功失败摘要/时间；
 * - 终态（success/failed/cancelled）可点「查看对比 / 推荐」，运行中/暂停/排队禁用并提示；
 * - 点击可打开 AnalysisTaskCompareModal（传 taskId）；
 * - 应用/回滚成功后重载列表并 emit('changed')；
 * - refreshKey 变化触发重载；15s 兜底轮询在卸载后停止；
 * - 空态、错误态与旧任务（无摘要）展示中文说明。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import type { MultiAnalyzeTaskItem } from '@/types/analysisReview'

const mocks = vi.hoisted(() => ({
  fetchRecentMultiTasks: vi.fn(),
}))

vi.mock('@/api/analysisReview', () => ({
  fetchRecentMultiTasks: mocks.fetchRecentMultiTasks,
}))

import AnalysisTaskResultsCard from '../AnalysisTaskResultsCard.vue'

/** 对比弹窗替身：只记录 visible/taskId，避免本用例触发弹窗内部请求与轮询 */
const CompareModalStub = defineComponent({
  name: 'AnalysisTaskCompareModal',
  props: {
    visible: { type: Boolean, default: false },
    taskId: { type: Number, default: null },
  },
  emits: ['update:visible', 'applied', 'rolled-back'],
  render() {
    return h('div', {
      class: 'compare-modal-stub',
      'data-visible': String(this.visible),
      'data-task-id': String(this.taskId),
    })
  },
})

function task(over: Partial<MultiAnalyzeTaskItem> = {}): MultiAnalyzeTaskItem {
  return {
    id: 12,
    type: 'multi_analyze',
    status: 'success',
    progress: 100,
    total: 20,
    done: 20,
    result: {
      mode: 'multi',
      combinations: [
        { model: 'qwen3-vl:8b', prompt_label: '当前默认提示词' },
        { model: 'qwen3-vl:8b', prompt_label: '历史版本提示词' },
      ],
      total_requested: 10,
      success_count: 16,
      failed_count: 4,
      unavailable: 0,
      skipped: 0,
    },
    error: null,
    created_at: '2026-12-15T10:00:00Z',
    updated_at: '2026-12-15T10:05:00Z',
    claimed_by: null,
    ...over,
  }
}

function mountCard(props: { refreshKey?: number; pollIntervalMs?: number } = {}) {
  return mount(AnalysisTaskResultsCard, {
    props: { pollIntervalMs: 0, ...props },
    global: {
      plugins: [ArcoVue],
      stubs: { AnalysisTaskCompareModal: CompareModalStub },
    },
  })
}

async function settle(): Promise<void> {
  await flushPromises()
  await flushPromises()
}

function compact(text: string): string {
  return text.replace(/\s+/g, '')
}

/** 行内「查看对比 / 推荐」按钮（按行顺序返回） */
function compareButtons(wrapper: VueWrapper) {
  return wrapper.findAll('button').filter((b) => compact(b.text()).includes('查看对比/推荐'))
}

function findButton(wrapper: VueWrapper, text: string) {
  return wrapper.findAll('button').find((b) => compact(b.text()).includes(compact(text)))
}

function modalStub(wrapper: VueWrapper) {
  return wrapper.find('.compare-modal-stub')
}

/** 弹窗替身的组件包装（用于触发 emit） */
function modalComponent(wrapper: VueWrapper) {
  return wrapper.findComponent(CompareModalStub)
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.fetchRecentMultiTasks.mockResolvedValue([task()])
})

describe('AnalysisTaskResultsCard · 列表展示与交互', () => {
  it('加载最近 20 条组合分析任务并展示 id/状态/素材组合/摘要/时间', async () => {
    const wrapper = mountCard()
    await settle()

    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledWith(20)
    const region = wrapper.find('[role="region"][aria-label="组合分析任务列表"]')
    expect(region.exists()).toBe(true)
    const text = wrapper.text()
    expect(text).toContain('组合分析结果')
    expect(text).toContain('#12')
    expect(text).toContain('已完成')
    expect(text).toContain('素材 10 · 组合 2')
    // 请求素材数（10）与实际分析素材数一致时不标注「请求素材」
    expect(text).not.toContain('请求素材')
    expect(text).toContain('成功 16 · 失败 4')
    expect(text).toContain('2026-12-15')
    // 终态任务按钮可点
    const btn = compareButtons(wrapper)[0]!
    expect(btn.attributes('disabled')).toBeUndefined()
  })

  it('操作列「查看对比 / 推荐」按钮使用 medium 尺寸', async () => {
    const wrapper = mountCard()
    await settle()
    const buttons = compareButtons(wrapper)
    expect(buttons.length).toBeGreaterThan(0)
    for (const button of buttons) {
      expect(button.classes()).toContain('arco-btn-size-medium')
    }
  })

  it('终态可点、运行中/暂停/排队禁用；仅终态点击能打开弹窗', async () => {
    mocks.fetchRecentMultiTasks.mockResolvedValue([
      task({ id: 1, status: 'success' }),
      task({ id: 2, status: 'running', total: 10, done: 2 }),
      task({ id: 3, status: 'paused' }),
      task({ id: 4, status: 'pending' }),
      task({ id: 5, status: 'failed', error: '模型超时' }),
      task({ id: 6, status: 'cancelled' }),
    ])
    const wrapper = mountCard()
    await settle()

    const buttons = compareButtons(wrapper)
    expect(buttons).toHaveLength(6)
    // success / failed / cancelled 可点；running / paused / pending 禁用
    expect(buttons[0]!.attributes('disabled')).toBeUndefined()
    expect(buttons[1]!.attributes('disabled')).toBeDefined()
    expect(buttons[2]!.attributes('disabled')).toBeDefined()
    expect(buttons[3]!.attributes('disabled')).toBeDefined()
    expect(buttons[4]!.attributes('disabled')).toBeUndefined()
    expect(buttons[5]!.attributes('disabled')).toBeUndefined()

    const text = wrapper.text()
    expect(text).toContain('运行中，完成后可查看')
    expect(text).toContain('已暂停，恢复后可查看')
    expect(text).toContain('任务排队中，完成后可查看')
    expect(text).toContain('模型超时')

    // 初始弹窗隐藏
    expect(modalStub(wrapper).attributes('data-visible')).toBe('false')

    // 点运行中（禁用）不应打开
    await buttons[1]!.trigger('click')
    await settle()
    expect(modalStub(wrapper).attributes('data-visible')).toBe('false')

    // 点终态成功任务：打开弹窗并传 taskId
    await buttons[0]!.trigger('click')
    await settle()
    expect(modalStub(wrapper).attributes('data-visible')).toBe('true')
    expect(modalStub(wrapper).attributes('data-task-id')).toBe('1')
  })

  it('应用/回滚成功后重载列表并 emit changed', async () => {
    const wrapper = mountCard()
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(1)

    modalComponent(wrapper).vm.$emit('applied', {
      sourceTaskId: 12,
      applyTaskId: 21,
      count: 9,
      failedCount: 0,
      skippedCount: 1,
    })
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(2)
    expect(wrapper.emitted('changed')).toHaveLength(1)

    modalComponent(wrapper).vm.$emit('rolled-back', {
      sourceTaskId: 12,
      rollbackTaskId: 25,
      count: 9,
      failedCount: 0,
      skippedCount: 0,
    })
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(3)
    expect(wrapper.emitted('changed')).toHaveLength(2)
  })

  it('refreshKey 变化触发重载（父级任务结算后立即刷新）', async () => {
    const wrapper = mountCard({ refreshKey: 0 })
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(1)

    await wrapper.setProps({ refreshKey: 1 })
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(2)

    // refreshKey 未变化不重复请求
    await wrapper.setProps({ refreshKey: 1 })
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(2)
  })
})

describe('AnalysisTaskResultsCard · 空态与错误态', () => {
  it('空列表显示中文空态说明，不渲染任务表', async () => {
    mocks.fetchRecentMultiTasks.mockResolvedValue([])
    const wrapper = mountCard()
    await settle()

    expect(wrapper.text()).toContain('暂无组合分析任务')
    expect(wrapper.text()).toContain('多模型 × 多提示词组合分析')
    expect(wrapper.find('table').exists()).toBe(false)
  })

  it('首次加载失败：展示中文错误与重试按钮，重试成功后恢复列表', async () => {
    mocks.fetchRecentMultiTasks.mockRejectedValueOnce({
      response: { data: { detail: '任务服务暂不可用' } },
    })
    const wrapper = mountCard()
    await settle()

    expect(wrapper.text()).toContain('加载组合分析任务失败')
    expect(wrapper.text()).toContain('任务服务暂不可用')
    expect(wrapper.find('table').exists()).toBe(false)

    await findButton(wrapper, '重试')!.trigger('click')
    await settle()
    expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(2)
    expect(wrapper.find('table').exists()).toBe(true)
    expect(wrapper.text()).toContain('#12')
  })

  it('刷新失败保留已有列表并提示错误（不把整块清空）', async () => {
    const wrapper = mountCard()
    await settle()
    expect(wrapper.find('table').exists()).toBe(true)

    mocks.fetchRecentMultiTasks.mockRejectedValueOnce(new Error('Network Error'))
    await findButton(wrapper, '刷新')!.trigger('click')
    await settle()

    expect(wrapper.text()).toContain('加载组合分析任务失败')
    expect(wrapper.text()).toContain('网络异常')
    expect(wrapper.text()).not.toContain('Network Error')
    expect(wrapper.find('table').exists()).toBe(true)
    expect(wrapper.text()).toContain('#12')
  })

  it('旧任务（result 摘要为空）仍可点开对比弹窗，摘要降级为分析项总数', async () => {
    mocks.fetchRecentMultiTasks.mockResolvedValue([
      task({ id: 9, result: null, total: 20, status: 'success' }),
    ])
    const wrapper = mountCard()
    await settle()

    expect(wrapper.text()).toContain('共 20 项分析')
    const btn = compareButtons(wrapper)[0]!
    expect(btn.attributes('disabled')).toBeUndefined()
    await btn.trigger('click')
    await settle()
    expect(modalStub(wrapper).attributes('data-visible')).toBe('true')
    expect(modalStub(wrapper).attributes('data-task-id')).toBe('9')
  })

  it('素材数优先用 total / 组合数（实际分析素材数），与 total_requested 不一致时才标注「请求素材 N」', async () => {
    // 请求 12 个素材、实际 10 个（有 2 个被过滤/跳过）：total=20、组合数=2 → 实际素材 10
    mocks.fetchRecentMultiTasks.mockResolvedValue([
      task({
        total: 20,
        result: {
          combinations: [{ model: 'm' }, { model: 'm' }],
          total_requested: 12,
          success_count: 18,
          failed_count: 2,
        },
      }),
    ])
    const wrapper = mountCard()
    await settle()

    expect(wrapper.text()).toContain('素材 10 · 组合 2 · 请求素材 12')
  })

  it('组合数被摘要裁剪时用后端实际素材数（material_count），不把 total_requested 当实际素材数', async () => {
    mocks.fetchRecentMultiTasks.mockResolvedValue([
      task({
        total: 20,
        result: { material_count: 8, total_requested: 11, success_count: 10, failed_count: 1 },
      }),
    ])
    const wrapper = mountCard()
    await settle()

    expect(wrapper.text()).toContain('素材 8 · 共 20 项 · 请求素材 11')
  })
})

describe('AnalysisTaskResultsCard · 兜底轮询', () => {
  it('每 15s 兜底刷新一次；卸载后停止轮询（不泄漏定时器）', async () => {
    // 只伪造 setInterval/clearInterval，flushPromises 仍走真实 setTimeout
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    try {
      const wrapper = mountCard({ pollIntervalMs: 15000 })
      await settle()
      expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(1)

      await vi.advanceTimersByTimeAsync(15000)
      await settle()
      expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(2)

      wrapper.unmount()
      await vi.advanceTimersByTimeAsync(60000)
      await settle()
      expect(mocks.fetchRecentMultiTasks).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
})
