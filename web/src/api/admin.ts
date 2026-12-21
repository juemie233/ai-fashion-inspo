/** 素材管理 / 数据维护相关 API 调用（导出、趋势、人物频次、审计、去重、备份、重置等）。 */

import apiClient from './client'
import { API_SCAN_TIMEOUT_MS } from '@/constants/api'
import { warnItems } from '@/utils/apiGuard'
import type { Stats, LargeFile, ServiceHealth, VectorStats } from '@/types/admin'

/** 每日新增趋势点 */
export interface TrendPoint {
  day: string
  count: number
}

/** 人物频次条目 */
export interface PersonFrequencyItem {
  id: number
  name: string
  person_type: string
  platform: string
  count: number
}

/** 提示词质量指标（按「提示词内容版本 × 模型」聚合） */
export interface PromptQualityItem {
  prompt_version: string | null
  /** 可读名称（提示词名称 / 系统默认提示词 / 未登记版本） */
  version_label: string
  model_name: string | null
  analyses: number
  successes: number
  success_rate: number
  /** 成功分析的平均标签数（基于结构化快照） */
  avg_tags: number
  corrections: number
  /** 每百次分析的纠错反馈数 */
  correction_rate: number
  /** 裸词率（仅请求 include_bare_rate 时返回，采样重放原始响应） */
  bare_rate?: number
  last_used_at: string | null
}

/** 提示词版本质量对比（数据洞察页；includeBareRate 会重放原始响应，较慢） */
export async function fetchPromptQuality(
  days = 30,
  includeBareRate = false,
): Promise<{
  days: number
  total_versions: number
  include_bare_rate: boolean
  items: PromptQualityItem[]
}> {
  const { data } = await apiClient.get('/ai/prompt-quality', {
    params: { days, include_bare_rate: includeBareRate },
  })
  return data
}

/** 导出全部素材为 CSV 并触发浏览器下载（走 apiClient 以携带 API Key 认证头） */
export async function exportInspirationsCsv(): Promise<void> {
  const res = await apiClient.get<Blob>('/admin/export', { responseType: 'blob' })
  const disposition = (res.headers['content-disposition'] as string) || ''
  const match = disposition.match(/filename="?([^";]+)"?/)
  const filename = match?.[1] || `inspirations_${Date.now()}.csv`
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

/** 获取近 N 天每日新增素材趋势 */
export async function fetchInspirationTrend(days = 30): Promise<TrendPoint[]> {
  const { data } = await apiClient.get<{ days: number; trend: TrendPoint[] }>('/admin/trend', {
    params: { days },
  })
  return data.trend
}

/** 获取人物 × 素材数量排行 */
export async function fetchPersonFrequency(limit = 20): Promise<PersonFrequencyItem[]> {
  const { data } = await apiClient.get<PersonFrequencyItem[]>('/admin/person-frequency', {
    params: { limit },
  })
  return data
}

/** 操作审计日志条目 */
export interface AuditLogItem {
  id: number
  action: string
  target_type: string
  count: number
  freed_bytes: number
  detail: string | null
  created_at: string | null
}

/** 获取破坏性操作审计日志（按时间倒序） */
export async function fetchAuditLogs(limit = 50): Promise<AuditLogItem[]> {
  const { data } = await apiClient.get<AuditLogItem[]>('/admin/audit-logs', {
    params: { limit },
  })
  // 校验日志条目关键字段（此前 created_at 缺时区曾致时间显示早 8 小时）
  warnItems(
    data,
    {
      id: 'number',
      action: 'string',
      count: 'number',
      freed_bytes: 'number',
      detail: 'string?',
      created_at: 'string?',
    },
    'audit-logs',
  )
  return data
}

/** 近似重复组内的单个文件 */
export interface NearDuplicateFile {
  id: string
  file_path: string
  thumbnail_path: string | null
  is_favorite: boolean
  created_at: string | null
  size_bytes: number
  score: number
  distance: number
}

/** 一组视觉近似重复的素材 */
export interface NearDuplicateGroup {
  rep_phash: string
  files: NearDuplicateFile[]
  keeper_id: string
  wasted_bytes: number
}

/** 近似重复扫描结果 */
export interface NearDuplicateResult {
  groups: NearDuplicateGroup[]
  scanned: number
  total: number
  truncated: boolean
  threshold: number
  /** 本次补算并缓存的感知哈希数（限时补算，未补完的交给后台任务） */
  backfilled: number
  /** 当前已缓存感知哈希的图片数（全库渐进完备） */
  cached_total: number
  /** 仍未缓存感知哈希的图片数（>0 时本次扫描只覆盖已缓存部分） */
  missing: number
  /** 哈希缓存是否已完整（未完整时建议先跑后台补齐任务） */
  cache_complete: boolean
  /** 算不出哈希的素材数（文件缺失/损坏，重跑也补不上） */
  unhashable: number
}

/** 扫描视觉近似重复的图片素材（phash 分组，仅返回候选）。
 *  limit=0 表示全库扫描（推荐，纯内存分组秒级返回、不漏检）；>0 为随机抽样数量。
 *  接口**只读缓存、不做补算**（请求内补一批要 30+ 秒，超过 axios 的 30 秒上限）：
 *  缺口看返回的 missing/cache_complete，补算走 startPhashBackfill 的后台任务 */
export async function fetchNearDuplicates(limit = 0, threshold = 32): Promise<NearDuplicateResult> {
  const { data } = await apiClient.post<NearDuplicateResult>(
    '/admin/near-duplicates',
    {
      limit,
      threshold,
    },
    {
      // 全库感知哈希分组 / 旧实现请求内补算都可能超过全局 30 秒
      timeout: API_SCAN_TIMEOUT_MS,
    },
  )
  return data
}

/** 启动「感知哈希缓存补齐」后台任务（扫描接口只读缓存，缺口全交给 worker）。
 *
 *  force=true 时**整库重算**（含已缓存行）：哈希来源在 10-24 从原图换成缩略图，
 *  两种来源的哈希不同口径（同图中位差 31 位），旧缓存必须重算一次才能与新的对齐；
 *  force 时即使缓存已完整也会创建任务（不再返回 400）。
 *
 *  幂等：已有进行中任务时返回该任务（reused=true）。 */
export async function startPhashBackfill(force = false): Promise<{
  task_id: number | null
  total: number
  reused: boolean
  message: string
}> {
  const { data } = await apiClient.post('/admin/phash-backfill', undefined, {
    params: force ? { force: true } : undefined,
  })
  return data
}

/** 数据备份历史条目（一次时间戳命名的备份目录） */
export interface BackupHistoryItem {
  name: string
  success: boolean
  time: string | null
}

/** 数据备份状态（任务管理页「数据备份」卡片数据源，只读） */
export interface BackupStatus {
  enabled: boolean
  configured: boolean
  target_path: string
  running: boolean
  latest_success_at: string | null
  latest_success_dir: string | null
  /** 成功备份保留份数（默认 3；失败备份另留 3 份排障） */
  keep_count: number
  history: BackupHistoryItem[]
  log_tail: string[]
}

/** 获取数据备份状态（只读，不触发备份；双通道备份的运行锁/历史均实时读取） */
export async function fetchBackupStatus(): Promise<BackupStatus> {
  const { data } = await apiClient.get<BackupStatus>('/admin/backup/status')
  return data
}

/** 重置所有数据响应：snapshot 为执行前自动快照路径（快照失败时为 null）。 */
interface ResetAllDataResult {
  message?: string
  snapshot?: string | null
}

/** 重置所有数据（清空数据库与素材文件，不可恢复；从参数调优页迁至 /admin「数据维护」）。
 *
 * 后端要求 `confirm=yes` 且 `confirm_text=DELETE` 双重防呆；执行前自动生成快照保留 7 天。
 * 调用方须完成三步确认后再调用，本函数只负责发请求并解包响应，错误交由调用方提示。
 */
export async function resetAllData(): Promise<ResetAllDataResult> {
  const { data } = await apiClient.delete<ResetAllDataResult>('/ai/reset', {
    params: { confirm: 'yes', confirm_text: 'DELETE' },
  })
  return data
}

/** 管理页概览统计。 */
export async function fetchAdminStats(): Promise<Stats> {
  const { data } = await apiClient.get<Stats>('/admin/stats')
  return data
}

/** 最大文件列表。 */
export async function fetchLargestFiles(limit = 20): Promise<LargeFile[]> {
  const { data } = await apiClient.get<LargeFile[]>(`/admin/largest-files?limit=${limit}`)
  return data
}

/** 数据完整性巡检（可选强制重扫/深度校验）。 */
export async function fetchIntegrityCheck<T = unknown>(
  options: {
    force?: boolean
    verifyHash?: boolean
    timeout?: number
  } = {},
): Promise<T> {
  if (options.verifyHash) {
    const { data } = await apiClient.get<T>('/admin/integrity-check?verify_hash=true', {
      timeout: options.timeout,
    })
    return data
  }
  if (options.force) {
    const { data } = await apiClient.get<T>('/admin/integrity-check?force=true')
    return data
  }
  const { data } = await apiClient.get<T>('/admin/integrity-check')
  return data
}

/** 全库重复文件扫描。 */
export async function fetchDuplicateGroups<T = unknown>(timeout?: number): Promise<T> {
  const { data } = await apiClient.get<T>('/admin/find-duplicates', { timeout })
  return data
}

/** 清理孤立文件。 */
export async function cleanupOrphanFiles<T = unknown>(): Promise<T> {
  const { data } = await apiClient.post<T>('/admin/cleanup-orphans')
  return data
}

/** 创建批量删除任务（按条件或 ID 列表）。 */
export async function submitBatchDelete<T = unknown>(payload: {
  ids?: string[]
  condition?: string
}): Promise<T> {
  const { data } = await apiClient.post<T>('/admin/batch-delete', payload)
  return data
}

/** 启动全库去重删除任务。 */
export async function startDeduplicate<T = unknown>(): Promise<T> {
  const { data } = await apiClient.post<T>('/admin/deduplicate')
  return data
}

/** 服务健康面板。 */
export async function fetchServiceHealth(): Promise<ServiceHealth> {
  const { data } = await apiClient.get<ServiceHealth>('/health/services')
  return data
}

/** 向量化状态统计。 */
export async function fetchVectorStats(): Promise<VectorStats> {
  const { data } = await apiClient.get<VectorStats>('/admin/vector-stats')
  return data
}

/** 创建向量回填/重建任务。 */
export async function startVectorBackfill<T = unknown>(
  payload?: Record<string, unknown>,
): Promise<T> {
  const { data } =
    payload === undefined
      ? await apiClient.post<T>('/admin/vector-backfill')
      : await apiClient.post<T>('/admin/vector-backfill', payload)
  return data
}

/** 手机图剪裁候选扫描。 */
export async function scanPhoneScreenshots<T = unknown>(
  payload: Record<string, unknown>,
  timeout = 120000,
): Promise<T> {
  const { data } = await apiClient.post<T>('/admin/crop-phone-screenshots/scan', payload, {
    timeout,
  })
  return data
}

/** 执行手机图剪裁。 */
export async function applyPhoneScreenshots<T = unknown>(
  payload: Record<string, unknown>,
): Promise<T> {
  const { data } = await apiClient.post<T>('/admin/crop-phone-screenshots/apply', payload)
  return data
}

/** 检查文件 SHA-256 是否已存在。 */
export async function checkDuplicateHash(hash: string): Promise<boolean> {
  const { data } = await apiClient.get<{ exists: boolean }>('/admin/check-duplicate', {
    params: { hash },
  })
  return Boolean(data.exists)
}
