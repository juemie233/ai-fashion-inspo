<script setup lang="ts">
/** 标签分析面板：组合分析、分析队列、历史记录、分析详情与结果对比。 */

import { onMounted, onUnmounted, ref } from 'vue'
import AnalysisStatsCard from '@/components/model/AnalysisStatsCard.vue'
import AnalysisQueueOverview from '@/components/model/AnalysisQueueOverview.vue'
import MultiModelAnalyzeCard from '@/components/model/MultiModelAnalyzeCard.vue'
import AnalysisTaskResultsCard from '@/components/model/AnalysisTaskResultsCard.vue'
import AnalysisHistoryCard from '@/components/model/AnalysisHistoryCard.vue'
import AnalysisDetailModal from '@/components/model/AnalysisDetailModal.vue'
import AnalysisCompareModal from '@/components/model/AnalysisCompareModal.vue'
import AnalysisCompareBatchModal from '@/components/model/AnalysisCompareBatchModal.vue'
import ImageLightbox from '@/components/inspiration/ImageLightbox.vue'
import { useAnalysisQueue } from '@/composables/useAnalysisQueue'
import { useAnalysisHistory } from '@/composables/useAnalysisHistory'
import { useAnalysisDetail } from '@/composables/useAnalysisDetail'
import { useAnalysisCompare } from '@/composables/useAnalysisCompare'
import type { MultiAnalyzeParams, TaskInfo } from '@/types/analysis'

// 队列与历史 composable 互相依赖（轮询 / 批量操作需刷新对方数据），
// 通过闭包回调相互注入，避免循环依赖。
let queueApi: ReturnType<typeof useAnalysisQueue>
let historyApi: ReturnType<typeof useAnalysisHistory>

/** 组合分析结果卡片刷新信号：提交组合任务、任务结算、应用/回滚后递增，触发卡片重载 */
const taskResultsRefreshKey = ref(0)

historyApi = useAnalysisHistory({
  loadQueue: () => queueApi.loadQueue(),
  loadActiveAnalyses: () => queueApi.loadActiveAnalyses(),
  loadAnalysisTasks: () => queueApi.loadAnalysisTasks(),
  syncActiveTask: () => queueApi.syncActiveTask(),
})
queueApi = useAnalysisQueue({
  loadHistory: () => {
    // 分析进行中：历史列表与筛选下拉一起跟进（下拉刷新在 useAnalysisHistory 内节流）
    historyApi.loadHistory()
    void historyApi.refreshFilterOptions()
  },
  // 任务完成/失败/取消后，历史筛选的模型/提示词下拉选项可能新增，需一并刷新
  // 同时通知「组合分析结果」卡片重载（终态任务才可查看对比与推荐）
  onTaskSettled: () => {
    historyApi.refreshFilterOptions(true)
    taskResultsRefreshKey.value += 1
  },
})

const detailApi = useAnalysisDetail()
const compareApi = useAnalysisCompare()

// 解构出顶层 ref，便于模板自动解包
const {
  queueStats,
  activeAnalyses,
  batchAnalyzing,
  analysisTasks,
  pendingQueue,
  queuePaused,
  pendingTaskIds,
  triggerBatchAnalyze,
  pauseTaskById,
  resumeTaskById,
  cancelTaskById,
  retryAnalysis,
  togglePauseQueue,
  cancelQueueItem,
} = queueApi

const {
  history,
  historyTotal,
  historyPage,
  historyPageSize,
  historyFilter,
  historyModelFilter,
  historyPromptFilter,
  historyPromptNameFilter,
  historySearchId,
  historyStartDate,
  historyEndDate,
  historySortBy,
  historyLoading,
  selectedHistoryIds,
  historyModelNames,
  historyPromptVersions,
  historyPromptNames,
  clearingFailed,
  retryingAll,
  filterHistory,
  filterByModel,
  filterByPrompt,
  filterByPromptName,
  searchById,
  filterByDate,
  sortByTime,
  exportHistoryCsv,
  onHistoryPageChange,
  batchDeleteHistory,
  batchRetryHistory,
  toggleSelectHistory,
  selectAllHistory,
  deleteLog,
  deleteInspirationFromHistory,
  retryAllFailed,
  deleteAllFailed,
  applyLogToMaterial,
} = historyApi

const { detailVisible, detailLoading, currentDetail, viewDetail } = detailApi
const {
  compareVisible,
  compareLoading,
  compareData,
  viewCompare,
  compareBatchVisible,
  compareBatchLoading,
  compareBatchData,
  viewCompareBatch,
} = compareApi

/** 组合分析提交入口：转发给队列 composable（对象格式请求体 + 任务轮询） */
function submitMultiAnalyze(params: MultiAnalyzeParams) {
  queueApi.triggerBatchAnalyze(params).then(() => {
    // 任务创建后刷新历史与筛选选项（组合分析不合并标签、不删图，结果在分析历史中查看）
    historyApi.loadHistory()
    void historyApi.refreshFilterOptions(true)
    // 新任务立即出现在「组合分析结果」卡片（运行中态：完成后才可查看对比）
    taskResultsRefreshKey.value += 1
  })
}

/**
 * 应用/回滚任务成功完成后的联动刷新：
 * - 应用会改写素材 AI 标签，队列统计与任务列表可能变化；历史日志本身不变，只刷筛选下拉；
 * - 回滚同样刷新队列/任务列表（任务中心可继续观察回滚任务记录）。
 */
function onAnalysisReviewChanged() {
  queueApi.loadQueue()
  void queueApi.loadAnalysisTasks()
  void historyApi.refreshFilterOptions(true)
}

/** 历史「刷新」：重拉列表，并刷新模型/提示词筛选项（新完成的分析可能带新模型/提示词版本） */
function refreshHistory() {
  historyApi.loadHistory()
  void historyApi.refreshFilterOptions(true)
}

/** 批量对比勾选的记录（需同一素材，历史卡片内已校验） */
function compareSelected() {
  viewCompareBatch([...selectedHistoryIds.value])
}

/** 大图灯箱：点击历史缩略图打开，居中全屏动态浏览（缩放/拖动/Esc 关闭） */
const lightboxVisible = ref(false)
const lightboxImage = ref('')

function openLightbox(imagePath: string) {
  lightboxImage.value = imagePath
  lightboxVisible.value = true
}

onMounted(() => {
  queueApi.loadQueue()
  historyApi.loadHistory()
  historyApi.loadModelNames()
  historyApi.loadPromptVersions()
  historyApi.loadPromptNames()
  queueApi.startPolling()
  queueApi.resumeBatchAnalyzeTask()
})

onUnmounted(() => {
  queueApi.stopPolling()
  queueApi.stopBatchPolling()
  historyApi.abortHistoryRequest()
})
</script>

<template>
  <div>
    <!-- 统计卡片 -->
    <AnalysisStatsCard :queue-stats="queueStats" />

    <!-- 进度条 / 分析任务列表（含暂停/进行中） / 活动分析 / 排队素材 -->
    <AnalysisQueueOverview
      :queue-stats="queueStats"
      :batch-analyzing="batchAnalyzing"
      :analysis-tasks="analysisTasks"
      :active-analyses="activeAnalyses"
      :pending-queue="pendingQueue"
      :queue-paused="queuePaused"
      :pending-task-ids="pendingTaskIds"
      @analyze-all="triggerBatchAnalyze"
      @analyze-count="(count: number) => triggerBatchAnalyze(undefined, count)"
      @pause-task="(t: TaskInfo) => pauseTaskById(t.id)"
      @resume-task="(t: TaskInfo) => resumeTaskById(t.id)"
      @cancel-task="(t: TaskInfo) => cancelTaskById(t.id)"
      @toggle-pause="togglePauseQueue"
      @cancel-queue-item="cancelQueueItem"
    />

    <!-- 多模型 × 多提示词组合分析 -->
    <MultiModelAnalyzeCard :submitting="batchAnalyzing" @submit="submitMultiAnalyze" />

    <!-- 组合分析结果：最近任务列表 + 对比/推荐/应用/回滚弹窗 -->
    <AnalysisTaskResultsCard
      :refresh-key="taskResultsRefreshKey"
      @changed="onAnalysisReviewChanged"
    />

    <!-- 分析历史 -->
    <AnalysisHistoryCard
      v-model:history-filter="historyFilter"
      v-model:history-model-filter="historyModelFilter"
      v-model:history-prompt-filter="historyPromptFilter"
      v-model:history-prompt-name-filter="historyPromptNameFilter"
      v-model:history-search-id="historySearchId"
      :history="history"
      :history-total="historyTotal"
      :history-page="historyPage"
      :history-page-size="historyPageSize"
      :history-start-date="historyStartDate"
      :history-end-date="historyEndDate"
      :history-sort-by="historySortBy"
      :history-loading="historyLoading"
      :selected-history-ids="selectedHistoryIds"
      :history-model-names="historyModelNames"
      :history-prompt-versions="historyPromptVersions"
      :history-prompt-names="historyPromptNames"
      :clearing-failed="clearingFailed"
      :retrying-all="retryingAll"
      :queue-failed-count="queueStats.failed"
      @filter-history="filterHistory"
      @filter-by-model="filterByModel"
      @filter-by-prompt="filterByPrompt"
      @filter-by-prompt-name="filterByPromptName"
      @search-by-id="searchById"
      @filter-by-date="filterByDate"
      @sort-by-time="sortByTime"
      @export-csv="exportHistoryCsv"
      @toggle-select="toggleSelectHistory"
      @select-all="selectAllHistory"
      @clear-selection="selectedHistoryIds = new Set()"
      @batch-delete="batchDeleteHistory"
      @batch-retry="batchRetryHistory"
      @compare-batch="compareSelected"
      @apply-log="applyLogToMaterial"
      @view-detail="viewDetail"
      @view-compare="viewCompare"
      @preview-image="openLightbox"
      @retry-analysis="retryAnalysis"
      @delete-log="deleteLog"
      @delete-inspiration="deleteInspirationFromHistory"
      @update-page="onHistoryPageChange"
      @retry-all-failed="retryAllFailed"
      @delete-all-failed="deleteAllFailed"
      @refresh="refreshHistory"
    />

    <!-- 分析详情弹窗 -->
    <AnalysisDetailModal
      v-model:visible="detailVisible"
      :loading="detailLoading"
      :detail="currentDetail"
    />

    <!-- 分析结果对比弹窗（按素材全量） -->
    <AnalysisCompareModal
      v-model:visible="compareVisible"
      :loading="compareLoading"
      :data="compareData"
    />

    <!-- 分析记录批量对比弹窗（按勾选记录） -->
    <AnalysisCompareBatchModal
      v-model:visible="compareBatchVisible"
      :loading="compareBatchLoading"
      :data="compareBatchData"
    />

    <!-- 大图灯箱：点击历史缩略图全屏浏览（组件发出 close 事件，需显式监听关闭） -->
    <ImageLightbox
      :show="lightboxVisible"
      :image-path="lightboxImage"
      @close="lightboxVisible = false"
    />
  </div>
</template>
