/** 视频关键帧 API 客户端（详情页关键帧缩略图 + 帧级分析标签展示）。 */

import apiClient from './client'

/** 单帧主色/标签快照（来自分析日志 frame_details） */
interface KeyframeTag {
  name: string
  category: string
  confidence: number
}

/** 关键帧条带中的一帧详情（时间戳 / 是否参与 AI 分析 / 对应标签） */
export interface KeyframeItem {
  name: string
  url: string
  /** 视频时间点（秒）；旧缓存无元数据时为 null */
  timestamp_seconds: number | null
  /** 是否实际参与最近一次已应用 AI 分析 */
  in_analysis: boolean
  analysis_frame_index: number | null
  analysis_status: 'success' | 'failed' | null
  tags: KeyframeTag[]
  error?: string | null
}

/** 最近一次已应用视频分析的摘要信息 */
export interface KeyframeAnalysisInfo {
  log_id: number
  model_name: string
  created_at: string | null
  duration_seconds: number | null
  frame_count: number
  success_count: number
  failed_count: number
}

/** 关键帧列表响应（非视频素材 frames 恒为空数组；items/analysis 为向后兼容的新增字段） */
export interface KeyframesOut {
  inspiration_id: string
  media_type: string
  count: number
  /** 帧图片 URL 列表（/api/files/keyframes/{id}/frame_001.jpg，按时间序） */
  frames: string[]
  /** 视频时长（秒）；未知为 null */
  duration_seconds?: number | null
  /** 帧级详情：时间戳、参与分析标记、标签 */
  items?: KeyframeItem[]
  /** 最近一次已应用视频分析摘要；无分析记录时为 null */
  analysis?: KeyframeAnalysisInfo | null
}

/** 获取素材关键帧详情（视频素材首次访问时后端懒提取，可能稍慢） */
export async function fetchKeyframes(inspirationId: string): Promise<KeyframesOut> {
  const { data } = await apiClient.get<KeyframesOut>(`/files/keyframes/${inspirationId}`)
  return data
}
