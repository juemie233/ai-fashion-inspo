/**
 * 组合分析结果对比、推荐、批量应用与回滚 API。
 *
 * 端点（契约见 docs/features/组合分析结果推荐与批量应用.md §5）：
 * - GET  /ai/compare/task/{task_id}
 * - GET  /ai/compare/task/{task_id}/apply-preview?combo_key=...
 * - POST /ai/compare/task/{task_id}/apply              （破坏性接口，apiClient 自动带 X-API-Key）
 * - POST /ai/compare/apply-batches/{batch_id}/rollback （同上）
 * - GET  /tasks?type=multi_analyze&size=...            （组合分析任务列表）
 *
 * 错误响应 detail 为中文，由调用方用 getApiErrorMessage 统一展示。
 */

import apiClient from '@/api/client'
import type {
  ApplyComboResponse,
  ApplyPreview,
  MultiAnalyzeTaskItem,
  RollbackBatchResponse,
  TaskComparison,
} from '@/types/analysisReview'

/** 拉取某组合分析任务的对比指标、推荐与最近应用状态 */
export async function fetchTaskComparison(taskId: number): Promise<TaskComparison> {
  const { data } = await apiClient.get<TaskComparison>(`/ai/compare/task/${taskId}`)
  return data
}

/** 拉取某组合的「应用预览」（可应用/跳过/已有 AI 标签/样例素材） */
export async function fetchApplyPreview(taskId: number, comboKey: string): Promise<ApplyPreview> {
  const { data } = await apiClient.get<ApplyPreview>(`/ai/compare/task/${taskId}/apply-preview`, {
    params: { combo_key: comboKey },
  })
  return data
}

/** 为选中的组合创建 apply_analysis 任务（应用前保存快照，支持回滚） */
export async function applyRecommendedCombo(
  taskId: number,
  comboKey: string,
): Promise<ApplyComboResponse> {
  const { data } = await apiClient.post<ApplyComboResponse>(`/ai/compare/task/${taskId}/apply`, {
    combo_key: comboKey,
  })
  return data
}

/** 为最近一次应用批次创建回滚任务（恢复应用前 AI 标签与主色，保留手动标签） */
export async function rollbackApplyBatch(batchId: number): Promise<RollbackBatchResponse> {
  const { data } = await apiClient.post<RollbackBatchResponse>(
    `/ai/compare/apply-batches/${batchId}/rollback`,
  )
  return data
}

/**
 * 拉取最近的组合分析任务（GET /tasks?type=multi_analyze&size=20）。
 *
 * 列表项的 result 是后端裁剪后的 result_summary，足够展示成功/失败摘要与组合数；
 * 响应缺 items 时按空列表兜底，避免上方卡片因契约异常整块报错。
 */
export async function fetchRecentMultiTasks(size = 20): Promise<MultiAnalyzeTaskItem[]> {
  const { data } = await apiClient.get<{ items?: MultiAnalyzeTaskItem[] }>('/tasks', {
    params: { type: 'multi_analyze', size },
  })
  return Array.isArray(data?.items) ? data.items : []
}
