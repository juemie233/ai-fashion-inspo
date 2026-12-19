<script setup lang="ts">
/** 小红书 Spider_XHS 采集历史：列出任务队列里 spider_xhs_fetch 的任务，
 * 每行可展开本批结果审查面板（质量审查 → 提交 AI 标签分析）。
 */

import { onMounted, onUnmounted, ref } from 'vue'
import TaskHistoryCard from '@/components/scraper/TaskHistoryCard.vue'
import SpiderXhsResultsPanel from '@/components/scraper/SpiderXhsResultsPanel.vue'
import type { UnifiedTask } from '@/types/task'
import { useSpiderXhsTaskHistory } from '@/composables/useSpiderXhsTaskHistory'

const {
  tasks,
  loading,
  total,
  page,
  pageSize,
  hasActive,
  resultTaskIds,
  loadTasks,
  onPageChange,
  startPoll,
  stopPoll,
  cancelTask,
  deleteTask,
  pauseTask,
  resumeTask,
} = useSpiderXhsTaskHistory()

const resultsTaskId = ref<number | null>(null)

function canViewResults(task: UnifiedTask): boolean {
  return resultTaskIds.value.has(task.id)
}

function openResults(task: UnifiedTask) {
  resultsTaskId.value = task.id
}

defineExpose({ reload: () => loadTasks() })

onMounted(() => {
  void loadTasks()
  startPoll()
})
onUnmounted(stopPoll)
</script>

<template>
  <TaskHistoryCard
    title="小红书采集历史（Spider_XHS）"
    :tasks="tasks"
    :loading="loading"
    :total="total"
    :page="page"
    :page-size="pageSize"
    :has-active="hasActive"
    empty-text="暂无 Spider_XHS 采集任务（点上方「开始采集」开始）"
    :can-view-results="canViewResults"
    @refresh="loadTasks()"
    @cancel="cancelTask"
    @delete="deleteTask"
    @pause="pauseTask"
    @resume="resumeTask"
    @results="openResults"
    @page-change="onPageChange"
  >
    <template #results>
      <SpiderXhsResultsPanel
        v-if="resultsTaskId !== null"
        :key="resultsTaskId"
        :task-id="resultsTaskId"
        @close="resultsTaskId = null"
      />
    </template>
  </TaskHistoryCard>
</template>
