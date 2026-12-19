/** 采集模块共享类型定义。 */

/** Spider_XHS 外部采集桥接的采集模式 */
export type SpiderXhsMode = 'note' | 'search' | 'user' | 'likes' | 'collects' | 'comments'

/** Spider_XHS 外部运行环境状态（GET /api/spider-xhs/status） */
export interface SpiderXhsStatus {
  available: boolean
  dir: string
  dir_ok: boolean
  python: string | null
  python_ok: boolean
  bridge_script: string
  bridge_script_ok: boolean
  cookie_ok: boolean
  node_ok: boolean
  node?: string | null
  warnings: string[]
  reasons: string[]
}

/** Spider_XHS 采集任务创建响应（POST /api/spider-xhs/fetch） */
export interface SpiderXhsFetchResponse {
  task_id: number
  status: string
  message: string
}

/** Spider_XHS 采集结果条目（GET /api/spider-xhs/tasks/{id}/results） */
export interface SpiderXhsResultItem {
  id: string
  state: 'pending' | 'approved' | 'rejected' | 'trash' | 'gone'
  quality_status: string | null
  media_type: string
  caption: string
  author: string
  file_path: string | null
  thumbnail_path: string | null
  is_favorite: boolean
  trash_reason: string | null
  source_url: string | null
  created_at: string
}

/** Spider_XHS 批次质量状态计数 */
export interface SpiderXhsResultCounts {
  total: number
  live: number
  trash: number
  gone: number
  pending: number
  approved: number
  rejected: number
}

/** Spider_XHS 采集任务摘要 */
export interface SpiderXhsResultTaskBrief {
  id: number
  status: string
  created_at: string
  updated_at: string
  error: string | null
  mode: string
  notes_found: number
  total_media: number
  imported: number
  failed: number
}

export interface SpiderXhsTaskResultsResponse {
  task: SpiderXhsResultTaskBrief
  batch_id: string
  items: SpiderXhsResultItem[]
  total: number
  page: number
  size: number
  counts: SpiderXhsResultCounts
  authors: { name: string; count: number }[]
  has_batch: boolean
}

export interface SpiderXhsTaskActionResult {
  task_id: number
  count: number
  message: string
  skipped_not_approved?: number
  skipped_inflight?: number
}

/** 采集任务 */
export interface ScraperTask {
  id: number
  platform: string
  status: string
  config: string | null
  items_found: number
  items_added: number
  error?: string | null
  diagnostics?: string | null
  started_at?: string | null
  finished_at?: string | null
  created_at: string
}

/** 单次搜索漏斗明细 */
export interface FunnelSearch {
  keyword: string
  sort_type: string
  cards_total?: number
  cards_with_img?: number
  cards_without_img?: number
  skipped_small?: number
  skipped_icon?: number
  urls_extracted?: number
  notes_opened?: number
  detail_ok?: number
  detail_failed?: number
  cover_fallback?: number
  batch_added?: number
  batch_skipped_existing?: number
  batch_skipped_content_dup?: number
  batch_skipped_http?: number
  batch_skipped_network?: number
  error?: string
}

/** 任务漏斗诊断数据 */
export interface FunnelDiagnostics {
  per_search: FunnelSearch[]
  summary: {
    total_found: number
    skipped_url_seen: number
    skipped_content_dup: number
    skipped_http_error: number
    skipped_network_error: number
    total_added: number
  }
}

/** 可用的采集源 */
export interface ScraperSource {
  platform: string
  name: string
  status: string
  features: string[]
  note: string
}

/** Cookie 真实登录态校验结果（探测平台登录态接口得出） */
export interface CookieVerify {
  state: 'valid' | 'invalid' | 'unknown' | 'no_file'
  detail: string
  checked_at: string
  probe_url: string
}

/** 平台 Cookie 状态 */
export interface CookieStatus {
  platform: string
  exists: boolean
  age_hours: number
  valid: boolean
  hint: string
  /** 最近一次真实校验结果；缺省/null 表示从未校验 */
  verify?: CookieVerify | null
}

/** 采集专用 Chrome 连接状态 */
export interface ChromeStatus {
  state: 'running' | 'not_started' | 'port_conflict' | 'starting'
  detail: string
  pid: number | null
}

/** 定时采集计划 */
export interface ScraperSchedule {
  id: number
  platform: string
  keywords: string[]
  max_count: number
  sort_mode: string | null
  enabled: boolean
  interval_minutes: number
  next_run_at: string | null
  last_run_at: string | null
  last_task_id: number | null
  run_count: number
  created_at: string
}

/** f2 按博主独立排期（后端 GET /api/scraper/f2-schedules）。 */
export interface F2AuthorSchedule {
  id: number
  /** 稳定身份键（f2 用户库的 sec_user_id） */
  author_sec_user_id: string
  /** 创建/运行时快照的 f2 昵称 */
  author_name: string
  enabled: boolean
  interval_minutes: number
  /** 空=继承全局 F2_FETCH_SINCE_DAYS；0=全历史 */
  since_days: number | null
  last_run_at: string | null
  /** 无历史任务时为空（表示下一次调度检查立即到期） */
  next_run_at: string | null
  last_task_id: number | null
  run_count: number
  last_error: string | null
  created_at: string
  updated_at: string
}

/** 小红书博主自动采集排期（后端 GET /api/scraper/xhs-author-schedules）。 */
export interface XhsAuthorSchedule {
  id: number
  blogger_id: number
  blogger_name: string
  platform_user_id: string | null
  profile_url: string | null
  enabled: boolean
  interval_minutes: number
  max_notes: number
  next_run_at: string | null
  last_run_at: string | null
  last_task_id: number | null
  run_count: number
  last_error: string | null
  created_at: string
  updated_at: string
}

/** 可配置小红书自动采集的小红书博主。 */
export interface XhsEligibleBlogger {
  id: number
  name: string
  platform_user_id: string | null
  profile_url: string | null
  has_schedule: boolean
  can_schedule: boolean
  xhs_followed?: boolean | null
  xhs_follow_synced_at?: string | null
}

/** 入库前预览结果（后端 `GET /api/scraper/f2-preview`，与入库共用判重链路）。 */
export interface F2PreviewResult {
  /** 扫描根目录 */
  root: string
  /** 扫描到的可识别文件总数 */
  files: number
  /** 预计要导入的文件数（判重后） */
  files_to_import: number
  /** 预计入库的作品数（一个图集算一个作品） */
  works: number
  /** 跳过明细：{ 原因: 数量 } */
  skipped: Record<string, number>
  /** 因 limit 未处理的作品数 */
  deferred_works: number
  /** 本次统计的作者范围（null = 不限） */
  authors_scope: string[] | null
  /** 扫描目录里是否有任何可识别产物 */
  has_any: boolean
  /** 哈希缓存统计（首次全量算、之后命中缓存；供排查「为什么这次慢」） */
  hash_cache?: Record<string, unknown>
}
