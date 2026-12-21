/** AI 标签分析面板共享类型定义。 */

/** 分析队列统计 */
export interface QueueStats {
  total: number
  analyzed: number
  unanalyzed: number
  failed: number
}

/** 正在进行的分析任务集合 */
export interface ActiveAnalysis {
  active_analyses: Record<string, string>
  count: number
}

/** 数据库驱动批量分析任务 */
export interface TaskInfo {
  id: number
  type: string
  status: string
  progress: number
  total: number
  done: number
  /** 完整结果（终态走 GET /tasks/{id}/result 补拉；列表/轮询只给 result_summary） */
  result: {
    success_count?: number
    failed_count?: number
    auto_deleted?: number
    unavailable?: number
    [key: string]: unknown
  } | null
  error: string | null
  retry_count: number
  max_retries: number
  next_retry_at: string | null
  created_at: string
  updated_at: string
  /** 认领执行器标识：paused 且非空表示执行器仍在暂停收尾（恢复/删除会 409） */
  claimed_by?: string | null
}

/** 排队中素材 */
export interface QueueItem {
  inspiration_id: string
  thumbnail_path: string | null
  file_path: string | null
  status: string
}

/** 分析历史记录 */
export interface HistoryItem {
  id: number
  inspiration_id: string
  model_name: string
  prompt_version?: string | null
  prompt_id?: number | null
  prompt_name?: string | null
  log_type?: string
  thumbnail_path: string | null
  file_path: string | null
  processing_time_ms: number | null
  error: string | null
  status: string
  created_at: string
  tags: Array<{ name: string; category: string }>
}

/** 组合分析可选提示词项（id=0 表示当前模型提示词，>0 为全局提示词库稳定模板 id） */
export interface PromptOption {
  id: number
  label: string
  source: 'current' | 'template'
  name?: string
  note?: string
  content_hash?: string
  saved_at?: string | null
  length?: number | null
  updated_at?: string | null
}

/** 多模型 × 多提示词组合分析的提交参数 */
export interface MultiAnalyzeParams {
  /** 视觉模型名列表（多选） */
  models: string[]
  /** 提示词模板 ID 列表（0 = 当前模型提示词，>0 = 全局提示词库模板 ID） */
  promptIds: number[]
  /** 是否把标签合并到素材；组合分析始终为 false（后端拒绝 apply_tags=true） */
  applyTags: boolean
}

/** 详情弹窗标签 */
export interface TagDetail {
  name: string
  category: string
  confidence: number
}

/** 分析详情 */
export interface AnalysisDetail {
  id: number
  inspiration_id: string
  model_name: string
  raw_response: string | null
  parsed_response: Record<string, any> | null
  processing_time_ms: number | null
  error: string | null
  status: string
  created_at: string | null
  thumbnail_path: string | null
  file_path: string | null
  tags: TagDetail[]
  /** 该日志结构化快照（旧日志可能为空） */
  structured_tags?: TagDetail[]
  /** 该次分析实际提取的标签（快照优先，旧日志由后端从 raw_response 恢复） */
  extracted_tags?: TagDetail[]
  /** 素材类型（image / video）；旧响应可能没有 */
  media_type?: string | null
  /** 视频帧级分析快照（仅视频多帧分析日志；旧日志/图片为 null） */
  frame_details?: VideoFrameSnapshot | null
}

/** 分析结果对比数据 */
export interface CompareData {
  inspiration_id: string
  thumbnail_path: string | null
  file_path: string | null
  analyses: Array<{
    id: number
    model_name: string
    prompt_version?: string | null
    prompt_id?: number | null
    prompt_name?: string | null
    /** 该次分析实际使用的提示词原文；旧日志/版本已清理时为 null */
    prompt_text?: string | null
    apply_tags?: boolean
    model_version?: string | null
    processing_time_ms: number | null
    error: string | null
    status: string
    created_at: string | null
    parsed_response: Record<string, any> | null
    /** 该次分析提取到的标签名（结构化快照优先） */
    structured_tags?: string[]
    tags_count: Record<string, number>
  }>
  analyses_count: number
  tag_diff: { added: string[]; removed: string[]; common: string[] } | null
  time_comparison: Array<{
    analysis_id: number
    model_name: string
    processing_time_ms: number | null
    created_at: string | null
  }>
}

/** 批量对比（POST /ai/compare-batch）中的单条记录 */
export interface CompareBatchRecord {
  id: number
  inspiration_id: string
  model_name: string
  prompt_version: string | null
  prompt_id?: number | null
  prompt_name?: string | null
  /** 该次分析实际使用的提示词原文；旧日志/版本已清理时为 null */
  prompt_text?: string | null
  processing_time_ms: number | null
  error: string | null
  status: string
  created_at: string | null
  tags: Array<{ name: string; category: string; confidence: number }>
}

/** 批量对比数据（勾选同一素材多条记录并排对比） */
export interface CompareBatchData {
  inspiration_id: string
  thumbnail_path: string | null
  file_path: string | null
  analyses: CompareBatchRecord[]
  analyses_count: number
  tag_diff: {
    common: string[]
    differing: Array<{ name: string; log_ids: number[] }>
    common_analysis_ids: number[]
  } | null
  time_comparison: Array<{
    analysis_id: number
    model_name: string
    prompt_version: string | null
    processing_time_ms: number | null
    created_at: string | null
  }>
}

/** 视频帧级分析里单个标签（名称/类别/置信度） */
interface VideoFrameTag {
  name: string
  category: string
  confidence: number
}

/** 视频帧级分析的一帧（时间戳/成败/提取标签） */
export interface VideoFrameDetail {
  frame_index: number
  frame_path: string | null
  frame_name: string | null
  timestamp_seconds: number | null
  success: boolean
  error: string | null
  tags: VideoFrameTag[]
}

/** 视频帧级分析快照（来自 AI 分析日志 frame_details） */
interface VideoFrameSnapshot {
  version: number
  duration_seconds: number | null
  frames: VideoFrameDetail[]
}
