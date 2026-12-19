/** 抖音「一键获取素材」（f2_import）任务历史：只取任务队列里该类型的历史。
 *
 * 为什么单独一份：采集管理页要把「抖音（f2 增量下载）」与下方「CDP 采集」的历史
 * 分开看——任务中心那份是聚合视图（队列任务 + 采集任务混排，见 useTaskCenter）。
 *
 * 数据来源：GET /tasks?type=f2_import（服务端按类型过滤 + 分页）。操作与任务中心
 * 共用 useTaskActions，行为与文案完全一致。
 */

import { TASK_HISTORY_PAGE_SIZE, useTaskTypeHistory } from '@/composables/useTaskTypeHistory'
import type { QueueTask } from '@/utils/taskPresentation'

/** 每页条数（服务端分页） */
export const F2_HISTORY_PAGE_SIZE = TASK_HISTORY_PAGE_SIZE

/** 该任务是否有可浏览的批次结果：入库阶段落盘了批次清单且确实入了素材 */
function hasBatchResults(task: QueueTask): boolean {
  const summary = task.result?.import
  if (!summary || typeof summary !== 'object') return false
  const { batch_file: batchFile, imported } = summary as {
    batch_file?: unknown
    imported?: unknown
  }
  return Boolean(batchFile) && Number(imported ?? 0) > 0
}

export function useF2TaskHistory() {
  return useTaskTypeHistory({
    taskType: 'f2_import',
    errorMessage: '加载抖音采集历史失败',
    hasResults: hasBatchResults,
  })
}
