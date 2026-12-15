/** 任务中心统一任务类型：归一化任务队列(TaskQueue)与采集任务(ScraperTask)两类来源。 */

/** WebSocket 任务事件（后端 services/task_events.py 广播，契约只增不改） */
export interface TaskEventPayload {
  /** 生命周期阶段：running=开始执行，progress=进度更新，success/failed/cancelled=终态 */
  event: 'running' | 'progress' | 'success' | 'failed' | 'cancelled'
  task_id: number
  task_type: string
  status: string
  progress?: number
  done?: number
  total?: number
  error?: string | null
}

/** 任务是否处于终态（与后端任务状态机一致） */
export function isTaskTerminalStatus(status: string): boolean {
  return status === 'success' || status === 'failed' || status === 'cancelled'
}

/** 任务来源：queue=任务队列，scraper=采集任务 */
export type TaskSource = 'queue' | 'scraper'

/** 一次任务执行尝试的台账（后端 GET /api/tasks/{id}/runs，对应 task_run_logs 表） */
export interface TaskRunOut {
  id: number
  task_id: number
  task_type: string
  /** 第几次执行：0=首次，1=第一次重试，…… */
  attempt: number
  /** 带时区后缀的 ISO 时间（后端 format_utc 输出，前端 new Date 转本地） */
  started_at: string
  finished_at: string | null
  item_count: number
  total_count: number
  /** running/success/retry/failed */
  status: string
  gpu_model: string | null
  error: string | null
}

/** 后端任务类型/动作契约（GET /api/tasks/types） */
export interface TaskTypeContract {
  statuses: string[]
  types: string[]
  cancelable: string[]
  pausable: string[]
  gpu_exclusive: string[]
}

/** 任务完整结果（GET /api/tasks/{id}/result）：列表/详情只给摘要，大结果按需拉取 */
export interface TaskResultResponse {
  id: number
  result: Record<string, unknown> | null
}

/** 统一任务列表原始条目：保留后端任务队列 / 采集任务的原始字段，并带 source 区分来源 */
export interface UnifiedTaskItem extends Record<string, unknown> {
  source?: TaskSource
}

/** 统一任务列表响应（GET /api/tasks/unified，服务端分页/筛选） */
export interface UnifiedTasksResponse {
  items: UnifiedTaskItem[]
  total: number
  page: number
  size: number
  has_active: boolean
  has_failed_scraper: boolean
}

/** 统一任务视图模型（前端聚合两类后端任务后归一化得到） */
export interface UnifiedTask {
  id: number
  /** 来源：queue=任务队列，scraper=采集任务 */
  source: TaskSource
  /** 归一化后的任务类型（采集任务统一为 scraper） */
  type: string
  /** 采集平台（仅采集任务有值，如 xiaohongshu/douyin） */
  platform: string
  /** 归一化后的状态（采集任务的 completed → success） */
  status: string
  /** 进度 0~100；采集任务无精确进度，取 -1 表示未知 */
  progress: number
  /** 批处理总数（采集任务对应 items_found） */
  total: number
  /** 已完成数（采集任务对应 items_added） */
  done: number
  /** 预测目标数量：队列任务=批处理总数，采集任务=配置的 max_count */
  target: number
  /** 开始时间：采集任务为 started_at；队列任务为 null（预测时回退 created_at） */
  started_at: string | null
  /** 中文标题，如「批量 AI 分析」「小红书采集」 */
  title: string
  /** 摘要信息（如采集关键词、错误摘要） */
  detail: string
  error: string | null
  created_at: string
  finished_at: string | null
  /** 认领执行器标识：paused 且非空表示执行器仍在暂停收尾，此时恢复/删除会被后端 409 拒绝 */
  claimed_by?: string | null
  /**
   * 应用/回滚共用任务（apply_analysis）的模式：apply=应用分析结果，rollback=回滚分析结果。
   *
   * 仅 `type === 'apply_analysis'` 有值；用于任务列表标题/取消确认文案等展示。
   */
  applyMode?: 'apply' | 'rollback'
}
