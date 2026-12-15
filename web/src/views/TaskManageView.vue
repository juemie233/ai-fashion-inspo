<script setup lang="ts">
/** 任务管理页：聚合任务队列与采集任务，统一查看与操作。 */

import { onMounted, onUnmounted, ref } from 'vue'
import { TASK_CENTER_PAGE_SIZE, useTaskCenter } from '@/composables/useTaskCenter'
import { TASK_TYPE_LABELS } from '@/utils/taskLabel'
import { isTaskTerminalStatus, type UnifiedTask } from '@/types/task'
import BackupStatusCard from '@/components/task/BackupStatusCard.vue'
import TaskList from '@/components/task/TaskList.vue'
import AnalysisTaskCompareModal from '@/components/model/AnalysisTaskCompareModal.vue'

const {
  loading,
  statusFilter,
  typeFilter,
  page,
  retrying,
  total,
  pageItems,
  hasActive,
  hasFailedScraper,
  loadTasks,
  onFilterChange,
  cancelTask,
  deleteTask,
  pauseTask,
  resumeTask,
  retryFailedScraper,
  startPoll,
  stopPoll,
} = useTaskCenter()

// 类型筛选选项从映射表派生：与 TASK_TYPE_LABELS 单一来源，避免漏配新类型
const typeOptions = [
  { label: '全部类型', value: '' },
  ...Object.entries(TASK_TYPE_LABELS).map(([value, label]) => ({ label, value })),
]

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '排队中', value: 'pending' },
  { label: '运行中', value: 'running' },
  { label: '已暂停', value: 'paused' },
  { label: '已完成', value: 'success' },
  { label: '失败', value: 'failed' },
  { label: '已取消', value: 'cancelled' },
]

/** 组合分析对比入口：仅队列来源的 multi_analyze 终态任务（success/failed/cancelled 均可，
 *  failed/cancelled 可能无日志，由弹窗给出中文提示） */
function canCompareAnalysis(t: UnifiedTask): boolean {
  return t.source === 'queue' && t.type === 'multi_analyze' && isTaskTerminalStatus(t.status)
}

/** 对比/推荐弹窗：任务中心与「标签分析」面板共用 AnalysisTaskCompareModal */
const compareVisible = ref(false)
const compareTaskId = ref<number | null>(null)

function onCompareAnalysis(t: UnifiedTask): void {
  compareTaskId.value = t.id
  compareVisible.value = true
}

/** 应用/回滚任务成功后刷新任务列表（新任务记录与状态由服务端返回） */
function onReviewChanged(): void {
  void loadTasks()
}

onMounted(() => {
  loadTasks()
  startPoll()
})

onUnmounted(stopPoll)
</script>

<template>
  <div class="task-page">
    <h2 class="page-title">任务管理</h2>
    <p class="subtitle">查看后台处理与采集任务的状态、进度与结果</p>

    <div class="toolbar">
      <a-space>
        <a-select
          v-model="typeFilter"
          :options="typeOptions"
          style="width: 140px"
          @change="onFilterChange"
        />
        <a-select
          v-model="statusFilter"
          :options="statusOptions"
          style="width: 120px"
          @change="onFilterChange"
        />
        <a-button @click="loadTasks">刷新</a-button>
        <a-button v-if="hasFailedScraper" :loading="retrying" @click="retryFailedScraper">
          重试失败采集任务
        </a-button>
      </a-space>
      <span class="summary">共 {{ total }} 条{{ hasActive ? '（有任务运行中）' : '' }}</span>
    </div>

    <backup-status-card />

    <task-list
      :tasks="pageItems"
      :loading="loading"
      :can-compare-analysis="canCompareAnalysis"
      @cancel="cancelTask"
      @delete="deleteTask"
      @pause="pauseTask"
      @resume="resumeTask"
      @compare-analysis="onCompareAnalysis"
    />

    <a-pagination
      v-model:current="page"
      :total="total"
      :page-size="TASK_CENTER_PAGE_SIZE"
      style="margin-top: 16px; justify-content: flex-end"
    />

    <!-- 组合分析结果对比 / 推荐 / 应用 / 回滚弹窗 -->
    <AnalysisTaskCompareModal
      v-model:visible="compareVisible"
      :task-id="compareTaskId"
      @applied="onReviewChanged"
      @rolled-back="onReviewChanged"
    />
  </div>
</template>

<style scoped>
.task-page {
  max-width: 1100px;
  margin: 0 auto;
}
.subtitle {
  color: var(--ink-3);
  margin-bottom: 20px;
}
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 16px;
}
.summary {
  color: var(--ink-3);
  font-size: 13px;
}

.task-page {
  max-width: 1400px;
  padding-bottom: 32px;
}

.subtitle {
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.8;
  margin: 0 0 20px;
  max-width: 52em;
}

/* 任务页：筛选行允许换行；宽表在纸面内横向滚动而不是撑破内容区 */
.toolbar {
  flex-wrap: wrap;
  row-gap: 8px;
}

.task-page :deep(.arco-descriptions) {
  overflow-x: auto;
}
</style>
