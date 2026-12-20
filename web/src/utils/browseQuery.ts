/** 素材库列表请求参数的统一构建：从 URL query / 筛选状态映射到后端参数。
 *
 * HomeView 与 DetailView（上一张/下一张浏览上下文）共用本函数，
 * 保证「详情页看到的相邻素材」与「列表页进入时的筛选排序」完全一致。
 */

/** 素材库默认排序 */
export const DEFAULT_BROWSE_SORT = 'newest'

/** 后端 /api/inspirations 支持的排序枚举（与前端 sortOptions 保持一致） */
export const BROWSE_SORT_VALUES = [
  'newest',
  'oldest',
  'updated',
  'largest',
  'tag_count',
  'random',
  'rating',
  'rating_asc',
  'unrated_first',
] as const

export type BrowseSort = (typeof BROWSE_SORT_VALUES)[number]

/** 排序偏好持久化 key（与 HomeView 共用） */
export const SORT_STORAGE_KEY = 'masonry-sort'

/** 媒体类型偏好持久化 key（复用 HomeView 的媒体筛选） */
export const MEDIA_STORAGE_KEY = 'masonry-media'

/** 每页数量偏好持久化 key（与 HomeView 共用） */
export const PAGE_SIZE_STORAGE_KEY = 'masonry-page-size'

/** 素材库定位跳转的 URL query 参数名（如 /?focus=id1,id2） */
export const FOCUS_QUERY_KEY = 'focus'

/**
 * 取出路由 query 值的字符串形态：重复 query 参数在 vue-router 中是数组，
 * 只取第一个字符串；非字符串一律返回空串，避免数组/对象被当作字符串下发。
 */
export function firstQueryString(value: unknown): string {
  if (typeof value === 'string') return value
  if (Array.isArray(value) && typeof value[0] === 'string') return value[0]
  return ''
}

/** 校验并归一化排序值；非法值回退默认排序，避免把脏值发给后端触发 422 */
export function normalizeBrowseSort(value: unknown): BrowseSort {
  return BROWSE_SORT_VALUES.includes(value as BrowseSort)
    ? (value as BrowseSort)
    : DEFAULT_BROWSE_SORT
}

/** 校验并归一化 URL 页码：仅接受正整数，其余（负数/非数字/0）回退 1 */
export function parseBrowsePage(value: unknown): number {
  const raw = typeof value === 'number' ? value : firstQueryString(value).trim()
  if (raw === '') return 1
  const n = typeof raw === 'number' ? raw : Number(raw)
  if (!Number.isInteger(n) || n < 1) return 1
  return n
}

/** 校验随机排序种子（字母数字/下划线/连字符，1~64 字符），非法返回空串 */
export function normalizeRandomSeed(value: unknown): string {
  const s = firstQueryString(value).trim()
  return /^[A-Za-z0-9_-]{1,64}$/.test(s) ? s : ''
}

/**
 * 解析素材库定位跳转参数：逗号分隔的素材 ID 列表 → 去空后的数组。
 *
 * 供 HomeView 从 URL query 恢复「定位模式」，供 AdminPhoneCrop 构造跳转链接。
 */
export function parseFocusIds(query: Record<string, unknown>): string[] {
  const raw = query[FOCUS_QUERY_KEY]
  if (typeof raw !== 'string' || !raw.trim()) return []
  return raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
}

/** 读取本地持久化的排序偏好，非法值回退 newest */
export function storedBrowseSort(): string {
  return normalizeBrowseSort(localStorage.getItem(SORT_STORAGE_KEY))
}

/** 读取本地持久化的媒体筛选偏好（all/image/video），非法值回退 all。 */
export function storedBrowseMedia(): string {
  const value = localStorage.getItem(MEDIA_STORAGE_KEY)
  return value === 'image' || value === 'video' || value === 'all' ? value : 'all'
}

/** 读取本地持久化的每页数量，缺省 50 */
export function storedBrowsePageSize(): number {
  const n = parseInt(localStorage.getItem(PAGE_SIZE_STORAGE_KEY) || '', 10)
  // 有效值夹在 [1, 200]：避免本地存储被篡改后请求超大分页
  return Number.isFinite(n) && n > 0 ? Math.min(Math.max(n, 1), 200) : 50
}

/**
 * 将筛选状态映射为素材库列表请求参数。
 *
 * 参数:
 *     state: 筛选状态（URL query 或页面筛选 ref 的当前值）
 *     page: 页码（从 1 开始）
 *     size: 每页数量
 */
export function buildBrowseParams(state: Record<string, any>, page: number, size: number) {
  // 定位模式（/?focus=id1,id2）：与 HomeView 定位请求口径一致，只按 ID 精确展示，
  // 忽略其余筛选；详情页「上一张/下一张」重建上下文时也不会丢掉定位子集。
  const focusIds = parseFocusIds({ focus: firstQueryString(state.focus) })
  if (focusIds.length > 0) {
    return { page, size, ids: focusIds.join(',') }
  }

  const source = firstQueryString(state.source)
  const media = firstQueryString(state.media)
  const status = firstQueryString(state.status)
  const quality = firstQueryString(state.quality)
  const color = firstQueryString(state.color)
  const tags = firstQueryString(state.tags)
  const dateFrom = firstQueryString(state.date_from)
  const dateTo = firstQueryString(state.date_to)
  const ids = firstQueryString(state.ids)
  const ratingRaw = firstQueryString(state.rating_min)
  const rating = ratingRaw ? Number(ratingRaw) : undefined
  const runRaw = firstQueryString(state.run_id)
  const runId = runRaw ? Number(runRaw) : undefined
  const seed = normalizeRandomSeed(state.seed)

  return {
    page,
    size,
    source_type: source && source !== 'all' ? source : undefined,
    media_type: media && media !== 'all' ? media : undefined,
    is_favorite: status === 'favorites' ? true : undefined,
    analysis_status: status === 'done' || status === 'pending' ? status : undefined,
    tag_status: status === 'untagged' ? 'untagged' : undefined,
    quality_status: quality && quality !== 'all' && quality !== 'ai' ? quality : undefined,
    is_ai_generated: quality === 'ai' ? true : undefined,
    include_tags: tags || undefined,
    dominant_color: color || undefined,
    date_from: dateFrom || undefined,
    date_to: dateTo || undefined,
    ids: ids || undefined,
    rating_min: rating !== undefined && Number.isFinite(rating) ? rating : undefined,
    // 出图批次反查（生成历史「已入库 N 张」点进来）：只看该批入库的素材
    generation_run_id: runId !== undefined && Number.isFinite(runId) ? runId : undefined,
    // 随机排序种子：同一 seed 翻页稳定，避免重复/漏项
    random_seed: seed || undefined,
    sort: normalizeBrowseSort(state.sort || storedBrowseSort()),
  }
}
