/**
 * 标签分析面板（AnalysisPanel）接线测试：
 * - 「组合分析结果」卡片挂在 MultiModelAnalyzeCard 之后、分析历史之前；
 * - 组合分析任务创建/结算后递增 refreshKey，触发结果卡片重载；
 * - onTaskSettled 仍保留刷新历史筛选下拉（refreshFilterOptions(true)）；
 * - 应用/回滚后卡片 emit('changed') → 刷新队列统计与分析任务列表；
 * - 挂载/卸载生命周期（加载 + 启停轮询）不回退。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内聚子组件替身，按引用/名称查找更稳 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  queueOptions: null as null | { onTaskSettled?: () => void; loadHistory?: () => void },
  triggerBatchAnalyze: vi.fn(),
  loadQueue: vi.fn(),
  loadAnalysisTasks: vi.fn(),
  startPolling: vi.fn(),
  stopPolling: vi.fn(),
  stopBatchPolling: vi.fn(),
  resumeBatchAnalyzeTask: vi.fn(),
  loadHistory: vi.fn(),
  refreshFilterOptions: vi.fn(),
  loadModelNames: vi.fn(),
  loadPromptVersions: vi.fn(),
  loadPromptNames: vi.fn(),
  abortHistoryRequest: vi.fn(),
}))

vi.mock('@/composables/useAnalysisQueue', async () => {
  const { ref } = await import('vue')
  return {
    useAnalysisQueue: (options: { onTaskSettled?: () => void; loadHistory?: () => void }) => {
      mocks.queueOptions = options
      const noop = vi.fn()
      return {
        queueStats: ref({ total: 0, analyzed: 0, unanalyzed: 0, failed: 0 }),
        activeAnalyses: ref({}),
        batchAnalyzing: ref(false),
        analysisTasks: ref([]),
        pendingQueue: ref([]),
        queuePaused: ref(false),
        pendingTaskIds: ref([]),
        triggerBatchAnalyze: mocks.triggerBatchAnalyze,
        pauseTaskById: noop,
        resumeTaskById: noop,
        cancelTaskById: noop,
        retryAnalysis: noop,
        togglePauseQueue: noop,
        cancelQueueItem: noop,
        loadQueue: mocks.loadQueue,
        loadAnalysisTasks: mocks.loadAnalysisTasks,
        startPolling: mocks.startPolling,
        stopPolling: mocks.stopPolling,
        stopBatchPolling: mocks.stopBatchPolling,
        resumeBatchAnalyzeTask: mocks.resumeBatchAnalyzeTask,
      }
    },
  }
})

vi.mock('@/composables/useAnalysisHistory', async () => {
  const { ref } = await import('vue')
  return {
    useAnalysisHistory: () => {
      const noop = vi.fn()
      return {
        history: ref([]),
        historyTotal: ref(0),
        historyPage: ref(1),
        historyPageSize: ref(20),
        historyFilter: ref(null),
        historyModelFilter: ref(null),
        historyPromptFilter: ref(null),
        historyPromptNameFilter: ref(null),
        historySearchId: ref(''),
        historyStartDate: ref(null),
        historyEndDate: ref(null),
        historySortBy: ref(null),
        historyLoading: ref(false),
        selectedHistoryIds: ref(new Set<number>()),
        historyModelNames: ref([]),
        historyPromptVersions: ref([]),
        historyPromptNames: ref([]),
        clearingFailed: ref(false),
        retryingAll: ref(false),
        filterHistory: noop,
        filterByModel: noop,
        filterByPrompt: noop,
        filterByPromptName: noop,
        searchById: noop,
        filterByDate: noop,
        sortByTime: noop,
        exportHistoryCsv: noop,
        onHistoryPageChange: noop,
        batchDeleteHistory: noop,
        batchRetryHistory: noop,
        toggleSelectHistory: noop,
        selectAllHistory: noop,
        deleteLog: noop,
        deleteInspirationFromHistory: noop,
        retryAllFailed: noop,
        deleteAllFailed: noop,
        applyLogToMaterial: noop,
        loadHistory: mocks.loadHistory,
        loadModelNames: mocks.loadModelNames,
        loadPromptVersions: mocks.loadPromptVersions,
        loadPromptNames: mocks.loadPromptNames,
        refreshFilterOptions: mocks.refreshFilterOptions,
        abortHistoryRequest: mocks.abortHistoryRequest,
      }
    },
  }
})

vi.mock('@/composables/useAnalysisDetail', async () => {
  const { ref } = await import('vue')
  return {
    useAnalysisDetail: () => ({
      detailVisible: ref(false),
      detailLoading: ref(false),
      currentDetail: ref(null),
      viewDetail: vi.fn(),
    }),
  }
})

vi.mock('@/composables/useAnalysisCompare', async () => {
  const { ref } = await import('vue')
  return {
    useAnalysisCompare: () => ({
      compareVisible: ref(false),
      compareLoading: ref(false),
      compareData: ref(null),
      viewCompare: vi.fn(),
      compareBatchVisible: ref(false),
      compareBatchLoading: ref(false),
      compareBatchData: ref(null),
      viewCompareBatch: vi.fn(),
    }),
  }
})

import AnalysisPanel from '../AnalysisPanel.vue'

const MultiModelStub = defineComponent({
  name: 'MultiModelAnalyzeCard',
  props: { submitting: { type: Boolean, default: false } },
  emits: ['submit'],
  render() {
    return h('div', { class: 'multi-card-stub' })
  },
})

const ResultsCardStub = defineComponent({
  name: 'AnalysisTaskResultsCard',
  props: { refreshKey: { type: Number, default: 0 } },
  emits: ['changed'],
  render() {
    return h('div', { class: 'results-card-stub' })
  },
})

const HistoryCardStub = defineComponent({
  name: 'AnalysisHistoryCard',
  render() {
    return h('div', { class: 'history-card-stub' })
  },
})

function mountPanel() {
  return mount(AnalysisPanel, {
    global: {
      plugins: [ArcoVue],
      stubs: {
        AnalysisStatsCard: defineComponent({
          name: 'AnalysisStatsCard',
          render: () => h('div', { class: 'stats-card-stub' }),
        }),
        AnalysisQueueOverview: true,
        MultiModelAnalyzeCard: MultiModelStub,
        AnalysisTaskResultsCard: ResultsCardStub,
        AnalysisHistoryCard: HistoryCardStub,
        AnalysisDetailModal: true,
        AnalysisCompareModal: true,
        AnalysisCompareBatchModal: true,
        ImageLightbox: true,
      },
    },
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.queueOptions = null
  mocks.triggerBatchAnalyze.mockResolvedValue(undefined)
})

describe('AnalysisPanel · 组合分析结果卡片接线', () => {
  it('卡片挂在「组合分析」之后、「分析历史」之前', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    const html = wrapper.html()
    const multiIdx = html.indexOf('multi-card-stub')
    const resultsIdx = html.indexOf('results-card-stub')
    const historyIdx = html.indexOf('history-card-stub')
    expect(multiIdx).toBeGreaterThanOrEqual(0)
    expect(resultsIdx).toBeGreaterThan(multiIdx)
    expect(historyIdx).toBeGreaterThan(resultsIdx)
  })

  it('挂载时加载队列/历史并启动轮询；卸载时停止轮询与终止历史请求', async () => {
    const wrapper = mountPanel()
    await flushPromises()

    expect(mocks.loadQueue).toHaveBeenCalled()
    expect(mocks.loadHistory).toHaveBeenCalled()
    expect(mocks.loadModelNames).toHaveBeenCalled()
    expect(mocks.loadPromptVersions).toHaveBeenCalled()
    expect(mocks.loadPromptNames).toHaveBeenCalled()
    expect(mocks.startPolling).toHaveBeenCalled()
    expect(mocks.resumeBatchAnalyzeTask).toHaveBeenCalled()

    wrapper.unmount()
    expect(mocks.stopPolling).toHaveBeenCalled()
    expect(mocks.stopBatchPolling).toHaveBeenCalled()
    expect(mocks.abortHistoryRequest).toHaveBeenCalled()
  })

  it('组合分析任务结算（onTaskSettled）→ 刷新历史筛选并递增结果卡片 refreshKey', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    const card = wrapper.findComponent(ResultsCardStub)
    expect(card.props('refreshKey')).toBe(0)

    mocks.queueOptions!.onTaskSettled!()
    await flushPromises()

    expect(mocks.refreshFilterOptions).toHaveBeenCalledWith(true)
    expect(card.props('refreshKey')).toBe(1)
  })

  it('提交组合分析后：调用队列提交、刷新历史筛选并递增 refreshKey', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    const card = wrapper.findComponent(ResultsCardStub)

    wrapper.findComponent(MultiModelStub).vm.$emit('submit', {
      models: ['qwen3-vl:8b'],
      promptIds: [0],
      applyTags: false,
    })
    await flushPromises()

    expect(mocks.triggerBatchAnalyze).toHaveBeenCalledWith({
      models: ['qwen3-vl:8b'],
      promptIds: [0],
      applyTags: false,
    })
    expect(mocks.loadHistory).toHaveBeenCalled()
    expect(mocks.refreshFilterOptions).toHaveBeenCalledWith(true)
    expect(card.props('refreshKey')).toBe(1)
  })

  it('应用/回滚后卡片 emit changed → 刷新队列统计与分析任务列表（历史日志不变）', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    const card = wrapper.findComponent(ResultsCardStub)

    mocks.loadQueue.mockClear()
    mocks.loadAnalysisTasks.mockClear()
    mocks.loadHistory.mockClear()

    card.vm.$emit('changed')
    await flushPromises()

    expect(mocks.loadQueue).toHaveBeenCalledTimes(1)
    expect(mocks.loadAnalysisTasks).toHaveBeenCalledTimes(1)
    expect(mocks.loadHistory).not.toHaveBeenCalled()
  })
})
