/**
 * 组合分析结果对比、推荐、批量应用与回滚相关类型。
 *
 * 契约见 docs/features/组合分析结果推荐与批量应用.md §5/§6：
 * - GET  /ai/compare/task/{task_id}
 * - GET  /ai/compare/task/{task_id}/apply-preview?combo_key=...
 * - POST /ai/compare/task/{task_id}/apply
 * - POST /ai/compare/apply-batches/{batch_id}/rollback
 * - GET  /tasks?type=multi_analyze&size=20（任务列表，result 为 result_summary）
 */

/** 对比接口里的源任务摘要（task 字段；仅 multi_analyze 且已终态） */
interface CompareTaskInfo {
  id: number
  type: string
  status: string
  total: number
  done: number
  error: string | null
  created_at: string | null
  updated_at: string | null
}

/** 组合综合分的分项得分（0~100） */
interface ComboScores {
  success: number
  confidence: number
  tag_coverage: number
  consistency: number
  speed: number
}

/** 单个「模型 × 提示词」组合的原始指标、得分与推荐标记 */
export interface ComboMetrics {
  /** "{model_name}|{prompt_version}" */
  combo_key: string
  model_name: string
  prompt_label: string
  prompt_version: string
  success_count: number
  failed_count: number
  not_attempted_count: number
  /** 0~1 */
  success_rate: number
  avg_tags: number
  /** 0~1 */
  avg_confidence: number
  /** 无成功日志时为 null */
  avg_time_ms: number | null
  /** 组合间标签一致性（0~1）；无可比较对/单组合时为 null */
  consistency: number | null
  scores: ComboScores
  /** 综合分（0~100） */
  score: number
  rank: number
  recommended: boolean
}

/** 推荐结果；全组合失败/无成功日志时 recommendation 为 null（不自动推荐） */
interface ComboRecommendation {
  combo_key: string
  score: number
  reason: string
}

/** 推荐公式说明：权重 + 一致性是否可用 + 可读备注 */
interface CompareFormula {
  weights: Record<string, number>
  consistency_available: boolean
  notes: string
}

/** 最近一次应用批次（latest_apply）；从未应用过为 null */
export interface LatestApply {
  /** analysis_apply_batches.id（回滚时传给 rollback 接口） */
  id: number
  apply_task_id: number | null
  rollback_task_id: number | null
  combo_key: string
  model_name: string
  prompt_label: string
  /** pending/running/success/failed/cancelled/rolled_back（后端按任务实际状态归一） */
  status: string
  applied_count: number
  failed_count: number
  skipped_count: number
  created_at: string | null
  finished_at: string | null
  rolled_back_at: string | null
  /**
   * 是否可回滚：快照非空且未回滚且应用/回滚任务不在进行中。
   *
   * 不要求 applied_count>0：worker 可能崩溃在「快照已落库、计数尚未落库」之间，
   * 此时计数仍为 0 但快照有内容，仍应允许回滚（以快照为准）。
   */
  can_rollback: boolean
  /** 最近一次回滚任务状态（pending/running/success/failed/cancelled），无则 null */
  rollback_task_status: string | null
}

/** GET /ai/compare/task/{task_id} 响应 */
export interface TaskComparison {
  task: CompareTaskInfo
  /** 组合数 ≥2 且有成功组合，或单组合（仍推荐）；全失败为 false */
  comparable: boolean
  material_count: number
  combination_count: number
  combinations: ComboMetrics[]
  recommendation: ComboRecommendation | null
  formula: CompareFormula
  latest_apply: LatestApply | null
  /**
   * 最近的应用批次历史（最新 20 条，按 id 降序；每项字段与 latest_apply 相同）。
   *
   * 缺省（旧数据/旧后端）时前端回退为 `[latest_apply]`；用于「应用记录」列表与逐批次回滚，
   * 避免失败/无快照的新批次遮蔽旧批次的可回滚入口。
   */
  apply_batches?: LatestApply[]
  generated_at: string
}

/** 应用预览样例外层：单个素材及本次将写入的标签名 */
interface ApplyPreviewSample {
  inspiration_id: string
  thumbnail_path: string | null
  source_author: string | null
  tags: Array<{ name: string; category: string }>
}

/** GET /ai/compare/task/{task_id}/apply-preview 响应 */
export interface ApplyPreview {
  task_id: number
  combo_key: string
  model_name: string
  prompt_label: string
  material_count: number
  /** 可应用素材数（有成功日志、素材未删除；与提交应用口径一致） */
  applicable_count: number
  /** 未跑到该组合的素材数（无成功/失败记录） */
  skipped_no_log_count: number
  /** 仅有失败日志的素材数（成功日志不存在，无法应用） */
  skipped_failed_count?: number
  /** 有成功日志但素材已删除/在垃圾桶 */
  skipped_deleted_count: number
  /** 成功但 0 标签的素材数（零标签成功日志不再算可应用） */
  skipped_no_tags_count?: number
  /** 可应用素材中已有 AI 标签（source=ai_generated）的素材数 */
  existing_ai_tagged_count: number
  /** 可应用素材中现有 AI 标签关联总数（将被覆盖；手动标签不受影响） */
  existing_ai_tag_count: number
  /** 预览样例（最多 20 条） */
  sample: ApplyPreviewSample[]
}

/** POST /ai/compare/task/{task_id}/apply 响应 */
export interface ApplyComboResponse {
  batch_id: number
  task_id: number
  /** 本次可应用素材数 */
  count: number
  skipped_count: number
  message: string
}

/** POST /ai/compare/apply-batches/{batch_id}/rollback 响应 */
export interface RollbackBatchResponse {
  batch_id: number
  task_id: number
  /** 快照内可回滚的素材数 */
  count: number
  message: string
}

/** apply_analysis 任务失败明细（apply 带 log_id/inspiration_id；rollback 带 inspiration_id） */
interface ApplyAnalysisFailureItem {
  log_id?: number
  inspiration_id?: string
  error?: string
}

/**
 * apply_analysis 任务完整 result（成功终态经 GET /tasks/{id}/result 补拉）。
 *
 * apply：{ mode:'apply', batch_id, source_task_id, combo_key, model_name, prompt_label,
 *          total_requested, applied_count, failed_count, skipped_count, failed[] }
 * rollback：{ mode:'rollback', batch_id, source_apply_task_id, total_requested,
 *             restored_count, failed_count, skipped_count, failed[] }
 */
export interface ApplyAnalysisResult {
  mode?: 'apply' | 'rollback' | string
  batch_id?: number
  source_task_id?: number
  source_apply_task_id?: number
  combo_key?: string
  model_name?: string
  prompt_label?: string
  total_requested?: number
  applied_count?: number
  restored_count?: number
  failed_count?: number
  skipped_count?: number
  failed?: ApplyAnalysisFailureItem[]
}

/** GET /tasks?type=multi_analyze 列表项（TaskOut；result 为 result_summary） */
export interface MultiAnalyzeTaskItem {
  id: number
  type: string
  status: string
  progress: number
  total: number
  done: number
  /** 列表返回裁剪后的摘要；完整结果需 GET /tasks/{id}/result */
  result: Record<string, unknown> | null
  error: string | null
  created_at: string
  updated_at: string
  claimed_by?: string | null
}

/** 应用任务成功终态回调（弹窗 emit('applied') 载荷） */
export interface ApplyDoneEvent {
  /** 源 multi_analyze 任务 id */
  sourceTaskId: number
  /** 本次 apply_analysis 任务 id */
  applyTaskId: number
  /** 实际应用素材数 */
  count: number
  failedCount: number
  skippedCount: number
}

/** 回滚任务成功终态回调（弹窗 emit('rolled-back') 载荷） */
export interface RollbackDoneEvent {
  /** 源 multi_analyze 任务 id */
  sourceTaskId: number
  /** 本次 apply_analysis(mode=rollback) 任务 id */
  rollbackTaskId: number
  /** 实际恢复素材数 */
  count: number
  failedCount: number
  skippedCount: number
}
