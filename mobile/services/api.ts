/** API 客户端：封装 Axios，管理后端地址（支持设置页自定义并持久化）。 */

import AsyncStorage from '@react-native-async-storage/async-storage'
import axios from 'axios'
import { Platform } from 'react-native'
import type { PaginatedResponse } from '@shared/types/api'
import type { AnalysisStatus, MediaType, SourceType } from '@shared/types/inspiration'
import type { Tag, TagCategoryGroup } from '@shared/types/tag'
import { buildImportParams, normalizeCollects } from '../utils/f2Collect'

// Android 模拟器使用 10.0.2.2，iOS 模拟器用 localhost，真机用局域网 IP（设置页可改）
const DEFAULT_IP = Platform.select({
  android: '10.0.2.2',
  ios: 'localhost',
  default: 'localhost',
})

const DEFAULT_PORT = '18888'

/** 默认后端地址 */
const DEFAULT_BASE_URL = `http://${DEFAULT_IP}:${DEFAULT_PORT}`

/** 持久化存储键：自定义后端地址 */
const API_URL_STORAGE_KEY = 'fashion-inspo:api-base-url'

/** 当前 API 基础地址（模块级缓存；请求拦截器读取，设置页保存后更新） */
let currentApiBaseUrl = DEFAULT_BASE_URL

/** 去掉首尾空白与末尾斜杠，返回规范化地址；空串回退默认值。
 *
 * 没写协议时自动补 `http://`：真机上用户通常直接输入「192.168.31.142:18888」，
 * axios 会把它当相对路径直接失败（2026-10-23 真机排查时踩到）。
 */
function normalizeBaseUrl(url: string): string {
  const trimmed = url.trim().replace(/\/+$/, '')
  if (!trimmed) return DEFAULT_BASE_URL
  return /^https?:\/\//i.test(trimmed) ? trimmed : `http://${trimmed}`
}

/** 初始化：从持久化存储恢复自定义后端地址（App 启动时调用一次） */
export async function loadApiBaseUrl(): Promise<string> {
  try {
    const saved = await AsyncStorage.getItem(API_URL_STORAGE_KEY)
    if (saved && saved.trim()) {
      currentApiBaseUrl = normalizeBaseUrl(saved)
    }
  } catch {
    // 读取失败（存储异常）静默使用默认地址
  }
  return currentApiBaseUrl
}

/** 保存自定义后端地址（设置页调用）；保存失败不影响本次会话（模块缓存已更新） */
export async function saveApiBaseUrl(url: string): Promise<void> {
  currentApiBaseUrl = normalizeBaseUrl(url)
  // 让后续请求立刻用新地址（不依赖 AsyncStorage 回读）
  baseUrlReady = Promise.resolve(currentApiBaseUrl)
  try {
    await AsyncStorage.setItem(API_URL_STORAGE_KEY, currentApiBaseUrl)
  } catch {
    // 持久化失败静默：本次运行仍生效，重启后回退
  }
}

/** 当前 API 基础地址（同步读取，供文件 URL 拼接与设置页展示） */
export function getApiBaseUrl(): string {
  return currentApiBaseUrl
}

// ---------------------------------------------------------------------------
// API Key：后端设置 `API_KEY` 后，除回环地址外的请求都要带 `X-API-Key`
// ---------------------------------------------------------------------------

/** 持久化存储键：后端 API Key */
const API_KEY_STORAGE_KEY = 'fashion-inspo:api-key'

/** 当前 API Key（空串 = 未设置；仅存本机 AsyncStorage，不写日志、不随请求回显） */
let currentApiKey = ''

/** 初始化：从持久化存储恢复 API Key（App 启动时与地址一起恢复） */
export async function loadApiKey(): Promise<string> {
  try {
    const saved = await AsyncStorage.getItem(API_KEY_STORAGE_KEY)
    if (saved && saved.trim()) currentApiKey = saved.trim()
  } catch {
    // 读取失败静默：按未设置处理（后端未开鉴权时不影响使用）
  }
  return currentApiKey
}

/** 保存 API Key（空串 = 清除）；保存失败不影响本次会话 */
export async function saveApiKey(key: string): Promise<void> {
  currentApiKey = key.trim()
  try {
    if (currentApiKey) {
      await AsyncStorage.setItem(API_KEY_STORAGE_KEY, currentApiKey)
    } else {
      await AsyncStorage.removeItem(API_KEY_STORAGE_KEY)
    }
  } catch {
    // 持久化失败静默：本次运行仍生效，重启后回退
  }
}

/** 当前 API Key（同步读取，设置页回显用；只显示是否已设置，不整串展示） */
export function getApiKey(): string {
  return currentApiKey
}

/** 是否已设置 API Key */
export function hasApiKey(): boolean {
  return currentApiKey.length > 0
}

/**
 * 测试后端连通性：GET /api/health，返回是否可连（设置页「测试连接」用）。
 *
 * @param baseUrl 待测试地址（未保存也测）
 * @param apiKey 可选的 API Key；传了就带 `X-API-Key`，用来验证「地址 + Key」组合是否可用
 */
export async function testApiConnection(
  baseUrl: string,
  apiKey?: string,
): Promise<{ ok: boolean; message: string }> {
  try {
    const normalized = normalizeBaseUrl(baseUrl)
    const key = (apiKey ?? '').trim()
    const resp = await axios.get(`${normalized}/api/health`, {
      timeout: 8000,
      headers: key ? { 'X-API-Key': key } : undefined,
    })
    if (resp.status === 200) {
      return { ok: true, message: key ? '连接成功（已带 API Key）' : '连接成功' }
    }
    return { ok: false, message: `后端返回 HTTP ${resp.status}` }
  } catch (e) {
    const status = (e as { response?: { status?: number } })?.response?.status
    if (status === 401 || status === 403) {
      return { ok: false, message: 'API Key 无效或缺失（后端已开启鉴权）' }
    }
    return { ok: false, message: '无法连接，请检查地址与网络' }
  }
}

/** Axios 实例：baseURL 由请求拦截器按当前地址动态注入（支持运行中切换后端） */
export const apiClient = axios.create({
  timeout: 30000,
  headers: { 'Content-Type': 'application/json' },
})

/**
 * 首次请求前先等持久化地址就绪。
 *
 * 真实 bug（2026-10-28 真机复现）：冷启动时页面（素材库/详情）在 mount 就发请求，
 * 而 `loadApiBaseUrl()` 还没跑完 → baseURL 仍是默认的 10.0.2.2 → 请求必然失败，
 * 界面显示「加载失败」，用户重进一次又正常。表现就是「时好时坏」。
 * 这里把「读地址」做成一个可复用的 Promise，请求拦截器 await 它（只付一次成本）。
 */
let baseUrlReady: Promise<string> | null = null

function ensureBaseUrl(): Promise<string> {
  if (!baseUrlReady) baseUrlReady = loadApiBaseUrl()
  return baseUrlReady
}

apiClient.interceptors.request.use(async (config) => {
  // 地址已在会命中缓存，这里不会重复读 AsyncStorage
  config.baseURL = `${await ensureBaseUrl()}/api`
  // 后端开了 API_KEY 后，非回环请求必须带 header；未设置时不加（不能发空 header）
  if (currentApiKey) {
    config.headers = config.headers ?? {}
    config.headers['X-API-Key'] = currentApiKey
  }
  return config
})

/** 拼接素材文件访问地址：按路径段 URL 编码，防止含空格/中文的路径 404。
 *
 * 入参做类型兜底：后端字段脏掉（数组/对象/数字）时直接 `.split` 会抛
 * "relativePath.split is not a function"，整页崩溃；这里退化成空路径（图裂但页面不崩）。
 */
export function getFileUrl(base: string, relativePath: unknown): string {
  const path = typeof relativePath === 'string' ? relativePath : ''
  const encoded = path.split('/').map(encodeURIComponent).join('/')
  return `${base}/api/files/${encoded}`
}

// 类型定义
/** 单条素材（后端 `/api/inspirations` 返回）。
 *
 * 枚举与标签结构来自 `shared/types`（Web 与 Mobile 共用一份）；实体本身仍留在这里：
 * web 的 `InspirationOut` 字段更多（标签分组、人物关联、相似度等），两端实体尚未一致，
 * 强行合并会把 mobile 没用的字段也拉进来。
 */
export interface Inspiration {
  id: string
  source_type: SourceType
  source_url?: string | null
  source_author?: string | null
  source_platform_id?: string | null
  file_path: string
  thumbnail_path?: string | null
  media_type: MediaType
  dominant_colors?: string | null
  is_favorite: boolean
  created_at: string
  updated_at?: string | null
  tags: InspirationTag[]
  analysis_status?: AnalysisStatus | null
  /** 软删除时间（进垃圾桶后非空；后端列表/详情都会返回） */
  deleted_at?: string | null
  /** 用户评分 0–5（0 = 未评分）。只参与排序/筛选/智能合集，与 AI 质量分无关 */
  rating?: number | null
}

/** 素材上带置信度的标签关联（后端独有结构，shared 未定义） */
export interface InspirationTag {
  tag: Tag
  /** AI 判定置信度 0~1 */
  confidence: number
}

/** 分页响应（与后端分页约定一致） */
export type InspirationListResponse = PaginatedResponse<Inspiration>

// ---------------------------------------------------------------------------
// M2 能力：标签编辑 / 移入垃圾桶 / 相似推荐 / 多图上传 / 任务中心
// ---------------------------------------------------------------------------

/** 扩展名 → MIME（HEIC 也按 jpeg 报，避免后端拒绝） */
const MIME_BY_EXT: Record<string, string> = {
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  png: 'image/png',
  webp: 'image/webp',
  gif: 'image/gif',
  heic: 'image/jpeg',
}

/** 上传单张图片（multipart）；onProgress 为 0~1 的上传进度回调 */
export async function uploadInspirationImage(
  uri: string,
  onProgress?: (ratio: number) => void,
): Promise<Inspiration> {
  const formData = new FormData()
  const filename = uri.split('/').pop() || 'photo.jpg'
  const ext = filename.split('.').pop()?.toLowerCase() || 'jpg'
  const mime = MIME_BY_EXT[ext] || 'image/jpeg'

  formData.append('file', { uri, name: filename, type: mime } as unknown as Blob)
  formData.append('source_type', 'manual_upload')

  const { data } = await apiClient.post<Inspiration>('/inspirations', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    // axios 的进度回调在 RN 下由 XMLHttpRequest 提供；部分环境可能不触发，回调可选
    onUploadProgress: (e) => {
      if (!onProgress || !e.total) return
      onProgress(Math.min(1, e.loaded / e.total))
    },
  })
  return data
}

/** 标签关联结果（与后端 ``add_inspiration_tags`` 的返回一致） */
export interface AddTagsResult {
  /** 实际新增的关联（**是对象数组**，不是标签名数组） */
  added?: Array<{ id: number; name: string; category: string }>
  /** 新增条数 */
  count?: number
  /** 同名标签类别与请求类别不符（仍会关联，仅提示） */
  category_mismatch?: Array<{
    id: number
    name: string
    category: string
    requested: string
    already_linked: boolean
  }>
}

/** 给单条素材关联标签（按名称查找或创建，已关联的自动跳过） */
export async function addTagsToInspiration(
  id: string,
  names: string[],
  category = 'free',
): Promise<AddTagsResult> {
  const { data } = await apiClient.post<AddTagsResult>(`/inspirations/${id}/tags`, {
    names,
    category,
    source: 'manual',
  })
  return data ?? {}
}

/** 解除素材与某个标签的关联（tagId 为数字主键） */
export async function removeTagFromInspiration(id: string, tagId: number): Promise<void> {
  await apiClient.delete(`/inspirations/${id}/tags/${tagId}`)
}

/** 垃圾桶原因枚举（与后端一致） */
export type TrashReason = '质量差' | '重复' | '不喜欢' | '隐私' | '其他' | 'AI生成'

/** 把素材移入垃圾桶（软删除，可恢复） */
export async function trashInspiration(id: string, reason?: TrashReason): Promise<Inspiration> {
  const { data } = await apiClient.post<Inspiration>(`/inspirations/${id}/trash`, {
    ...(reason ? { reason } : {}),
    source: 'manual',
  })
  return data
}

/** 从垃圾桶恢复 */
export async function restoreInspiration(id: string): Promise<Inspiration> {
  const { data } = await apiClient.post<Inspiration>(`/inspirations/${id}/restore`)
  return data
}

/** 相似素材推荐（向量检索结果） */
export async function fetchSimilarInspirations(id: string): Promise<Inspiration[]> {
  const { data } = await apiClient.get<{ items?: Inspiration[]; results?: Inspiration[] }>(
    `/search/similar/${id}`,
  )
  // 后端可能返回 {items} 或 {results}，两种都兼容
  return data?.items ?? data?.results ?? []
}

/**
 * 标签库缓存：`GET /api/tags` 有 **2 万+ 条、约 4.3MB、8 秒**（实测），
 * 三个页面（标签管理 / 标签筛选 / 标签编辑器）都要用，必须缓存，否则每次进页面都重拉。
 */
let tagGroupsCache: TagCategoryGroup[] | null = null

/** 标签全量（按类别分组）；默认走缓存，force=true 强制刷新 */
export async function fetchTagGroups(force = false): Promise<TagCategoryGroup[]> {
  if (!force && tagGroupsCache) return tagGroupsCache
  const { data } = await apiClient.get<TagCategoryGroup[]>('/tags')
  tagGroupsCache = data ?? []
  return tagGroupsCache
}

/** 清空标签缓存（改名/合并后可调用，让下次进页面拿到最新数据） */
export function invalidateTagCache(): void {
  tagGroupsCache = null
}

/** 新建标签 */
export async function createTag(name: string, category = 'free'): Promise<Tag> {
  const { data } = await apiClient.post<Tag>('/tags', { name, category })
  return data
}

/** 后台任务（AI 分析、采集、出图等共用一套任务队列） */
export interface TaskItem {
  id: number
  type: string
  status: 'pending' | 'running' | 'paused' | 'success' | 'failed' | 'cancelled' | string
  progress: number
  total: number
  done: number
  error?: string | null
  created_at: string
  updated_at: string
  /**
   * 结果摘要：后端 `result_summary`（≤8KB 的小 JSON），列表默认就是它。
   * 超长结果（如标签体检 2.9MB）不会随列表返回，完整结果走 `fetchTaskResult`。
   * 运行中的 f2 任务用它里的 `stage` 显示阶段。
   */
  result?: Record<string, unknown> | null
  /** 暂停时的阶段名（后端暂停时写入，恢复/结束后为空） */
  last_stage?: string | null
  priority?: number
  retry_count?: number
  max_retries?: number
  next_retry_at?: string | null
}

/** 任务列表筛选条件（后端 `/api/tasks` 支持 page/size/status/type） */
export interface TaskListFilter {
  /** 单状态过滤：pending / running / paused / success / failed / cancelled */
  status?: string
  /** 单类型过滤：见 constants/labels.ts 的 TASK_TYPE_LABELS */
  type?: string
}

/** 任务分页列表（可按状态 / 类型筛选） */
export async function fetchTasks(
  page = 1,
  size = 20,
  filter: TaskListFilter = {},
): Promise<PaginatedResponse<TaskItem>> {
  const params: Record<string, string | number> = { page, size }
  if (filter.status) params.status = filter.status
  if (filter.type) params.type = filter.type
  const { data } = await apiClient.get<PaginatedResponse<TaskItem>>('/tasks', { params })
  return data
}

// ---------------------------------------------------------------------------
// f2 采集（抖音收藏夹 / 博主下载）：采集页「抖音采集」入口
// ---------------------------------------------------------------------------

/** 收藏夹（抖音「我的收藏」下的夹） */
export interface F2CollectFolder {
  id: string
  name: string
  /** 夹内作品数（后端扫描时给的总数，可能小于实际可下载数） */
  total: number
}

/** 收藏夹扫描结果 */
export interface F2CollectsResult {
  folders: F2CollectFolder[]
  total_folders: number
  total_works: number
  /** Cookie 来源（f2 配置文件路径），用于「Cookie 失效」时引导排查 */
  cookie_source?: string | null
}

/** 扫描抖音收藏夹（只读，不下载；通常 2~5 秒） */
export async function fetchF2Collects(): Promise<F2CollectsResult> {
  const { data } = await apiClient.get('/scraper/f2-collects')
  return normalizeCollects(data)
}

/** f2 通道可用性（按钮置灰 / 引导登录） */
export interface F2Status {
  available?: boolean
  每日自动获取?: unknown
  [key: string]: unknown
}

/** 查询 f2 通道状态（不可用时给出原因） */
export async function fetchF2Status(): Promise<F2Status> {
  const { data } = await apiClient.get<F2Status>('/scraper/f2-status')
  return data ?? {}
}

/**
 * 提交「按收藏夹下载」任务（任务在 worker 里跑，返回后去任务详情看进度）。
 *
 * ⚠ 参数必须走 query，且 `collect_ids` 用**逗号串**：后端 `_split_multi` 会认逗号串 /
 * 重复键 / `collect_ids[]` 三种写法，但 axios 默认把数组序列化成 `collect_ids[]=a&...`，
 * 历史上正是这个「勾了却收到空」让后端退回平铺收藏、把整棵目录都收进库
 * （任务 #386/#387）。这里显式拼串，避免再踩。
 */
export async function submitF2CollectionImport(collectIds: string[]): Promise<{
  task_id?: number
  import_task_id?: number
  message?: string
}> {
  const { data } = await apiClient.post<{
    task_id?: number
    import_task_id?: number
    message?: string
  }>('/scraper/f2-import', undefined, { params: buildImportParams(collectIds) })
  return data ?? {}
}

/** 单个任务（详情页：result 仍是摘要，大结果见 `/tasks/{id}/result`） */
export async function fetchTask(id: number): Promise<TaskItem> {
  const { data } = await apiClient.get<TaskItem>(`/tasks/${id}`)
  return data
}

/** 一次任务执行尝试的台账（重试会产生多行，按开始时间升序） */
export interface TaskRun {
  id: number
  task_id: number
  task_type: string
  /** 0=首次执行，1=第一次重试…… */
  attempt: number
  started_at: string
  finished_at?: string | null
  item_count: number
  total_count: number
  status: 'running' | 'success' | 'retry' | 'failed' | string
  gpu_model?: string | null
  error?: string | null
}

/** 任务的运行台账（`GET /api/tasks/{id}/runs`） */
export async function fetchTaskRuns(id: number, limit = 50): Promise<TaskRun[]> {
  const { data } = await apiClient.get<TaskRun[]>(`/tasks/${id}/runs`, { params: { limit } })
  return Array.isArray(data) ? data : []
}

/** 取消任务（仅 pending/running 有效） */
export async function cancelTask(id: number): Promise<void> {
  await apiClient.post(`/tasks/${id}/cancel`)
}

/**
 * 任务中心契约：后端 `GET /tasks/types`（types / cancelable / pausable / gpu_exclusive）。
 *
 * 只取 `pausable`——它是**后端白名单**（哪些类型支持「运行中暂停」），前端不要硬编码，
 * 新增/下线可暂停类型时后端改一处即可。
 *
 * 注意别写成 `/tasks/meta`：`/tasks/{task_id}` 会先匹配，"meta" 被当整数解析直接 422
 * （2026-12-11 真机联调时踩到）。
 */
export async function fetchTaskMeta(): Promise<{ pausable: string[] }> {
  const { data } = await apiClient.get<{ pausable?: string[] }>('/tasks/types')
  return { pausable: Array.isArray(data?.pausable) ? data.pausable : [] }
}

/** 暂停任务（仅白名单类型；执行器会在批次边界保存进度后停住） */
export async function pauseTask(id: number): Promise<void> {
  await apiClient.post(`/tasks/${id}/pause`)
}

/** 继续已暂停的任务（从暂停前的进度接着跑） */
export async function resumeTask(id: number): Promise<void> {
  await apiClient.post(`/tasks/${id}/resume`)
}

// ---------------------------------------------------------------------------
// 应用内更新：后端读入库的 app_release.json（APK 放 storage/app_release/）
// ---------------------------------------------------------------------------

/** 最新版本信息（后端没有发布清单时为 null） */
export interface AppRelease {
  version: string
  version_code: number
  download_url: string
  /** 后端是否找到了与发布清单版本精确匹配的 APK */
  apk_available?: boolean
  notes?: string | null
  released_at?: string | null
}

/** 查询最新版本；后端未配置发布清单（404）时返回 null，不当作错误 */
export async function fetchAppRelease(): Promise<AppRelease | null> {
  try {
    const { data } = await apiClient.get<AppRelease>('/app/release')
    if (!data || typeof data.version_code !== 'number') return null
    return data
  } catch (error) {
    const status = (error as { response?: { status?: number } })?.response?.status
    if (status === 404) return null
    throw error
  }
}

export type { Tag, TagCategoryGroup }

// ---------------------------------------------------------------------------
// M3：列表筛选/排序、批量操作、以图搜图、合集
// ---------------------------------------------------------------------------

/** 素材列表筛选条件（与后端 `GET /inspirations` 查询参数对齐） */
export interface ListFilter {
  /** 只看收藏 */
  is_favorite?: boolean
  /** tagged=已标注 / untagged=未标注 */
  tag_status?: 'tagged' | 'untagged'
  /** 来源类型（source_type） */
  source_type?: string
  /** 评分下限（rating >= 该值；不传 = 不限） */
  rating_min?: number
  /** 只看未评分（rating 为空或 0） */
  unrated?: boolean
  /** 媒体类型：image 图片 / video 视频（不传 = 不限） */
  media_type?: 'image' | 'video'
}

/** 排序键（后端 sort 支持的子集，其余留给 Web） */
export type SortKey = 'newest' | 'oldest' | 'rating' | 'random'

/** 拉取素材分页（带筛选与排序） */
export async function fetchInspirationPage(
  page: number,
  size: number,
  filter: ListFilter = {},
  sort: SortKey = 'newest',
): Promise<InspirationListResponse> {
  const { data } = await apiClient.get<InspirationListResponse>('/inspirations', {
    params: { page, size, sort, ...filter },
  })
  return data
}

/** 给单条素材打分（0 = 清除评分）；后端 `PATCH /inspirations/{id}` 只改 rating 字段 */
export async function rateInspiration(id: string, rating: number): Promise<void> {
  const value = Math.min(5, Math.max(0, Math.round(rating)))
  await apiClient.patch(`/inspirations/${id}`, { rating: value })
}

/** 批量收藏 / 取消收藏 */
export async function batchFavorite(
  ids: string[],
  isFavorite: boolean,
): Promise<{ updated?: number }> {
  const { data } = await apiClient.post<{ updated?: number }>('/inspirations/batch-favorite', {
    ids,
    is_favorite: isFavorite,
  })
  return data ?? {}
}

/** 批量移入垃圾桶（软删除，可恢复） */
export async function batchTrash(
  ids: string[],
  reason?: TrashReason,
): Promise<{ trashed?: number; skipped?: number }> {
  const { data } = await apiClient.post<{ trashed?: number; skipped?: number }>(
    '/inspirations/batch-trash',
    reason ? { ids, reason, source: 'manual' } : { ids },
  )
  return data ?? {}
}

/** 向量检索单项：素材 + 相似度分数 */
export interface VectorHit {
  inspiration: Inspiration
  score: number
}

/** 语义检索（一句话 → 文本向量；需要 Ollama + 嵌入模型就绪） */
export async function vectorSearchByText(text: string, topK = 20): Promise<VectorHit[]> {
  const form = new FormData()
  form.append('text', text)
  form.append('top_k', String(topK))
  const { data } = await apiClient.post<{ items?: VectorHit[] }>('/search/vector', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    // 文本嵌入比图像快，但仍要给模型留时间
    timeout: 45000,
  })
  return data?.items ?? []
}

/** 以图搜图（相册/相机图片 → CLIP 图像向量） */
export async function vectorSearchByImage(uri: string, topK = 20): Promise<VectorHit[]> {
  const form = new FormData()
  const filename = uri.split('/').pop() || 'query.jpg'
  const ext = filename.split('.').pop()?.toLowerCase() || 'jpg'
  form.append('file', {
    uri,
    name: filename,
    type: MIME_BY_EXT[ext] || 'image/jpeg',
  } as unknown as Blob)
  form.append('top_k', String(topK))
  const { data } = await apiClient.post<{ items?: VectorHit[] }>('/search/vector', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60000, // 以图搜图要跑一次图像向量推理，给足时间
  })
  return data?.items ?? []
}

/** 合集（收藏夹）：一级/二级，手动/智能 */
export interface CollectionItem {
  id: number
  name: string
  description?: string | null
  kind: string
  parent_id?: number | null
  item_count?: number | null
  cover_thumbnail_path?: string | null
  auto_source?: string | null
  /** 半智能：智能合集同时接受实体成员（2026-11-22） */
  semi_manual?: boolean
  child_count?: number
  created_at?: string
}

/** 合集列表 */
export async function fetchCollections(): Promise<CollectionItem[]> {
  const { data } = await apiClient.get<CollectionItem[]>('/collections')
  return data ?? []
}

/** 新建合集 */
export async function createCollection(name: string): Promise<CollectionItem> {
  const { data } = await apiClient.post<CollectionItem>('/collections', { name })
  return data
}

/** 更新合集（当前只用于改名；描述/封面留给 Web） */
export async function updateCollection(
  id: number,
  patch: { name?: string; description?: string },
): Promise<CollectionItem> {
  const { data } = await apiClient.patch<CollectionItem>(`/collections/${id}`, patch)
  return data
}

/** 删除合集（素材不动：只删合集与成员关系，智能合集仅删自身） */
export async function deleteCollection(id: number): Promise<void> {
  await apiClient.delete(`/collections/${id}`)
}

/** 调整合集顺序（按新顺序提交一级合集 ID；未提交的保持相对顺序追加到末尾） */
export async function reorderCollections(orderedIds: number[]): Promise<void> {
  if (orderedIds.length === 0) return
  await apiClient.patch('/collections/order', { ordered_ids: orderedIds })
}

/** 合集内素材（分页） */
export async function fetchCollectionInspirations(
  id: number,
  page = 1,
  size = 30,
): Promise<InspirationListResponse> {
  const { data } = await apiClient.get<{ items: Inspiration[]; total: number }>(
    `/collections/${id}/inspirations`,
    { params: { page, page_size: size } },
  )
  return { items: data?.items ?? [], total: data?.total ?? 0, page, size }
}

/** 批量加入合集 */
export async function addToCollection(id: number, ids: string[]): Promise<void> {
  await apiClient.post(`/collections/${id}/inspirations`, { inspiration_ids: ids })
}

/** 批量移出合集 */
export async function removeFromCollection(id: number, ids: string[]): Promise<void> {
  await apiClient.delete(`/collections/${id}/inspirations`, { data: { inspiration_ids: ids } })
}

// ---------------------------------------------------------------------------
// M4：人物浏览（穿搭博主 / 模特）+ 标签轻量管理
// ---------------------------------------------------------------------------

/** 人物类型：后端拆成 bloggers / models 两张表 */
export type PersonKind = 'blogger' | 'model'

/** 人物统一视图（两种表字段取并集，缺的置空） */
export interface Person {
  id: number
  kind: PersonKind
  name: string
  platform: string
  avatar_path?: string | null
  bio?: string | null
  ip_location?: string | null
  profile_url?: string | null
  /** 素材数 */
  inspiration_count: number
  /** 最近一次入库时间 */
  last_inspiration_at?: string | null
  /** 是否注册了人脸（博主才有意义） */
  face_registered?: boolean
  /** 粉丝数快照（仅博主，来自平台统计同步） */
  follower_count?: number | null
}

/** 后端人物原始结构（两份表字段并集） */
interface RawPerson {
  id: number
  name?: string
  platform?: string
  avatar_path?: string | null
  bio?: string | null
  ip_location?: string | null
  profile_url?: string | null
  inspiration_count?: number
  last_inspiration_at?: string | null
  face_registered?: boolean
  follower_count?: number | null
}

/** 把后端两种人物结构归一，页面只认 `Person` */
function toPerson(raw: RawPerson, kind: PersonKind): Person {
  return {
    id: raw.id,
    kind,
    name: String(raw.name ?? '未命名'),
    platform: String(raw.platform ?? 'other'),
    avatar_path: raw.avatar_path ?? null,
    bio: raw.bio ?? null,
    ip_location: raw.ip_location ?? null,
    profile_url: raw.profile_url ?? null,
    inspiration_count: Number(raw.inspiration_count ?? 0),
    last_inspiration_at: raw.last_inspiration_at ?? null,
    face_registered: Boolean(raw.face_registered),
    follower_count: raw.follower_count ?? null,
  }
}

/** 人物分页（type 决定查 bloggers 还是 models） */
export async function fetchPersons(
  kind: PersonKind,
  page = 1,
  size = 20,
  search?: string,
): Promise<PaginatedResponse<Person>> {
  const path = kind === 'blogger' ? '/bloggers' : '/models'
  const params: Record<string, string | number> = { page, size, sort: 'count' }
  if (search && search.trim()) params.search = search.trim()

  const { data } = await apiClient.get<{ items?: RawPerson[]; total?: number }>(path, { params })
  return {
    items: (data?.items ?? []).map((it) => toPerson(it, kind)),
    total: Number(data?.total ?? 0),
    page,
    size,
  }
}

/** 单个人物详情（`GET /bloggers|models/{id}`）
 *
 * 详情页头需要头像/简介/素材数：按 id 直接取，避免「拉列表前 200 条再找」——
 * 素材数排名靠后的人物会找不到，白白多传 200 条数据。
 */
export async function fetchPerson(kind: PersonKind, id: number): Promise<Person | null> {
  const path = kind === 'blogger' ? `/bloggers/${id}` : `/models/${id}`
  const { data } = await apiClient.get<RawPerson>(path)
  return data ? toPerson(data, kind) : null
}

/** 人物作品墙（分页） */
export async function fetchPersonInspirations(
  kind: PersonKind,
  id: number,
  page = 1,
  size = 30,
): Promise<InspirationListResponse> {
  const path = kind === 'blogger' ? `/bloggers/${id}/inspirations` : `/models/${id}/inspirations`
  // 人物作品墙接口返回的是「关联行」口径：主键字段叫 inspiration_id（不是 id），
  // 且只带作品卡需要的精简字段。若不映射，详情页会拿到 undefined 而 404「素材未找到」。
  type PersonWorkItem = Partial<Inspiration> & { inspiration_id?: string; id?: string }
  const { data } = await apiClient.get<{ items?: PersonWorkItem[]; total?: number }>(path, {
    params: { page, size },
  })
  const items = (data?.items ?? []).map((raw) => ({
    ...raw,
    id: String(raw.inspiration_id ?? raw.id ?? ''),
  })) as Inspiration[]
  return { items, total: Number(data?.total ?? 0), page, size }
}

/** 人物优先评分队列项（GET /api/bloggers/rating-priority，字段与 web/src/api/persons.ts 对齐） */
export interface BloggerRatingPriorityItem {
  blogger_id: number
  name: string
  platform: string
  avatar_path?: string | null
  /** 该博主的图片素材总数（未删除） */
  image_count: number
  /** 已评分图片数（rating > 0） */
  rated_count: number
  /** 未评分图片数（rating 为空或 0） */
  unrated_count: number
  /** 已评分图片的平均分；没有样本时为 null */
  rating_average?: number | null
  /** 覆盖率 = 已评 / 图片素材数（0~1） */
  coverage: number
}

export interface BloggerRatingPriorityResponse {
  items: BloggerRatingPriorityItem[]
  /** 符合「还有未评分图片」的博主总数（不受 limit 影响） */
  total: number
}

/** 人物优先评分队列（按已评占比升序返回还有未评分图片素材的博主） */
export async function fetchBloggerRatingPriority(
  limit = 1000,
): Promise<BloggerRatingPriorityResponse> {
  const { data } = await apiClient.get<{ items?: BloggerRatingPriorityItem[]; total?: number }>(
    '/bloggers/rating-priority',
    { params: { limit } },
  )
  const items = data?.items ?? []
  return { items, total: Number(data?.total ?? items.length) }
}

/** 人物优先评分里的一张待评图片（GET /api/bloggers/{id}/random 的 items 项） */
export interface PersonRatingImage {
  inspiration_id: string
  file_path: string
  thumbnail_path?: string | null
  media_type?: string
  created_at?: string | null
  quality_status?: 'approved' | 'pending' | 'rejected' | null
  rating?: number | null
  is_favorite?: boolean
}

export interface BloggerRandomRatingResponse {
  items: PersonRatingImage[]
  total: number
}

/** 随机抽某博主的一张未评分图片（unrated=true & media_type=image；评完返回空 items） */
export async function fetchBloggerRandomUnratedImage(
  bloggerId: number,
): Promise<BloggerRandomRatingResponse> {
  const { data } = await apiClient.get<{ items?: PersonRatingImage[]; total?: number }>(
    `/bloggers/${bloggerId}/random`,
    { params: { unrated: true, media_type: 'image', size: 1 } },
  )
  return { items: data?.items ?? [], total: Number(data?.total ?? 0) }
}

/** 标签改名（轻量管理只开放改名，合并/删除留在 Web） */
export async function renameTag(tagId: number, name: string): Promise<Tag> {
  const { data } = await apiClient.patch<Tag>(`/tags/${tagId}`, { name })
  return data
}

// ---------------------------------------------------------------------------
// M5：本地出图记录（只读）+ 分享入库
// ---------------------------------------------------------------------------

/** 出图批次（后端 `GET /generate/runs`） */
export interface GenerateRun {
  id: number
  kind: string
  model_key?: string | null
  status: string
  prompt: string
  negative?: string | null
  total: number
  done: number
  failed: number
  imported_count: number
  files_missing?: boolean
  /** 失败原因（后端中文可读文案，如「ComfyUI 未启动：请先启动…」） */
  error?: string | null
  created_at: string
}

/** 候选图（`GET /generate/runs/{id}` 的 items 项） */
/** 确认入库的结果（后端 confirm_import 返回结构） */
export interface GenerateConfirmResult {
  /** 成功入库数量 */
  imported: number
  /** 跳过数量（文件不存在 / 内容重复） */
  skipped: number
  /** 新素材 ID */
  ids: string[]
  /** 跳过明细（filename + 原因） */
  skipped_items: { filename: string; reason: string }[]
}

/**
 * 把选中的候选图入库（幂等：已入库的按「跳过」返回，不报错）。
 *
 * @param filenames 候选文件名（后端只认批次目录内的 basename）
 */
export async function confirmGenerateCandidates(
  runId: number,
  filenames: string[],
): Promise<GenerateConfirmResult> {
  const { data } = await apiClient.post<GenerateConfirmResult>(`/generate/runs/${runId}/confirm`, {
    filenames,
  })
  return {
    imported: data?.imported ?? 0,
    skipped: data?.skipped ?? 0,
    ids: Array.isArray(data?.ids) ? data.ids : [],
    skipped_items: Array.isArray(data?.skipped_items) ? data.skipped_items : [],
  }
}

/** 丢弃整批（删除批次记录与候选目录；已入库素材不受影响）。
 *
 * 注意是 `DELETE /runs/{id}`：`POST /runs/{id}/cancel` 只是把批次标记为已取消
 * （候选图还留在目录里），不能当「丢弃」用——两者语义不同，别混。
 */
export async function discardGenerateRun(runId: number): Promise<void> {
  await apiClient.delete(`/generate/runs/${runId}`)
}

export interface GenerateCandidate {
  filename: string
  index: number
  seed?: number | null
  size_bytes?: number | null
  imported: boolean
  /** 后端返回的相对路径，如 /api/generate/runs/111/candidates/01.png */
  url: string
}

/** 批次详情 */
export interface GenerateRunDetail {
  run: GenerateRun
  candidates: GenerateCandidate[]
}

/** 出图档位（`GET /generate/models` 的 items 项，字段比展示名多一些） */
export interface GenerateModelSpec {
  key: string
  label: string
  /** t2i=文生图；i2i=参考图改款。提交时 kind 必须与档位一致，否则后端 400 */
  kind: 't2i' | 'i2i' | string
  defaults?: { width?: number; height?: number; steps?: number; cfg?: number }
  notice?: string | null
  provider?: string
  /** 云端档位的单张成本（元）；本地档位为 null */
  cost_per_image_cny?: number | null
  supports_seed?: boolean
  supports_negative?: boolean
  /** 需要上传参考图（i2i） */
  requires_upload?: boolean
  /** i2i 最多几张参考图 */
  max_refs?: number | null
}

/** 提交上限（后端 generation_service 的 MAX_COUNT / MAX_PIXELS / MAX_STEPS） */
export interface GenerateLimits {
  max_count: number
  max_pixels: number
  max_steps: number
}

/** 档位详情缓存（同一进程内只拉一次；切换模型时不用重复请求） */
let generateModelSpecs: { items: GenerateModelSpec[]; limits: GenerateLimits } | null = null

/** 拉档位详情 + 提交上限（出图表单的默认值与校验都基于它） */
export async function fetchGenerateModelSpecs(): Promise<{
  items: GenerateModelSpec[]
  limits: GenerateLimits
}> {
  if (generateModelSpecs) return generateModelSpecs
  const { data } = await apiClient.get<{
    items?: GenerateModelSpec[]
    limits?: Partial<GenerateLimits>
  }>('/generate/models')
  const items = Array.isArray(data?.items) ? data.items : []
  const limits: GenerateLimits = {
    max_count: Number(data?.limits?.max_count ?? 4),
    max_pixels: Number(data?.limits?.max_pixels ?? 1024 * 1024),
    max_steps: Number(data?.limits?.max_steps ?? 50),
  }
  generateModelSpecs = { items, limits }
  return generateModelSpecs
}

/** 提交一次出图批次（立即返回，出图在 worker 里跑） */
export interface GenerateRunInput {
  kind: 't2i' | 'i2i'
  prompt: string
  negative?: string
  width: number
  height: number
  steps: number
  cfg?: number
  seed?: number
  count: number
  model_key: string
  /** i2i 的参考素材 id（文生图必须为空） */
  reference_ids?: string[]
}

/** 提交出图；后端返回 `{run_id, task_id, seed, batch_dir}` */
export async function submitGenerateRun(input: GenerateRunInput): Promise<{
  run_id: number
  task_id?: number
  seed?: number
}> {
  const { data } = await apiClient.post<{ run_id?: number; task_id?: number; seed?: number }>(
    '/generate/runs',
    input,
  )
  if (!data?.run_id) throw new Error('提交失败：后端没有返回批次 id')
  return { run_id: data.run_id, task_id: data.task_id, seed: data.seed }
}

/** 档位展示名缓存：`GET /generate/models` 是 MODEL_SPECS 的单一来源 */
let generateModelLabels: Record<string, string> | null = null

/** 拉出图档位展示名（会话级缓存；失败时由调用方回退内置兜底表） */
export async function fetchGenerateModelLabels(): Promise<Record<string, string>> {
  if (generateModelLabels) return generateModelLabels
  const { items } = await fetchGenerateModelSpecs()
  const labels: Record<string, string> = {}
  for (const item of items) {
    // 与 Web 的 shortModelLabel 同口径：去掉「（快，1024² 约 6 秒）」这类补充
    labels[item.key] = item.label.split('（')[0] ?? item.label
  }
  generateModelLabels = labels
  return labels
}

/** 出图批次分页 */
export async function fetchGenerateRuns(
  page = 1,
  size = 20,
): Promise<PaginatedResponse<GenerateRun>> {
  const { data } = await apiClient.get<{ items?: GenerateRun[]; total?: number }>('/generate/runs', {
    params: { page, size },
  })
  return { items: data?.items ?? [], total: Number(data?.total ?? 0), page, size }
}

/** 批次详情 + 候选图（后端字段是 `{items, run, task}`，这里归一成 {run, candidates}） */
export async function fetchGenerateRun(id: number): Promise<GenerateRunDetail> {
  const { data } = await apiClient.get<{
    items?: GenerateCandidate[]
    run?: GenerateRun
  }>(`/generate/runs/${id}`)
  return {
    run: data?.run ?? ({} as GenerateRun),
    candidates: data?.items ?? [],
  }
}

/** 候选图完整 URL（后端给的是 /api/... 相对路径，w>0 时请求缩略图） */
export function candidateUrl(base: string, url: string, width = 0): string {
  const path = typeof url === 'string' && url ? url : ''
  if (!path) return ''
  const withHost = /^https?:\/\//i.test(path) ? path : `${base}${path}`
  return width > 0 ? `${withHost}?w=${width}` : withHost
}

/** 从 URL 下载并入库（分享文本链接时用） */
export async function importInspirationFromUrl(url: string): Promise<Inspiration> {
  const { data } = await apiClient.post<Inspiration>('/inspirations/from-url', { url })
  return data
}

/** 视频关键帧（详情页用）：与 web/src/api/keyframes.ts 同一契约 */
export interface KeyframeTag {
  name: string
  category: string
  confidence: number
}

export interface KeyframeItem {
  name: string
  /** 相对路径（/api/files/keyframes/...），展示时拼 apiBaseUrl */
  url: string
  timestamp_seconds: number | null
  in_analysis: boolean
  analysis_frame_index: number | null
  analysis_status: 'success' | 'failed' | null
  tags: KeyframeTag[]
  error?: string | null
}

export interface KeyframeAnalysisInfo {
  log_id: number
  model_name: string
  created_at: string | null
  duration_seconds: number | null
  frame_count: number
  success_count: number
  failed_count: number
}

export interface KeyframesOut {
  inspiration_id: string
  media_type: string
  count: number
  frames: string[]
  duration_seconds?: number | null
  items?: KeyframeItem[]
  analysis?: KeyframeAnalysisInfo | null
}

/** 视频关键帧（首次访问后端懒提取，可能稍慢；非视频返回空 frames） */
export async function fetchKeyframes(inspirationId: string): Promise<KeyframesOut> {
  const { data } = await apiClient.get<KeyframesOut>(`/files/keyframes/${inspirationId}`)
  return data
}

/** 小红书采集（Spider_XHS）：环境状态（GET /api/spider-xhs/status） */
export interface SpiderXhsStatus {
  available: boolean
  reasons: string[]
  warnings: string[]
  dir?: string
  python?: string | null
  cookie_ok?: boolean
  node_ok?: boolean
}

export async function fetchSpiderXhsStatus(): Promise<SpiderXhsStatus> {
  const { data } = await apiClient.get<SpiderXhsStatus>('/spider-xhs/status')
  return data
}

/** 小红书采集提交载荷（与 backend/app/schemas/spider_xhs.py 对齐） */
export interface SpiderXhsFetchRequest {
  mode: 'note' | 'search' | 'user' | 'likes' | 'collects'
  query?: string
  url?: string
  limit?: number
}

export interface SpiderXhsFetchResult {
  task_id: number
  status: string
  message: string
}

export async function submitSpiderXhsFetch(
  payload: SpiderXhsFetchRequest,
): Promise<SpiderXhsFetchResult> {
  const { data } = await apiClient.post<SpiderXhsFetchResult>('/spider-xhs/fetch', payload)
  return data
}
