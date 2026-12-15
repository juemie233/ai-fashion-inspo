/**
 * AnalysisQueueOverview（标签分析 · 分析队列总览）测试：
 * - 「按指定数量分析」入口：默认值、数量夹取（未分析数 / 单次上限 5000）、超限提示；
 * - 进度条使用成功数（total - unanalyzed），不再把 analyzed（含失败的尝试数）当成功；
 * - 显式批量分析入口（分析全部 / 分析 N 个）先弹确认（自动删图风险），取消不提交；
 * - 运行中/已暂停行级操作：暂停、恢复、取消；paused + claimed_by 显示「暂停收尾中…」并禁用恢复；
 * - 行级按钮防重（pendingTaskIds 在途时禁用）。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内聚 Arco 桩组件，按引用查找更稳 */

import { defineComponent, h } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { Modal } from '@arco-design/web-vue'
import AnalysisQueueOverview from '../AnalysisQueueOverview.vue'
import type { QueueStats, TaskInfo } from '@/types/analysis'

vi.mock('@/api/inspirations', () => ({ getFileUrl: (path: string) => `/files/${path}` }))

const buttonStub = defineComponent({
  name: 'AButton',
  props: {
    disabled: { type: Boolean, default: false },
    loading: { type: Boolean, default: false },
  },
  emits: ['click'],
  render() {
    return h(
      'button',
      {
        disabled: this.disabled || this.loading,
        'data-loading': String(this.loading),
        onClick: () => this.$emit('click'),
      },
      this.$slots.default?.(),
    )
  },
})

/** 桩件模拟用户输入：直接把输入值作为 update:modelValue 抛出（真实 Arco 的 max 夹取不参与） */
const inputNumberStub = defineComponent({
  name: 'AInputNumber',
  props: {
    modelValue: { type: Number, default: 0 },
    disabled: { type: Boolean, default: false },
  },
  emits: ['update:modelValue'],
  render() {
    return h('input', {
      type: 'number',
      value: this.modelValue,
      disabled: this.disabled,
      onInput: (e: Event) =>
        this.$emit('update:modelValue', Number((e.target as HTMLInputElement).value)),
    })
  },
})

/** 进度条桩：把 percent 透出到 data-percent 便于断言成功数口径 */
const progressStub = defineComponent({
  name: 'AProgress',
  props: { percent: { type: Number, default: 0 } },
  render() {
    return h('div', { class: 'progress-stub', 'data-percent': String(this.percent) })
  },
})
const cardStub = defineComponent({
  name: 'ACard',
  render() {
    return h('div', this.$slots.default?.())
  },
})
const alertStub = defineComponent({
  name: 'AAlert',
  render() {
    return h('div', this.$slots.default?.())
  },
})

/** 按未分析数量挂载队列总览（总数为「已分析 100 + 未分析 N」，保证统计自洽） */
function mountOverview(
  unanalyzed: number,
  analysisTasks: unknown[] = [],
  overrides: {
    queueStats?: Partial<QueueStats>
    pendingTaskIds?: number[]
  } = {},
): VueWrapper {
  return mount(AnalysisQueueOverview, {
    props: {
      queueStats: {
        total: 100 + unanalyzed,
        analyzed: 100,
        unanalyzed,
        failed: 0,
        ...overrides.queueStats,
      },
      batchAnalyzing: false,
      analysisTasks: analysisTasks as never,
      activeAnalyses: {},
      pendingQueue: [],
      queuePaused: false,
      pendingTaskIds: overrides.pendingTaskIds ?? [],
    },
    global: {
      stubs: {
        'a-button': buttonStub,
        'a-input-number': inputNumberStub,
        'a-progress': progressStub,
        'a-card': cardStub,
        'a-alert': alertStub,
        StatusTag: true,
      },
    },
  })
}

/** 一条运行中的批量分析任务（用于验证行内「取消 / 暂停」入口） */
function runningTask(): TaskInfo {
  return {
    id: 7,
    type: 'batch_analyze',
    status: 'running',
    progress: 0,
    total: 18259,
    done: 0,
    result: null,
    error: null,
    retry_count: 0,
    max_retries: 2,
    next_retry_at: null,
    created_at: '2026-09-20T01:13:25Z',
    updated_at: '2026-09-20T01:28:00Z',
  }
}

/** 一条已暂停的任务（claimed_by 非空表示执行器仍在暂停收尾） */
function pausedTask(claimedBy: string | null = null): TaskInfo {
  return {
    ...runningTask(),
    status: 'paused',
    claimed_by: claimedBy,
    progress: 30,
    done: 30,
  }
}

/** 「分析 N 个」按钮（与「分析全部未分析」按钮区分：后者文案里没有「个」） */
function countButton(wrapper: VueWrapper) {
  return wrapper
    .findAll('button')
    .find((b) => /^分析 \d+ 个$|^无可分析素材$/.test(b.text().trim()))!
}

/** 拦截 Modal.confirm：不打开真实弹窗，返回捕获到的选项 */
function captureConfirm() {
  let captured: { title?: string; content?: string; onOk?: () => void } | null = null
  vi.spyOn(Modal, 'confirm').mockImplementation(((options: {
    title?: string
    content?: string
    onOk?: () => void
  }) => {
    captured = options
    return {} as never
  }) as never)
  return () => captured
}

/** 按文案定位按钮 */
function buttonByText(wrapper: VueWrapper, text: string) {
  return wrapper.findAll('button').find((b) => b.text().trim() === text)!
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('AnalysisQueueOverview · 按指定数量分析', () => {
  it('默认提交 50 个：确认后才提交，按钮文案与提交数量一致', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountOverview(300)
    const button = countButton(wrapper)
    expect(button.text().trim()).toBe('分析 50 个')

    await button.trigger('click')
    // 点击只弹确认，不直接提交
    expect(wrapper.emitted('analyzeCount')).toBeUndefined()
    expect(getConfirm()?.content).toContain('永久删除')
    expect(getConfirm()?.content).toContain('不进入垃圾桶')
    expect(getConfirm()?.content).toContain('不可恢复')
    expect(getConfirm()?.content).toContain('组合分析不会删除图片')

    getConfirm()?.onOk?.()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('analyzeCount')?.[0]).toEqual([50])
  })

  it('输入任意数量后按该数量提交', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountOverview(3000)
    await wrapper.find('input[type="number"]').setValue('200')

    expect(countButton(wrapper).text().trim()).toBe('分析 200 个')

    await countButton(wrapper).trigger('click')
    getConfirm()?.onOk?.()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('analyzeCount')?.[0]).toEqual([200])
  })

  it('取消确认不提交（用户取消则不调用后端）', async () => {
    captureConfirm()
    const wrapper = mountOverview(300)

    await buttonByText(wrapper, '分析全部未分析 (300)').trigger('click')
    // 未调用 onOk（相当于点取消）
    expect(wrapper.emitted('analyzeAll')).toBeUndefined()
    expect(wrapper.emitted('analyzeCount')).toBeUndefined()
  })

  it('分析全部未分析：确认后发出 analyzeAll', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountOverview(12)

    await buttonByText(wrapper, '分析全部未分析 (12)').trigger('click')
    expect(wrapper.emitted('analyzeAll')).toBeUndefined()
    getConfirm()?.onOk?.()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('analyzeAll')).toBeTruthy()
  })

  it('输入数量超过未分析数时夹到实际数量，不提交空批次', async () => {
    captureConfirm()
    const wrapper = mountOverview(30)
    await wrapper.find('input[type="number"]').setValue('500')

    expect(countButton(wrapper).text().trim()).toBe('分析 30 个')
  })

  it('单次上限 5000：未分析数超上限时提示，输入超限按 5000 提交', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountOverview(12000)
    expect(wrapper.text()).toContain('单次最多分析 5000 个（当前未分析 12000 个，可分批进行）')

    await wrapper.find('input[type="number"]').setValue('99999')
    expect(countButton(wrapper).text().trim()).toBe('分析 5000 个')

    await countButton(wrapper).trigger('click')
    getConfirm()?.onOk?.()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('analyzeCount')?.[0]).toEqual([5000])
  })

  it('未分析数不足 5000 时输入超限按未分析数夹取并提示实际提交数', async () => {
    captureConfirm()
    const wrapper = mountOverview(3000)
    await wrapper.find('input[type="number"]').setValue('99999')

    expect(countButton(wrapper).text().trim()).toBe('分析 3000 个')
    expect(wrapper.text()).toContain('已按 3000 个提交')
  })

  it('没有未分析素材时输入框与按钮均禁用', () => {
    const wrapper = mountOverview(0)

    expect(wrapper.find('input[type="number"]').attributes('disabled')).toBeDefined()
    const button = countButton(wrapper)
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.text().trim()).toBe('无可分析素材')
  })
})

describe('AnalysisQueueOverview · 进度口径（成功数）', () => {
  it('进度条与统计用 total - unanalyzed 作为成功数，不把 analyzed（含失败尝试）当成功', () => {
    // total=130, unanalyzed=30 → 成功 100；analyzed=110（含失败重试过的尝试数）不能拿来算
    const wrapper = mountOverview(30, [], {
      queueStats: { total: 130, analyzed: 110, unanalyzed: 30, failed: 5 },
    })
    const progress = wrapper.find('.progress-stub')
    expect(progress.attributes('data-percent')).toBe('0.77')
    expect(wrapper.text()).toContain('已成功 100 / 130')
    expect(wrapper.text()).toContain('未分析 30')
    expect(wrapper.text()).toContain('失败 5')
  })
})

describe('AnalysisQueueOverview · 运行中/暂停任务操作', () => {
  it('运行中的任务同时提供「取消」与「暂停」，取消发出 cancelTask', async () => {
    const wrapper = mountOverview(300, [runningTask()])

    const cancel = buttonByText(wrapper, '取消')
    expect(cancel).toBeTruthy()
    expect(buttonByText(wrapper, '⏸ 暂停')).toBeTruthy()

    await cancel.trigger('click')
    expect(wrapper.emitted('cancelTask')?.[0]?.[0]).toMatchObject({
      id: 7,
      status: 'running',
    })
  })

  it('取消按钮不只出现在 pending 行（运行中也能取消，不再只能干等）', () => {
    const wrapper = mountOverview(300, [runningTask()])
    const cancelButtons = wrapper.findAll('button').filter((b) => b.text().trim() === '取消')
    expect(cancelButtons).toHaveLength(1)
  })

  it('已暂停行提供「取消」与「恢复」，取消发出 cancelTask', async () => {
    const wrapper = mountOverview(300, [pausedTask(null)])

    const cancel = buttonByText(wrapper, '取消')
    const resume = buttonByText(wrapper, '▶ 恢复')
    expect(cancel).toBeTruthy()
    expect(resume).toBeTruthy()
    expect(resume.attributes('disabled')).toBeUndefined()

    await cancel.trigger('click')
    expect(wrapper.emitted('cancelTask')?.[0]?.[0]).toMatchObject({ id: 7, status: 'paused' })
  })

  it('paused 且 claimed_by 非空：显示「暂停收尾中…」并禁用恢复按钮', () => {
    const wrapper = mountOverview(300, [pausedTask('worker-1')])

    expect(wrapper.text()).toContain('暂停收尾中…')
    const resume = buttonByText(wrapper, '▶ 恢复')
    expect(resume.attributes('disabled')).toBeDefined()
    // 取消仍可用（后端允许 paused 直接取消）
    expect(buttonByText(wrapper, '取消').attributes('disabled')).toBeUndefined()
  })

  it('行级操作在途（pendingTaskIds）时禁用该行按钮，防止双击', () => {
    const wrapper = mountOverview(300, [runningTask()], { pendingTaskIds: [7] })

    expect(buttonByText(wrapper, '取消').attributes('disabled')).toBeDefined()
    expect(buttonByText(wrapper, '⏸ 暂停').attributes('disabled')).toBeDefined()
  })
})
