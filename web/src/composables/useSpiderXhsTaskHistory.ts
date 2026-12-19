/** 小红书 Spider_XHS 采集历史（task_queue 里 spider_xhs_fetch 的任务）。
 *
 * 与抖音 f2 采集历史共用 `useTaskTypeHistory`：分页、轮询、WS 刷新与任务操作一致；
 * 仅任务类型和「有结果可查看」判定不同。
 */

import { useTaskTypeHistory } from '@/composables/useTaskTypeHistory'
import type { QueueTask } from '@/utils/taskPresentation'

function hasBatchResults(task: QueueTask): boolean {
  if (task.result?.batch_file) return true
  return Number(task.result?.imported ?? 0) > 0
}

export function useSpiderXhsTaskHistory() {
  return useTaskTypeHistory({
    taskType: 'spider_xhs_fetch',
    errorMessage: '加载小红书 Spider_XHS 采集历史失败',
    hasResults: hasBatchResults,
  })
}
