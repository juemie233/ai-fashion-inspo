/** 采集域前端 API：平台 Cookie 刷新等跨组件请求集中在这里。 */

import apiClient from './client'

export type CookieRefreshPlatform = 'douyin' | 'xiaohongshu'

/** 一键获取 Cookie 的结果（不包含 Cookie 明文）。 */
export interface CookieRefreshResult {
  ok: boolean
  browser: string
  cookie_source?: string
  cookie_fields: number
  cookie_len?: number
  verified?: boolean | null
  state?: string
  message?: string
}

/** 触发平台 Cookie 一键刷新（抖音写 f2 配置，小红书写源配置）。 */
export async function refreshPlatformCookie(
  platform: CookieRefreshPlatform,
  browser: string,
): Promise<CookieRefreshResult> {
  const endpoint =
    platform === 'douyin' ? '/scraper/f2-cookie/refresh' : '/scraper/xhs-cookie/refresh'
  const { data } = await apiClient.post<CookieRefreshResult>(endpoint, null, {
    params: { browser },
  })
  return data
}

/** 采集任务列表/详情等通用请求（调用方按需声明响应类型）。 */
export async function fetchScraperTasks<T = unknown>(params?: Record<string, unknown>): Promise<T> {
  const { data } = await apiClient.get<T>('/scraper/tasks', { params })
  return data
}

/** 创建采集任务。 */
export async function createScraperTask<T = unknown>(payload: unknown): Promise<T> {
  const { data } = await apiClient.post<T>('/scraper/tasks', payload)
  return data
}

/** 检测 CDP 调试端口。 */
export async function fetchCdpCheck<T = unknown>(port: number): Promise<T> {
  const { data } = await apiClient.get<T>(`/scraper/cdp-check/${port}`)
  return data
}

/** 话题库列表（按平台隔离）。 */
export async function fetchScraperHashtags<T = unknown>(platform: string): Promise<T> {
  const { data } = await apiClient.get<T>('/scraper/hashtags', {
    params: { sort: 'count', min_count: 1, limit: 50, platform },
  })
  return data
}

/** f2 自动获取配置检测与修复。 */
export async function repairF2Auto<T = unknown>(): Promise<T> {
  const { data } = await apiClient.post<T>('/scraper/f2-auto/repair')
  return data
}

/** Spider_XHS 外部桥接状态。 */
export async function fetchSpiderXhsStatus<T = unknown>(): Promise<T> {
  const { data } = await apiClient.get<T>('/spider-xhs/status')
  return data
}

/** 提交 Spider_XHS 采集任务。 */
export async function startSpiderXhsFetch<T = unknown>(
  payload: Record<string, unknown>,
): Promise<T> {
  const { data } = await apiClient.post<T>('/spider-xhs/fetch', payload)
  return data
}

/** Spider_XHS 采集任务的历史结果（素材 + 质量状态）。 */
export async function fetchSpiderXhsTaskResults<T = unknown>(
  taskId: number,
  params?: Record<string, unknown>,
): Promise<T> {
  const { data } = await apiClient.get<T>(`/spider-xhs/tasks/${taskId}/results`, { params })
  return data
}

/** 为本批 Spider_XHS 素材提交质量审核（只处理待审核素材）。 */
export async function startSpiderXhsTaskQualityCheck<T = unknown>(
  taskId: number,
  ids?: string[],
): Promise<T> {
  const { data } = await apiClient.post<T>(
    `/spider-xhs/tasks/${taskId}/quality-check`,
    ids ? { ids } : null,
  )
  return data
}

/** 把本批已通过质量审查的 Spider_XHS 素材提交 AI 标签分析。 */
export async function startSpiderXhsTaskAnalyze<T = unknown>(
  taskId: number,
  ids?: string[],
): Promise<T> {
  const { data } = await apiClient.post<T>(
    `/spider-xhs/tasks/${taskId}/analyze`,
    ids ? { ids } : null,
  )
  return data
}
