/**
 * 组合分析对比 / 推荐 / 应用 / 回滚弹窗（AnalysisTaskCompareModal）测试。
 *
 * 按 docs/features/组合分析结果推荐与批量应用.md §5/§7.3 契约，用 mock 的后端接口与
 * useTaskPolling 验证：
 * - 打开即加载对比，默认选中推荐组合（无推荐选第一行）并加载应用预览；
 * - 可点选行/单选框切换组合，预览随选择更新；
 * - 公式说明可折叠，权重/备注来自 formula；
 * - 应用：二次确认 → apply 接口 → 轮询 apply_analysis → 完成提示/emit/刷新；
 * - 回滚：can_rollback 才显示按钮；二次确认 → rollback 接口 → 轮询 → 刷新；
 * - 回滚中（rollback_task_status=running）显示「回滚中…」并禁用；失败显示「重试回滚」；
 * - 旧任务/未完成/网络失败等错误态显示中文错误、不显示空表；
 * - 关闭弹窗停止本地轮询；重新打开按 latest_apply 自动接管进行中的任务。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import type {
  ApplyPreview,
  ComboMetrics,
  LatestApply,
  TaskComparison,
} from '@/types/analysisReview'

const mocks = vi.hoisted(() => ({
  fetchTaskComparison: vi.fn(),
  fetchApplyPreview: vi.fn(),
  applyRecommendedCombo: vi.fn(),
  rollbackApplyBatch: vi.fn(),
  pollTask: vi.fn(),
  stopPolling: vi.fn(),
  pollingOptions: null as null | { onError?: (error: unknown) => void },
  taskRef: null as unknown as {
    value: { id: number; status: string; error?: string | null } | null
  },
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/api/analysisReview', () => ({
  fetchTaskComparison: mocks.fetchTaskComparison,
  fetchApplyPreview: mocks.fetchApplyPreview,
  applyRecommendedCombo: mocks.applyRecommendedCombo,
  rollbackApplyBatch: mocks.rollbackApplyBatch,
}))

vi.mock('@/composables/useTaskPolling', async () => {
  const { ref } = await import('vue')
  mocks.taskRef = ref(null)
  return {
    useTaskPolling: (options?: { onError?: (error: unknown) => void }) => {
      mocks.pollingOptions = options ?? null
      return {
        task: mocks.taskRef,
        pollTask: mocks.pollTask,
        stopPolling: mocks.stopPolling,
      }
    },
  }
})

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

vi.mock('@/api/inspirations', () => ({ getFileUrl: (path: string) => `/files/${path}` }))

import AnalysisTaskCompareModal from '../AnalysisTaskCompareModal.vue'

// ===== 测试数据 =====

const COMBO_A = 'qwen3-vl:8b|a1b2c3d4'
const COMBO_B = 'qwen3-vl:8b|b2c3d4e5'

function combo(over: Partial<ComboMetrics> = {}): ComboMetrics {
  return {
    combo_key: COMBO_A,
    model_name: 'qwen3-vl:8b',
    prompt_label: '当前默认提示词',
    prompt_version: 'a1b2c3d4',
    success_count: 9,
    failed_count: 1,
    not_attempted_count: 0,
    success_rate: 0.9,
    avg_tags: 12.3,
    avg_confidence: 0.87,
    avg_time_ms: 12345,
    consistency: 0.72,
    scores: { success: 90, confidence: 87, tag_coverage: 100, consistency: 72, speed: 80 },
    score: 87.5,
    rank: 1,
    recommended: true,
    ...over,
  }
}

function comboB(over: Partial<ComboMetrics> = {}): ComboMetrics {
  return combo({
    combo_key: COMBO_B,
    prompt_label: '历史版本提示词',
    prompt_version: 'b2c3d4e5',
    success_count: 7,
    failed_count: 3,
    success_rate: 0.7,
    avg_tags: 10.1,
    avg_confidence: 0.81,
    avg_time_ms: 15000,
    consistency: 0.5,
    scores: { success: 70, confidence: 81, tag_coverage: 82.1, consistency: 50, speed: 65.8 },
    score: 72.3,
    rank: 2,
    recommended: false,
    ...over,
  })
}

function makeLatestApply(over: Partial<LatestApply> = {}): LatestApply {
  return {
    id: 3,
    apply_task_id: 21,
    rollback_task_id: null,
    combo_key: COMBO_A,
    model_name: 'qwen3-vl:8b',
    prompt_label: '当前默认提示词',
    status: 'success',
    applied_count: 9,
    failed_count: 0,
    skipped_count: 1,
    created_at: '2026-12-15T10:06:00Z',
    finished_at: '2026-12-15T10:06:30Z',
    rolled_back_at: null,
    can_rollback: true,
    rollback_task_status: null,
    ...over,
  }
}

function makeComparison(over: Partial<TaskComparison> = {}): TaskComparison {
  return {
    task: {
      id: 12,
      type: 'multi_analyze',
      status: 'success',
      total: 20,
      done: 20,
      error: null,
      created_at: '2026-12-15T10:00:00Z',
      updated_at: '2026-12-15T10:05:00Z',
    },
    comparable: true,
    material_count: 10,
    combination_count: 2,
    combinations: [combo(), comboB()],
    recommendation: {
      combo_key: COMBO_A,
      score: 87.5,
      reason: '成功率 90.0% · 平均置信度 0.87 · 一致性 0.72 · 平均耗时 12.3s',
    },
    formula: {
      weights: { success: 0.4, confidence: 0.2, tag_coverage: 0.15, consistency: 0.15, speed: 0.1 },
      consistency_available: true,
      notes: '成功率权重最高；一致性不可用时按其余权重归一化。',
    },
    latest_apply: null,
    generated_at: '2026-12-15T10:05:01Z',
    ...over,
  }
}

function makePreview(over: Partial<ApplyPreview> = {}): ApplyPreview {
  return {
    task_id: 12,
    combo_key: COMBO_A,
    model_name: 'qwen3-vl:8b',
    prompt_label: '当前默认提示词',
    material_count: 10,
    applicable_count: 9,
    skipped_no_log_count: 1,
    skipped_failed_count: 0,
    skipped_deleted_count: 0,
    skipped_no_tags_count: 0,
    existing_ai_tagged_count: 2,
    existing_ai_tag_count: 12,
    sample: [
      {
        inspiration_id: 'insp-1',
        thumbnail_path: 'thumb-1.jpg',
        source_author: '小美',
        tags: [
          { name: '黑色连衣裙', category: 'item_type' },
          { name: '通勤', category: 'scene' },
        ],
      },
    ],
    ...over,
  }
}

/** 组合 B 的预览：应用数更少且没有现有 AI 标签，用于区分当前选中的组合 */
function previewFor(comboKey: string): ApplyPreview {
  if (comboKey === COMBO_B) {
    return makePreview({
      combo_key: COMBO_B,
      prompt_label: '历史版本提示词',
      applicable_count: 7,
      skipped_no_log_count: 3,
      existing_ai_tagged_count: 0,
      existing_ai_tag_count: 0,
      sample: [
        {
          inspiration_id: 'insp-2',
          thumbnail_path: null,
          source_author: null,
          tags: [{ name: '复古', category: 'style' }],
        },
      ],
    })
  }
  return makePreview()
}

// ===== 弹窗桩 =====

/** 只渲染可见弹窗的内容：隐藏的二次确认弹窗不能混进文本断言 */
const ModalStub = defineComponent({
  name: 'AModal',
  props: {
    visible: { type: Boolean, default: false },
    title: { type: String, default: '' },
    width: { type: [String, Number], default: '' },
    footer: { type: [Boolean, Object], default: undefined },
  },
  emits: ['update:visible'],
  render() {
    if (!this.visible) return null
    return h('div', { class: 'modal-stub', 'data-title': this.title }, [
      h('div', { class: 'modal-stub-title' }, this.title),
      this.$slots.default?.(),
      this.$slots.footer?.(),
    ])
  },
})

// ===== 工具 =====

/** pollTask 回调表：taskId → onDone（模拟后台任务成功终态） */
const pollCallbacks = new Map<number, (result: Record<string, unknown> | null) => void>()

function mountModal(props: { visible?: boolean; taskId?: number | null } = {}) {
  return mount(AnalysisTaskCompareModal, {
    props: { visible: true, taskId: 12, ...props },
    global: {
      plugins: [ArcoVue],
      stubs: { 'a-modal': ModalStub },
    },
  })
}

async function settle(): Promise<void> {
  await flushPromises()
  await flushPromises()
}

function findButton(wrapper: VueWrapper, text: string) {
  return wrapper.findAll('button').find((b) => b.text().replace(/\s+/g, '').includes(text))
}

function radioInputs(wrapper: VueWrapper) {
  return wrapper.findAll('input[type="radio"]')
}

function isChecked(wrapper: VueWrapper, index: number): boolean {
  return (radioInputs(wrapper)[index]!.element as HTMLInputElement).checked
}

beforeEach(() => {
  vi.clearAllMocks()
  pollCallbacks.clear()
  mocks.pollingOptions = null
  mocks.taskRef.value = null
  mocks.pollTask.mockImplementation(
    (taskId: number, onDone: (result: Record<string, unknown> | null) => void) => {
      pollCallbacks.set(taskId, onDone)
    },
  )
  mocks.fetchTaskComparison.mockResolvedValue(makeComparison())
  mocks.fetchApplyPreview.mockImplementation((_taskId: number, comboKey: string) =>
    Promise.resolve(previewFor(comboKey)),
  )
  mocks.applyRecommendedCombo.mockResolvedValue({
    batch_id: 3,
    task_id: 21,
    count: 9,
    skipped_count: 1,
    message: '已创建应用任务 #21（9 个素材）',
  })
  mocks.rollbackApplyBatch.mockResolvedValue({
    batch_id: 3,
    task_id: 25,
    count: 9,
    message: '已创建回滚任务 #25（9 个素材）',
  })
})

describe('AnalysisTaskCompareModal · 加载与组合选择', () => {
  it('打开即加载对比，默认选中推荐组合、加载应用预览并展示头部/指标/样例', async () => {
    const wrapper = mountModal()
    await settle()

    expect(mocks.fetchTaskComparison).toHaveBeenCalledWith(12)
    expect(mocks.fetchApplyPreview).toHaveBeenCalledWith(12, COMBO_A)

    // 头部：任务 id / 状态 / 素材数 / 组合数 / 完成时间
    const text = wrapper.text()
    expect(text).toContain('组合分析结果对比 · 任务 #12')
    expect(text).toContain('任务 #12')
    expect(text).toContain('已完成')
    expect(text).toContain('素材 10')
    expect(text).toContain('组合 2')
    expect(text).toContain('完成时间')
    // 推荐摘要
    expect(text).toContain('推荐组合')
    expect(text).toContain('qwen3-vl:8b × 当前默认提示词')
    expect(text).toContain('87.5')
    expect(text).toContain('成功率 90.0%')
    // 表格指标：成功率（成功/总数）、平均标签、平均置信度、一致性、平均耗时（ms→s）、综合分
    expect(text).toContain('90.0%')
    expect(text).toContain('9/10')
    expect(text).toContain('12.3')
    expect(text).toContain('0.87')
    expect(text).toContain('0.72')
    expect(text).toContain('12.3s')
    expect(text).toContain('执行时 Prompt 版本 a1b2c3d4')
    // 默认选中推荐组合（排序后第一行）
    expect(isChecked(wrapper, 0)).toBe(true)
    expect(isChecked(wrapper, 1)).toBe(false)
    // 应用预览：可应用/跳过/覆盖已有 AI 标签/样例缩略图与标签
    const stats = wrapper.findAll('.preview-stat').map((s) => s.text())
    expect(stats.some((s) => s.includes('可应用') && s.includes('9 个素材'))).toBe(true)
    expect(stats.some((s) => s.includes('跳过无日志') && s.includes('1 个'))).toBe(true)
    expect(text).toContain('将覆盖 2 个素材的 12 个 AI 标签')
    expect(text).toContain('黑色连衣裙')
    expect(text).toContain('小美')
    const img = wrapper.find('.sample-thumb img')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('/files/thumb-1.jpg')
  })

  it('点选行切换到其它组合：reload 预览、覆盖提示随组合变化', async () => {
    const wrapper = mountModal()
    await settle()

    const rows = wrapper.findAll('tbody tr')
    expect(rows.length).toBe(2)
    await rows[1]!.trigger('click')
    await settle()

    expect(isChecked(wrapper, 1)).toBe(true)
    expect(mocks.fetchApplyPreview).toHaveBeenLastCalledWith(12, COMBO_B)
    expect(wrapper.text()).toContain('qwen3-vl:8b × 历史版本提示词')
    const statsB = wrapper.findAll('.preview-stat').map((s) => s.text())
    expect(statsB.some((s) => s.includes('可应用') && s.includes('7 个素材'))).toBe(true)
    expect(statsB.some((s) => s.includes('跳过无日志') && s.includes('3 个'))).toBe(true)
    // 组合 B 没有现有 AI 标签：明确显示「不会覆盖现有 AI 标签」
    expect(wrapper.text()).toContain('不会覆盖现有 AI 标签')
    expect(wrapper.text()).toContain('复古')
  })

  it('单选框也能切换组合（且不重复请求预览）', async () => {
    const wrapper = mountModal()
    await settle()
    const before = mocks.fetchApplyPreview.mock.calls.length

    await radioInputs(wrapper)[1]!.setValue(true)
    await settle()

    expect(isChecked(wrapper, 1)).toBe(true)
    expect(mocks.fetchApplyPreview).toHaveBeenCalledTimes(before + 1)
    expect(mocks.fetchApplyPreview).toHaveBeenLastCalledWith(12, COMBO_B)
  })

  it('点击「刷新」重新拉取对比与预览，并保留当前选中的组合', async () => {
    const wrapper = mountModal()
    await settle()
    // 先切到组合 B
    await radioInputs(wrapper)[1]!.setValue(true)
    await settle()
    expect(isChecked(wrapper, 1)).toBe(true)

    mocks.fetchTaskComparison.mockClear()
    mocks.fetchApplyPreview.mockClear()
    await findButton(wrapper, '刷新')!.trigger('click')
    await settle()

    expect(mocks.fetchTaskComparison).toHaveBeenCalledWith(12)
    // 保留用户选择：刷新后仍加载组合 B 的预览，不跳回推荐组合
    expect(mocks.fetchApplyPreview).toHaveBeenCalledWith(12, COMBO_B)
    expect(isChecked(wrapper, 1)).toBe(true)
  })

  it('无推荐组合（全失败）时提示未自动推荐，并默认选中第一行', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        comparable: true,
        combinations: [
          combo({ score: 0, recommended: false, success_count: 0, success_rate: 0 }),
          comboB({ score: 0, recommended: false, success_count: 0, success_rate: 0 }),
        ],
        recommendation: null,
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('未自动推荐组合')
    expect(isChecked(wrapper, 0)).toBe(true)
    expect(mocks.fetchApplyPreview).toHaveBeenCalledWith(12, COMBO_A)
  })

  it('单组合任务：给出「只有 1 个组合」说明，一致性 null 显示 —', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        comparable: false,
        combination_count: 1,
        material_count: 10,
        combinations: [combo({ consistency: null, recommended: true })],
        recommendation: { combo_key: COMBO_A, score: 87.5, reason: '只有一个组合' },
        formula: {
          weights: {
            success: 0.4706,
            confidence: 0.2353,
            tag_coverage: 0.1765,
            consistency: 0,
            speed: 0.1176,
          },
          consistency_available: false,
          notes: '只有一个组合，一致性不可用',
        },
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('本次任务只有 1 个组合')
    expect(wrapper.text()).toContain('推荐组合')
    // 一致性列 null → —
    const consistencyCell = wrapper.findAll('tbody td').find((td) => td.text().trim() === '—')
    expect(consistencyCell).toBeTruthy()
  })
})

describe('AnalysisTaskCompareModal · 公式说明', () => {
  it('公式默认折叠；展开后显示权重百分比、备注与一致性归一化提示', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        formula: {
          weights: {
            success: 0.4706,
            confidence: 0.2353,
            tag_coverage: 0.1765,
            consistency: 0,
            speed: 0.1176,
          },
          consistency_available: false,
          notes: '一致性不可用时，去掉该项并把其余权重按 0.85 归一化。',
        },
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).not.toContain('一致性不可用时，去掉该项并把其余权重按 0.85 归一化。')
    const toggle = findButton(wrapper, '展开')
    expect(toggle).toBeTruthy()
    await toggle!.trigger('click')

    const text = wrapper.text()
    expect(text).toContain('成功率 47.1%')
    expect(text).toContain('平均置信度 23.5%')
    expect(text).toContain('标签覆盖 17.7%')
    expect(text).toContain('组合一致性 0%')
    expect(text).toContain('耗时 11.8%')
    expect(text).toContain('一致性不可用时，去掉该项并把其余权重按 0.85 归一化。')
    expect(text).toContain('按其余权重归一化')
    // 可再次收起
    await findButton(wrapper, '收起')!.trigger('click')
    expect(wrapper.text()).not.toContain('成功率 47.1%')
  })
})

describe('AnalysisTaskCompareModal · 应用组合', () => {
  it('点击应用先弹二次确认（列出覆盖/保留/可回滚/跳过）→ 确认后调 apply → 轮询 → 完成提示/emit/刷新', async () => {
    const wrapper = mountModal()
    await settle()

    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()

    // 预览已加载：直接弹二次确认，尚未调用 apply 接口
    expect(mocks.applyRecommendedCombo).not.toHaveBeenCalled()
    const confirmText = wrapper.text()
    expect(confirmText).toContain('确认应用组合')
    expect(confirmText).toContain('可应用 9 个素材')
    expect(confirmText).toContain('将跳过 1 个素材')
    expect(confirmText).toContain('跳过无日志 1、跳过失败 0、跳过已删除 0、跳过无标签 0')
    expect(confirmText).toContain('将覆盖 2 个素材上现有的 12 个 AI 标签')
    expect(confirmText).toContain('手动/种子标签会保留')
    expect(confirmText).toContain('一键回滚')
    expect(confirmText).toContain('关闭弹窗后仍会继续')

    // 确认应用
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()

    expect(mocks.applyRecommendedCombo).toHaveBeenCalledWith(12, COMBO_A)
    expect(mocks.message.success).toHaveBeenCalledWith('已创建应用任务 #21（9 个素材）')
    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))
    // 应用任务进行中：主按钮 loading/禁用，避免重复提交
    const applyBtn = findButton(wrapper, '应用此组合')!
    expect(applyBtn.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('应用任务执行中')

    // 轮询成功终态：带上完整 result 的计数
    const beforeRefresh = mocks.fetchTaskComparison.mock.calls.length
    pollCallbacks.get(21)!({ mode: 'apply', applied_count: 8, failed_count: 1, skipped_count: 1 })
    await settle()

    expect(mocks.message.success).toHaveBeenCalledWith('应用完成：8 个素材，失败 1，跳过 1')
    expect(wrapper.emitted('applied')?.[0]).toEqual([
      { sourceTaskId: 12, applyTaskId: 21, count: 8, failedCount: 1, skippedCount: 1 },
    ])
    // 完成后刷新对比与预览
    expect(mocks.fetchTaskComparison.mock.calls.length).toBe(beforeRefresh + 1)
    expect(mocks.fetchApplyPreview).toHaveBeenLastCalledWith(12, COMBO_A)
    // 按钮恢复可点
    expect(findButton(wrapper, '应用此组合')!.attributes('disabled')).toBeUndefined()
  })

  it('取消二次确认：不调用 apply 接口、不启动轮询', async () => {
    const wrapper = mountModal()
    await settle()

    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('确认应用组合')

    await findButton(wrapper, '取消')!.trigger('click')
    await nextTick()

    expect(mocks.applyRecommendedCombo).not.toHaveBeenCalled()
    expect(mocks.pollTask).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('确认应用组合')
  })

  it('预览首次加载失败时，点应用会先重试预览，成功后才弹确认', async () => {
    mocks.fetchApplyPreview.mockRejectedValueOnce({
      response: { data: { detail: '组合暂无可用成功日志' } },
    })
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('应用预览加载失败')
    expect(wrapper.text()).toContain('组合暂无可用成功日志')
    // 预览失败后应用按钮仍可点（点击即重试预览）；此时不弹确认
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await settle()

    expect(wrapper.text()).toContain('确认应用组合')
    expect(mocks.applyRecommendedCombo).not.toHaveBeenCalled()
    expect(mocks.fetchApplyPreview).toHaveBeenCalledTimes(2)
  })

  it('apply 接口 409 中文错误直接展示，并复位 loading（可再次操作）', async () => {
    mocks.applyRecommendedCombo.mockRejectedValue({
      response: { data: { detail: '已有应用任务进行中，请稍候' } },
    })
    const wrapper = mountModal()
    await settle()

    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()

    expect(mocks.message.error).toHaveBeenCalledWith('已有应用任务进行中，请稍候')
    expect(mocks.pollTask).not.toHaveBeenCalled()
    expect(findButton(wrapper, '应用此组合')!.attributes('disabled')).toBeUndefined()
  })

  it('应用任务失败时刷新对比并展示「上次应用失败」提示（已应用素材仍可回滚）', async () => {
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()

    // 后端把 latest_apply 归一为 failed，且部分已应用 → 仍可回滚
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'failed',
          applied_count: 3,
          failed_count: 0,
          skipped_count: 0,
          can_rollback: true,
        }),
      }),
    )
    const beforeRefresh = mocks.fetchTaskComparison.mock.calls.length
    mocks.taskRef.value = { id: 21, status: 'failed', error: 'worker 崩溃' }
    await nextTick()
    await settle()

    expect(mocks.fetchTaskComparison.mock.calls.length).toBe(beforeRefresh + 1)
    expect(mocks.message.error).not.toHaveBeenCalled() // 失败提示由 useTaskPolling 统一弹出
    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(wrapper.text()).toContain('上次应用失败')
    expect(wrapper.text()).toContain('可回滚')
    expect(findButton(wrapper, '应用此组合')!.attributes('disabled')).toBeUndefined()
    expect(findButton(wrapper, '回滚上次应用')).toBeTruthy()
  })

  it('应用任务被取消时刷新并提示取消；不 emit applied', async () => {
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()

    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'cancelled',
          applied_count: 2,
          can_rollback: true,
        }),
      }),
    )
    mocks.taskRef.value = { id: 21, status: 'cancelled' }
    await nextTick()
    await settle()

    expect(mocks.message.info).toHaveBeenCalledWith(
      '应用任务已取消：已应用的素材仍可回滚，未应用的素材不会进入快照',
    )
    expect(wrapper.text()).toContain('上次应用已取消')
    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(findButton(wrapper, '回滚上次应用')).toBeTruthy()
  })
})

describe('AnalysisTaskCompareModal · 回滚上次应用', () => {
  it('can_rollback 时显示「回滚上次应用」；确认后调 rollback → 轮询 → 完成提示/emit/刷新', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(makeComparison({ latest_apply: makeLatestApply() }))
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('已应用 9 个素材')
    expect(wrapper.text()).toContain('跳过 1')
    const rollbackBtn = findButton(wrapper, '回滚上次应用')
    expect(rollbackBtn).toBeTruthy()
    expect(rollbackBtn!.attributes('disabled')).toBeUndefined()

    await rollbackBtn!.trigger('click')
    await nextTick()

    // 二次确认：明确恢复 AI 标签/主色、覆盖后续新 AI 标签、保留手动标签
    const confirmText = wrapper.text()
    expect(confirmText).toContain('确认回滚上次应用')
    // 确认弹窗需说明回滚的是哪个批次/组合
    expect(confirmText).toContain('确定回滚批次 #3')
    expect(confirmText).toContain('qwen3-vl:8b × 当前默认提示词')
    expect(confirmText).toContain('本次回滚只影响批次 #3')
    expect(confirmText).toContain('恢复 9 个素材在应用前的 AI 标签与主色')
    expect(confirmText).toContain('若这些素材之后又写入了新的 AI 标签，也会被覆盖')
    expect(confirmText).toContain('手动/种子标签保留')
    expect(mocks.rollbackApplyBatch).not.toHaveBeenCalled()

    await findButton(wrapper, '确认回滚')!.trigger('click')
    await settle()

    expect(mocks.rollbackApplyBatch).toHaveBeenCalledWith(3)
    expect(mocks.message.success).toHaveBeenCalledWith('已创建回滚任务 #25（9 个素材）')
    expect(mocks.pollTask).toHaveBeenCalledWith(25, expect.any(Function))
    // 回滚进行中：按钮显示「回滚中…」并禁用
    const runningBtn = findButton(wrapper, '回滚中…')
    expect(runningBtn).toBeTruthy()
    expect(runningBtn!.attributes('disabled')).toBeDefined()

    const beforeRefresh = mocks.fetchTaskComparison.mock.calls.length
    pollCallbacks.get(25)!({
      mode: 'rollback',
      restored_count: 9,
      failed_count: 0,
      skipped_count: 1,
    })
    await settle()

    expect(mocks.message.success).toHaveBeenCalledWith('回滚完成：恢复 9 个素材，跳过 1')
    expect(wrapper.emitted('rolled-back')?.[0]).toEqual([
      { sourceTaskId: 12, rollbackTaskId: 25, count: 9, failedCount: 0, skippedCount: 1 },
    ])
    expect(mocks.fetchTaskComparison.mock.calls.length).toBe(beforeRefresh + 1)
    // 回滚完成后刷新到 rolled_back 状态（mock 未变时仍按服务端返回渲染）
    expect(findButton(wrapper, '回滚中…')).toBeFalsy()
  })

  it('rollback_task_status=running：显示「回滚中…」并禁用，重开自动接管轮询', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          can_rollback: false,
          rollback_task_id: 25,
          rollback_task_status: 'running',
        }),
      }),
    )
    const wrapper = mountModal()
    await settle()

    const btn = findButton(wrapper, '回滚中…')
    expect(btn).toBeTruthy()
    expect(btn!.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('回滚任务执行中')
    // 重新打开时按 rollback_task_status 自动恢复轮询
    expect(mocks.pollTask).toHaveBeenCalledWith(25, expect.any(Function))
  })

  it('回滚失败：显示「重试回滚」并可重新发起', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          can_rollback: true,
          rollback_task_id: 25,
          rollback_task_status: 'failed',
        }),
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('上次回滚失败')
    const retryBtn = findButton(wrapper, '重试回滚')
    expect(retryBtn).toBeTruthy()
    expect(retryBtn!.attributes('disabled')).toBeUndefined()

    await retryBtn!.trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('确认回滚上次应用')
    await findButton(wrapper, '确认回滚')!.trigger('click')
    await settle()
    expect(mocks.rollbackApplyBatch).toHaveBeenCalledWith(3)
    expect(mocks.pollTask).toHaveBeenCalledWith(25, expect.any(Function))
  })

  it('已回滚 / 无批次时不显示回滚按钮', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'rolled_back',
          can_rollback: false,
          rolled_back_at: '2026-12-15T10:10:00Z',
        }),
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('已回滚')
    expect(findButton(wrapper, '回滚上次应用')).toBeFalsy()

    mocks.fetchTaskComparison.mockResolvedValue(makeComparison({ latest_apply: null }))
    const empty = mountModal()
    await settle()
    expect(empty.text()).toContain('尚未应用过任何组合')
    expect(findButton(empty, '回滚上次应用')).toBeFalsy()
  })

  it('applied_count=0 但快照非空（can_rollback=true）仍可回滚，确认文案按快照恢复', async () => {
    // worker 可能崩溃在「快照已落库、计数尚未落库」之间：后端 can_rollback 不再要求 applied_count>0
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          applied_count: 0,
          failed_count: 0,
          skipped_count: 0,
          can_rollback: true,
        }),
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('应用前快照已保存')
    const btn = findButton(wrapper, '回滚上次应用')
    expect(btn).toBeTruthy()
    expect(btn!.attributes('disabled')).toBeUndefined()
    await btn!.trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('将按已保存的快照恢复')
    expect(wrapper.text()).not.toContain('将恢复 0 个素材')
  })
})

describe('AnalysisTaskCompareModal · 错误态与生命周期', () => {
  it('旧任务 400：展示后端中文 detail，不显示组合空表；重试可重新请求', async () => {
    mocks.fetchTaskComparison.mockRejectedValueOnce({
      response: { status: 400, data: { detail: '旧任务不支持自动对比：分析日志缺少 task_id' } },
    })
    const wrapper = mountModal()
    await settle()

    const text = wrapper.text()
    expect(text).toContain('无法加载组合对比')
    expect(text).toContain('旧任务不支持自动对比：分析日志缺少 task_id')
    expect(text).toContain('旧任务、未完成任务或无成功日志的任务暂不支持自动对比')
    expect(wrapper.find('table').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('组合指标汇总')

    // 重试：接口恢复后展示正常对比
    await findButton(wrapper, '重试')!.trigger('click')
    await settle()
    expect(mocks.fetchTaskComparison).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('组合指标汇总')
  })

  it('未完成 409：展示后端中文提示；网络错误展示中文可读文案（不出现英文 Network Error）', async () => {
    mocks.fetchTaskComparison.mockRejectedValueOnce({
      response: { status: 409, data: { detail: '任务尚未完成，无法查看对比与推荐' } },
    })
    const unfinished = mountModal()
    await settle()
    expect(unfinished.text()).toContain('任务尚未完成，无法查看对比与推荐')
    expect(unfinished.find('table').exists()).toBe(false)

    mocks.fetchTaskComparison.mockRejectedValueOnce(new Error('Network Error'))
    const network = mountModal()
    await settle()
    expect(network.text()).toContain('加载组合对比失败：网络异常')
    expect(network.text()).toContain('确认后端已启动')
    expect(network.text()).not.toContain('Network Error')
    expect(network.find('table').exists()).toBe(false)
  })

  it('200 但无组合结果：显示明确空态说明，不显示空表', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({ combinations: [], combination_count: 0, recommendation: null }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('该任务没有可对比的组合结果')
    expect(wrapper.find('table').exists()).toBe(false)
    expect(mocks.fetchApplyPreview).not.toHaveBeenCalled()
  })

  it('关闭弹窗停止本地轮询；重新打开按 latest_apply 自动恢复进行中的应用任务', async () => {
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()
    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))

    // 关闭：停止轮询（后台任务继续）
    await wrapper.setProps({ visible: false })
    await settle()
    expect(mocks.stopPolling).toHaveBeenCalled()
    expect(wrapper.find('.modal-stub').exists()).toBe(false)

    // 重新打开：latest_apply 仍是进行中 → 自动接管应用任务轮询
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'running',
          apply_task_id: 21,
          can_rollback: false,
        }),
      }),
    )
    await wrapper.setProps({ visible: true })
    await settle()

    expect(mocks.fetchTaskComparison).toHaveBeenCalledTimes(2)
    expect(mocks.pollTask).toHaveBeenCalledTimes(2)
    expect(mocks.pollTask).toHaveBeenLastCalledWith(21, expect.any(Function))
    expect(findButton(wrapper, '应用此组合')!.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('应用任务进行中')

    // 接管后完成：仍会 emit applied 并刷新
    pollCallbacks.get(21)!({ mode: 'apply', applied_count: 9, failed_count: 0, skipped_count: 1 })
    await settle()
    expect(wrapper.emitted('applied')?.[0]).toEqual([
      { sourceTaskId: 12, applyTaskId: 21, count: 9, failedCount: 0, skippedCount: 1 },
    ])

    // 卸载：停止轮询，避免父级销毁后仍轮询
    wrapper.unmount()
    expect(mocks.stopPolling).toHaveBeenCalled()
  })

  it('未选择任务（taskId=null）时不请求接口，显示未选择提示', async () => {
    const wrapper = mountModal({ taskId: null })
    await settle()

    expect(mocks.fetchTaskComparison).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('未选择任务')
  })
})

describe('AnalysisTaskCompareModal · 提交在途与轮询生命周期', () => {
  it('确认应用请求在途时关闭弹窗：不启动隐藏轮询、不 emit；重开按 latest_apply 自动接管', async () => {
    let resolveApply!: (value: unknown) => void
    mocks.applyRecommendedCombo.mockReturnValue(
      new Promise((resolve) => {
        resolveApply = resolve
      }),
    )
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')

    // 请求在途：关闭弹窗（任务仍会在后台执行）
    await wrapper.setProps({ visible: false })
    await settle()
    resolveApply({
      batch_id: 3,
      task_id: 21,
      count: 9,
      skipped_count: 1,
      message: '已创建应用任务 #21（9 个素材）',
    })
    await settle()

    // 关闭后：不启动隐藏轮询、不 emit、不弹成功提示
    expect(mocks.pollTask).not.toHaveBeenCalled()
    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(mocks.message.success).not.toHaveBeenCalled()

    // 重开：latest_apply 显示进行中 → 按 latest 自动接管
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'running',
          apply_task_id: 21,
          can_rollback: false,
        }),
      }),
    )
    await wrapper.setProps({ visible: true })
    await settle()
    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))
    expect(wrapper.text()).toContain('应用任务进行中')
  })

  it('确认应用请求在途时切换任务：不启动轮询、不 emit/刷新错任务', async () => {
    let resolveApply!: (value: unknown) => void
    mocks.applyRecommendedCombo.mockReturnValue(
      new Promise((resolve) => {
        resolveApply = resolve
      }),
    )
    mocks.fetchTaskComparison.mockImplementation((taskId: number) =>
      Promise.resolve(
        makeComparison({
          task: { ...makeComparison().task, id: taskId },
          latest_apply: null,
        }),
      ),
    )
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')

    // 请求在途：切换到任务 13
    await wrapper.setProps({ taskId: 13 })
    await settle()
    expect(mocks.fetchTaskComparison).toHaveBeenLastCalledWith(13)
    const callsAfterSwitch = mocks.fetchTaskComparison.mock.calls.length

    resolveApply({
      batch_id: 3,
      task_id: 21,
      count: 9,
      skipped_count: 1,
      message: '已创建应用任务 #21（9 个素材）',
    })
    await settle()

    expect(mocks.pollTask).not.toHaveBeenCalled()
    expect(wrapper.emitted('applied')).toBeUndefined()
    // 不为旧任务再刷新/弹提示；当前界面仍是任务 13
    expect(mocks.fetchTaskComparison.mock.calls.length).toBe(callsAfterSwitch)
    expect(mocks.message.success).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('任务 #13')
  })

  it('确认回滚请求在途时关闭弹窗：不启动轮询、不 emit', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(makeComparison({ latest_apply: makeLatestApply() }))
    let resolveRollback!: (value: unknown) => void
    mocks.rollbackApplyBatch.mockReturnValue(
      new Promise((resolve) => {
        resolveRollback = resolve
      }),
    )
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '回滚上次应用')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认回滚')!.trigger('click')

    await wrapper.setProps({ visible: false })
    await settle()
    resolveRollback({
      batch_id: 3,
      task_id: 25,
      count: 9,
      message: '已创建回滚任务 #25（9 个素材）',
    })
    await settle()

    expect(mocks.pollTask).not.toHaveBeenCalled()
    expect(wrapper.emitted('rolled-back')).toBeUndefined()
    expect(mocks.message.success).not.toHaveBeenCalled()
  })

  it('轮询完成回调使用启动时捕获的 sourceTaskId：切换任务后旧回调不 emit/刷新错任务', async () => {
    mocks.fetchTaskComparison.mockImplementation((taskId: number) =>
      Promise.resolve(makeComparison({ task: { ...makeComparison().task, id: taskId } })),
    )
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()
    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))

    // 切到任务 13（旧轮询停止）
    await wrapper.setProps({ taskId: 13 })
    await settle()
    const callsAfterSwitch = mocks.fetchTaskComparison.mock.calls.length
    mocks.message.success.mockClear()

    // 旧任务 21 的成功回调迟到（模拟竞态/已停止轮询仍回调）
    pollCallbacks.get(21)!({ mode: 'apply', applied_count: 9, failed_count: 0, skipped_count: 0 })
    await settle()

    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(mocks.fetchTaskComparison.mock.calls.length).toBe(callsAfterSwitch)
    expect(mocks.message.success).not.toHaveBeenCalled()
  })

  it('轮询连续失败（useTaskPolling onError）：复位 loading、刷新对比且不自动恢复；点刷新后重新接管', async () => {
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()
    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))
    expect(findButton(wrapper, '应用此组合')!.classes()).toContain('arco-btn-loading')

    // 应用任务仍在运行（服务端状态）
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'running',
          apply_task_id: 21,
          can_rollback: false,
        }),
      }),
    )
    // useTaskPolling 连续失败达上限 → 回调 onError
    mocks.pollingOptions!.onError!(new Error('502'))
    await settle()

    // loading 已复位（任务仍在运行 → 按钮禁用但不再转圈），并提示可刷新重新接管
    const applyBtnAfterError = findButton(wrapper, '应用此组合')!
    expect(applyBtnAfterError.classes()).not.toContain('arco-btn-loading')
    expect(applyBtnAfterError.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('状态轮询已停止')
    expect(wrapper.text()).toContain('任务仍在后台执行')
    expect(mocks.fetchTaskComparison).toHaveBeenCalledTimes(2)
    // 错误回调里的刷新不自动恢复轮询（避免失败循环）
    expect(mocks.pollTask).toHaveBeenCalledTimes(1)

    // 手动点「刷新」→ autoResume=true，重新接管轮询
    await findButton(wrapper, '刷新')!.trigger('click')
    await settle()
    expect(mocks.fetchTaskComparison).toHaveBeenCalledTimes(3)
    expect(mocks.pollTask).toHaveBeenCalledTimes(2)
    expect(mocks.pollTask).toHaveBeenLastCalledWith(21, expect.any(Function))
    expect(findButton(wrapper, '应用此组合')!.classes()).toContain('arco-btn-loading')
    // 重新接管后提示消失
    expect(wrapper.text()).not.toContain('状态轮询已停止')
  })

  it('pending 应用任务被删除（404 → 批次归一 cancelled）：停止轮询、复位 loading，展示「上次应用已取消或未执行」', async () => {
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')
    await settle()
    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))
    expect(findButton(wrapper, '应用此组合')!.classes()).toContain('arco-btn-loading')

    // 任务被删除：后端把批次状态归一为 cancelled（apply_task 缺失）
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({
        latest_apply: makeLatestApply({
          status: 'cancelled',
          apply_task_id: 21,
          applied_count: 0,
          failed_count: 0,
          skipped_count: 10,
          can_rollback: false,
        }),
      }),
    )
    mocks.pollingOptions!.onError!({ response: { status: 404 } })
    await settle()

    const applyBtn = findButton(wrapper, '应用此组合')!
    expect(applyBtn.classes()).not.toContain('arco-btn-loading')
    expect(applyBtn.attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).not.toContain('应用任务进行中')
    expect(wrapper.text()).toContain('上次应用已取消或未执行')
    // 无进行中任务：不自动恢复轮询，也不永久「应用中」
    expect(mocks.pollTask).toHaveBeenCalledTimes(1)
    expect(mocks.fetchTaskComparison).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('状态轮询已停止')
  })

  it('提交在途关闭后马上重开同一任务：响应到达只刷新对比，由 latest_apply 接管（不直接 poll/emit）', async () => {
    let resolveApply!: (value: unknown) => void
    mocks.applyRecommendedCombo.mockReturnValue(
      new Promise((resolve) => {
        resolveApply = resolve
      }),
    )
    const runningComparison = makeComparison({
      latest_apply: makeLatestApply({
        status: 'running',
        apply_task_id: 21,
        can_rollback: false,
      }),
    })
    // 第 1 次（初始）/ 第 2 次（重开时）都还没落批次；第 3 次（响应后刷新）出现 running 批次
    mocks.fetchTaskComparison
      .mockResolvedValueOnce(makeComparison())
      .mockResolvedValueOnce(makeComparison())
      .mockResolvedValue(runningComparison)
    const wrapper = mountModal()
    await settle()
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    await findButton(wrapper, '确认应用')!.trigger('click')

    // 请求在途：关闭后马上重开同一任务
    await wrapper.setProps({ visible: false })
    await settle()
    await wrapper.setProps({ visible: true })
    await settle()
    expect(mocks.pollTask).not.toHaveBeenCalled()

    // 响应到达：不直接启动轮询/emit；刷新对比后由 latest_apply 自动接管
    resolveApply({
      batch_id: 3,
      task_id: 21,
      count: 9,
      skipped_count: 1,
      message: '已创建应用任务 #21（9 个素材）',
    })
    await settle()

    expect(mocks.pollTask).toHaveBeenCalledWith(21, expect.any(Function))
    expect(wrapper.emitted('applied')).toBeUndefined()
    expect(mocks.message.success).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('应用任务进行中')
    expect(wrapper.text()).toContain('任务 #12')
  })
})

describe('AnalysisTaskCompareModal · 应用记录（多批次与逐批次回滚）', () => {
  it('失败/无快照的新批次不遮蔽旧批次回滚：应用记录逐行展示，可回滚旧批次', async () => {
    const failedNew = makeLatestApply({
      id: 5,
      apply_task_id: 22,
      combo_key: COMBO_B,
      prompt_label: '历史版本提示词',
      status: 'failed',
      applied_count: 0,
      failed_count: 0,
      skipped_count: 10,
      finished_at: '2026-12-15T10:20:00Z',
      can_rollback: false,
      rollback_task_id: null,
      rollback_task_status: null,
    })
    const oldOk = makeLatestApply({
      id: 3,
      apply_task_id: 21,
      applied_count: 9,
      skipped_count: 1,
      can_rollback: true,
      finished_at: '2026-12-15T10:06:30Z',
    })
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({ latest_apply: failedNew, apply_batches: [failedNew, oldOk] }),
    )
    const wrapper = mountModal()
    await settle()

    const text = wrapper.text()
    expect(text).toContain('应用记录')
    expect(text).toContain('批次 #5')
    expect(text).toContain('批次 #3')
    expect(text).toContain('qwen3-vl:8b × 历史版本提示词')
    expect(text).toContain('qwen3-vl:8b × 当前默认提示词')
    expect(text).toContain('上次应用失败')
    // 最新批次失败且无快照：latest 区域没有回滚按钮；但旧批次在应用记录里仍可回滚
    expect(findButton(wrapper, '回滚上次应用')).toBeFalsy()
    const oldRow = wrapper.findAll('.batch-row').find((row) => row.text().includes('批次 #3'))!
    const newRow = wrapper.findAll('.batch-row').find((row) => row.text().includes('批次 #5'))!
    expect(oldRow.text()).toContain('可回滚（未回滚）')
    expect(newRow.text()).toContain('无快照可回滚')
    const oldRollbackBtn = oldRow.findAll('button').find((b) => b.text().includes('回滚此批次'))!
    expect(oldRollbackBtn).toBeTruthy()
    expect(oldRollbackBtn.attributes('disabled')).toBeUndefined()
    expect(newRow.findAll('button').some((b) => b.text().includes('回滚'))).toBe(false)

    // 点旧批次「回滚此批次」→ 确认弹窗说明批次 #3 与组合 → 按旧批次 id 调 rollback
    await oldRollbackBtn.trigger('click')
    await nextTick()
    const confirmText = wrapper.text()
    expect(confirmText).toContain('确认回滚批次 #3')
    expect(confirmText).toContain('确定回滚批次 #3')
    expect(confirmText).toContain('qwen3-vl:8b × 当前默认提示词')
    expect(confirmText).toContain('本次回滚只影响批次 #3')

    await findButton(wrapper, '确认回滚')!.trigger('click')
    await settle()
    expect(mocks.rollbackApplyBatch).toHaveBeenCalledWith(3)
    expect(mocks.pollTask).toHaveBeenCalledWith(25, expect.any(Function))

    // 回滚完成：emit + 刷新
    pollCallbacks.get(25)!({
      mode: 'rollback',
      restored_count: 9,
      failed_count: 0,
      skipped_count: 0,
    })
    await settle()
    expect(wrapper.emitted('rolled-back')?.[0]).toEqual([
      { sourceTaskId: 12, rollbackTaskId: 25, count: 9, failedCount: 0, skippedCount: 0 },
    ])
    expect(mocks.fetchTaskComparison.mock.calls.length).toBeGreaterThanOrEqual(2)
  })

  it('应用记录展示已回滚批次（不提供回滚按钮）；最新批次可回滚时两处入口并存', async () => {
    const rolledBackOld = makeLatestApply({
      id: 2,
      apply_task_id: 18,
      rollback_task_id: 19,
      status: 'rolled_back',
      can_rollback: false,
      rolled_back_at: '2026-12-15T09:00:00Z',
    })
    const latestOk = makeLatestApply({ id: 4, can_rollback: true })
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({ latest_apply: latestOk, apply_batches: [latestOk, rolledBackOld] }),
    )
    const wrapper = mountModal()
    await settle()

    expect(findButton(wrapper, '回滚上次应用')).toBeTruthy()
    const oldRow = wrapper.findAll('.batch-row').find((row) => row.text().includes('批次 #2'))!
    expect(oldRow.text()).toContain('已回滚（')
    expect(oldRow.findAll('button').some((b) => b.text().includes('回滚'))).toBe(false)
    const latestRow = wrapper.findAll('.batch-row').find((row) => row.text().includes('批次 #4'))!
    expect(latestRow.findAll('button').some((b) => b.text().includes('回滚此批次'))).toBe(true)
  })

  it('旧批次回滚进行中（行 rollback_task_status=running）：该行显示「回滚中…」并禁用，自动接管轮询', async () => {
    const failedNew = makeLatestApply({
      id: 5,
      status: 'failed',
      applied_count: 0,
      can_rollback: false,
    })
    const oldRolling = makeLatestApply({
      id: 3,
      can_rollback: false,
      rollback_task_id: 25,
      rollback_task_status: 'running',
    })
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({ latest_apply: failedNew, apply_batches: [failedNew, oldRolling] }),
    )
    const wrapper = mountModal()
    await settle()

    expect(mocks.pollTask).toHaveBeenCalledWith(25, expect.any(Function))
    const oldRow = wrapper.findAll('.batch-row').find((row) => row.text().includes('批次 #3'))!
    expect(oldRow.text()).toContain('回滚中…')
    const rowBtn = oldRow.findAll('button').find((b) => b.text().includes('回滚中…'))!
    expect(rowBtn.attributes('disabled')).toBeDefined()
    // 最新批次失败无快照（无按钮），但提示回滚任务进行中
    expect(wrapper.text()).toContain('回滚任务执行中')
    expect(findButton(wrapper, '回滚上次应用')).toBeFalsy()
  })

  it('旧数据无 apply_batches 时应用记录回退为 [latest_apply] 单行展示', async () => {
    mocks.fetchTaskComparison.mockResolvedValue(
      makeComparison({ latest_apply: makeLatestApply(), apply_batches: undefined }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('应用记录')
    const rows = wrapper.findAll('.batch-row')
    expect(rows).toHaveLength(1)
    expect(rows[0]!.text()).toContain('批次 #3')
    expect(rows[0]!.text()).toContain('可回滚（未回滚）')
    expect(findButton(wrapper, '回滚此批次')).toBeTruthy()
  })
})

describe('AnalysisTaskCompareModal · 应用预览跳过原因', () => {
  it('展示全部跳过原因：无日志/失败/已删除/无标签，确认弹窗跳过合计与 skipped_count 口径一致', async () => {
    mocks.fetchApplyPreview.mockResolvedValue(
      makePreview({
        material_count: 10,
        applicable_count: 4,
        skipped_no_log_count: 1,
        skipped_failed_count: 2,
        skipped_deleted_count: 1,
        skipped_no_tags_count: 2,
        existing_ai_tagged_count: 0,
        existing_ai_tag_count: 0,
      }),
    )
    const wrapper = mountModal()
    await settle()

    const stats = wrapper.findAll('.preview-stat').map((s) => s.text())
    expect(stats.some((s) => s.includes('可应用') && s.includes('4 个素材'))).toBe(true)
    expect(stats.some((s) => s.includes('跳过无日志') && s.includes('1 个'))).toBe(true)
    expect(stats.some((s) => s.includes('跳过失败') && s.includes('2 个'))).toBe(true)
    expect(stats.some((s) => s.includes('跳过已删除') && s.includes('1 个'))).toBe(true)
    expect(stats.some((s) => s.includes('跳过无标签') && s.includes('2 个'))).toBe(true)
    expect(wrapper.text()).toContain('跳过合计 6 个')
    expect(wrapper.text()).toContain('不会覆盖现有 AI 标签')

    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    const confirmText = wrapper.text()
    expect(confirmText).toContain('可应用 4 个素材')
    expect(confirmText).toContain(
      '将跳过 6 个素材（跳过无日志 1、跳过失败 2、跳过已删除 1、跳过无标签 2）',
    )
    expect(confirmText).toContain('跳过项不会写入，也不进入快照')
  })

  it('旧后端缺 skipped_failed_count/skipped_no_tags_count 时按总数反推失败跳过数', async () => {
    // 旧后端：material 10, applicable 7, no_log 1, deleted 0 → 实际跳过 3，缺的 2 个归入「失败」
    const oldPreview = makePreview({
      material_count: 10,
      applicable_count: 7,
      skipped_no_log_count: 1,
      skipped_deleted_count: 0,
      existing_ai_tagged_count: 0,
      existing_ai_tag_count: 0,
    })
    delete oldPreview.skipped_failed_count
    delete oldPreview.skipped_no_tags_count
    mocks.fetchApplyPreview.mockResolvedValue(oldPreview)
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('跳过合计 3 个')
    await findButton(wrapper, '应用此组合')!.trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain(
      '将跳过 3 个素材（跳过无日志 1、跳过失败 2、跳过已删除 0、跳过无标签 0）',
    )
  })

  it('零标签成功日志不再算可应用：applicable_count=0 时提示不可应用并禁用按钮', async () => {
    mocks.fetchApplyPreview.mockResolvedValue(
      makePreview({
        material_count: 10,
        applicable_count: 0,
        skipped_no_log_count: 0,
        skipped_failed_count: 0,
        skipped_deleted_count: 0,
        skipped_no_tags_count: 10,
        existing_ai_tagged_count: 0,
        existing_ai_tag_count: 0,
        sample: [],
      }),
    )
    const wrapper = mountModal()
    await settle()

    expect(wrapper.text()).toContain('该组合没有可应用的素材')
    expect(wrapper.text()).toContain('跳过无标签')
    const applyBtn = findButton(wrapper, '应用此组合')!
    expect(applyBtn.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('暂无样例素材')
  })
})
