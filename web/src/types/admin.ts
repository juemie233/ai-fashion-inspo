/** 素材管理后台相关类型定义。 */

/** 月度新增统计 */
export interface MonthStat {
  month: string
  count: number
}
/** 来源类型统计 */
export interface SourceStat {
  source_type: string
  count: number
}
/** 媒体类型统计 */
export interface MediaStat {
  media_type: string
  count: number
}
/** 分析状态统计 */
export interface StatusStat {
  status: string
  count: number
  label: string
}
/** 大文件条目 */
export interface LargeFile {
  id: string
  file_path: string
  source_type: string
  created_at: string | null
  size_bytes: number
  exists: boolean
}
/** 缺失文件：数据库有记录但磁盘文件不存在 */
export interface MissingFile {
  file_path: string
  inspiration_ids: string[]
}
/** 孤立文件：磁盘有文件但数据库无记录 */
export interface OrphanFile {
  file_path: string
  size_bytes: number
}
/** 深度校验：磁盘文件实际字节数与数据库 file_size 不一致 */
export interface SizeMismatchFile {
  file_path: string
  expected_bytes: number
  actual_bytes: number
  inspiration_ids: string[]
}
/** 深度校验：文件 SHA-256 与数据库 content_hash 不一致（内容损坏/被改写） */
export interface HashMismatchFile {
  file_path: string
  expected: string
  actual: string
  inspiration_ids: string[]
}
/** 重复文件组：相同哈希的多个文件 */
export interface DuplicateGroup {
  hash: string
  files: { id: string; file_path: string; size_bytes: number }[]
}
/** 去重结果 */
export interface DedupResult {
  groups_processed: number
  files_deleted: number
  freed_bytes: number
}

/** 文本向量公式版本信息（build_inspiration_text 公式升级后提示重建） */
export interface TextVectorVersion {
  current: number
  stored: number | null
  stale: boolean
}

/** 向量化状态统计（管理页「向量管理」展示） */
export interface VectorStats {
  total_inspirations: number
  image_vectors: number
  text_vectors: number
  missing: number
  lancedb_available: boolean
  text_vector_version: TextVectorVersion
  image_vector_version: TextVectorVersion
}

/** 管理后台统计概览 */
export interface Stats {
  total_count: number
  /** 其中 AI 生成（source_type=generated）的条数 */
  generated_count?: number
  total_size_bytes: number
  thumbnail_size_bytes: number
  images_size_bytes: number
  untagged_count: number
  analysis_failed_count: number
  favorite_count: number
  total_tags: number
  tombstone_count: number
  by_source_type: SourceStat[]
  by_media_type: MediaStat[]
  by_analysis_status: StatusStat[]
  by_month: MonthStat[]
}

/** 后台任务（批量删除/去重）—— 数据库驱动任务队列 */
export interface AdminTask {
  id: number
  type: string
  status: string
  progress: number
  total: number
  done: number
  result: {
    label?: string
    deleted_count?: number
    freed_bytes?: number
    groups_processed?: number
    files_deleted?: number
  } | null
  error: string | null
}

/** 单个服务的健康状态（服务守护与监控） */
export interface ServiceHealthItem {
  status: 'ok' | 'down' | 'unhealthy' | 'starting'
  pid: number | null
  latency_ms?: number | null
  count?: number
  workers?: string[]
  last_heartbeat_at?: string | null
  detail?: string
}

/** 各服务 + 资源 + 告警的健康状态汇总 */
export interface ServiceHealth {
  services: {
    backend: ServiceHealthItem
    frontend: ServiceHealthItem
    worker: ServiceHealthItem
  }
  resources: {
    disk: {
      path: string
      total_bytes: number
      used_bytes: number
      free_bytes: number
      used_percent: number
    }
    memory: {
      used_percent: number
      total_bytes: number
      available_bytes: number
    } | null
    logs: {
      dir: string
      total_bytes: number
      files: { name: string; size_bytes: number }[]
    }
  }
  alerts: string[]
  checked_at: string
}
