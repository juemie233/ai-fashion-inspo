/** 任务运行台账（后端 GET /api/tasks/{id}/runs）：每次执行尝试一行。 */

import apiClient from './client'
import type {
  TaskResultResponse,
  TaskRunOut,
  TaskTypeContract,
  UnifiedTasksResponse,
} from '@/types/task'

/** 统一任务列表查询参数（服务端分页/筛选） */
interface UnifiedTasksParams {
  page: number
  size: number
  status?: string
  type?: string
}

/**
 * 拉取任务完整 result（GET /api/tasks/{id}/result）。
 *
 * 列表与详情接口只返回裁剪后的 result_summary；终态结算需要完整结果
 * （success_count/failed_count、stage_state 等），必须显式走本接口。
 * 响应格式异常（缺 id / 非对象）按失败抛出，由调用方降级到摘要结果。
 */
export async function fetchTaskResult(taskId: number): Promise<TaskResultResponse> {
  const { data } = await apiClient.get<TaskResultResponse>(`/tasks/${taskId}/result`)
  if (!data || typeof data !== 'object' || typeof data.id !== 'number') {
    throw new Error('任务结果响应格式异常')
  }
  return { id: data.id, result: data.result ?? null }
}

/**
 * 拉取统一任务列表（GET /api/tasks/unified，服务端分页/筛选）。
 *
 * 后端同时返回队列任务（source=queue）与采集任务（source=scraper），并给出
 * 服务端 total、has_active、has_failed_scraper——前端不再并发拉两个 200 条列表做客户端分页。
 */
export async function fetchUnifiedTasks(params: UnifiedTasksParams): Promise<UnifiedTasksResponse> {
  const { data } = await apiClient.get<UnifiedTasksResponse>('/tasks/unified', { params })
  return {
    items: Array.isArray(data?.items) ? data.items : [],
    total: Number(data?.total) || 0,
    page: Number(data?.page) || params.page,
    size: Number(data?.size) || params.size,
    has_active: data?.has_active === true,
    has_failed_scraper: data?.has_failed_scraper === true,
  }
}

/**
 * 拉取某任务的运行台账（升序，最多 200 条）。
 *
 * 台账由 worker 写 ``task_run_logs``：谁在什么时间跑了多久、处理多少、用的哪张卡。
 * 任务被删除/重试都不会丢记录，因此这里以任务 id 过滤，不要求任务仍在队列里。
 */
export async function fetchTaskRuns(taskId: number): Promise<TaskRunOut[]> {
  const { data } = await apiClient.get<TaskRunOut[]>(`/tasks/${taskId}/runs`)
  return Array.isArray(data) ? data : []
}

/** 拉取任务类型/动作契约（启动时同步一次，失败回退前端内置默认清单）。 */
export async function fetchTaskTypes(): Promise<TaskTypeContract> {
  const { data } = await apiClient.get<TaskTypeContract>('/tasks/types')
  return data
}
