/** 灵感素材状态管理（Zustand）。 */

import { create } from 'zustand'
import {
  apiClient,
  batchFavorite as apiBatchFavorite,
  batchTrash as apiBatchTrash,
  fetchInspirationPage,
  getApiBaseUrl,
  rateInspiration,
  loadApiBaseUrl,
  loadApiKey,
  uploadInspirationImage,
  type Inspiration,
  type ListFilter,
  type SortKey,
} from '../services/api'
import { mergeRatingFilter, type RatingFilterKey } from '../utils/rating'
import { mergeSourceFilter, type SourceFilterKey } from '../utils/sourceFilter'
import { logger } from '../utils/logger'

interface InspirationState {
  items: Inspiration[]
  total: number
  page: number
  loading: boolean
  /** 列表加载错误（首屏失败时页面渲染错误态；有数据时为行内提示） */
  error: string | null
  apiBaseUrl: string
  /** 收藏变更版本号：搜索/合集详情等本地列表据此在回到页面时刷新 */
  favoriteRevision: number

  /** App 启动初始化：从持久化存储恢复自定义后端地址并刷新数据 */
  init: () => Promise<void>
  fetchInspirations: () => Promise<void>
  fetchMore: () => Promise<void>
  /** 当前筛选条件（素材库顶部胶囊） */
  filter: ListFilter
  /** 当前排序 */
  sort: SortKey
  /** 评分筛选（与基础筛选正交，可叠加；'all' = 不限） */
  ratingFilter: RatingFilterKey
  /** 来源筛选（与基础筛选/评分筛选正交，可叠加；'all' = 不限） */
  sourceFilter: SourceFilterKey
  /** 修改筛选（整体替换条件，自动重新拉第一页） */
  setFilter: (filter: ListFilter) => Promise<void>
  /** 修改排序（自动重新拉第一页） */
  setSort: (sort: SortKey) => Promise<void>
  /** 切换评分筛选（自动重新拉第一页） */
  setRatingFilter: (key: RatingFilterKey) => Promise<void>
  /** 切换来源筛选（自动重新拉第一页） */
  setSourceFilter: (key: SourceFilterKey) => Promise<void>
  /** 单条打分：乐观更新 + 失败回滚（rating 0 = 清除评分） */
  rateItem: (id: string, rating: number) => Promise<void>
  /** 批量收藏 / 取消收藏 */
  batchFavorite: (ids: string[], isFavorite: boolean) => Promise<void>
  /** 批量移入垃圾桶（本地同步移除） */
  batchTrash: (ids: string[]) => Promise<number>
  uploadImage: (uri: string) => Promise<Inspiration>
  /** 插入一条素材到列表最前（多图上传用） */
  prependItem: (item: Inspiration) => void
  toggleFavorite: (id: string, desiredState: boolean) => Promise<void>
}

/** 列表请求序号：只有最新一次请求的响应能落地，防止快速切筛选时旧响应覆盖新列表 */
let listRequestSeq = 0

/** 收藏请求中的素材 ID：快速连点只发一次请求（2026-11-12 收藏审查 P2） */
const pendingFavoriteIds = new Set<string>()

/** 打分请求中的素材 ID：连点只发一次，避免同一条素材的评分互相覆盖 */
const pendingRateIds = new Set<string>()

export const useInspirationStore = create<InspirationState>((set, get) => ({
  items: [],
  total: 0,
  page: 1,
  loading: false,
  error: null,
  apiBaseUrl: getApiBaseUrl(),
  favoriteRevision: 0,
  filter: {},
  sort: 'newest',
  ratingFilter: 'all',
  sourceFilter: 'all',

  /** 启动初始化：只恢复持久化地址（设置页保存的自定义地址）。
   *
   * 这里**不再**顺带拉第一页：素材库挂载时自己会拉，两处都拉就是冷启动双请求
   * （审查报告 P0-3，弱网下表现为「先空后闪」）。
   * 地址就绪由 `services/api.ts` 的请求拦截器 `ensureBaseUrl()` 保证，早发请求也不会错。
   */
  init: async () => {
    // 地址与 API Key 一起恢复：后端开了鉴权后，早于 Key 就绪的请求会 401
    const [url] = await Promise.all([loadApiBaseUrl(), loadApiKey()])
    set({ apiBaseUrl: url })
  },

  /** 加载第一页（带当前筛选与排序） */
  fetchInspirations: async () => {
    const seq = ++listRequestSeq
    const { filter, sort, ratingFilter, sourceFilter } = get()
    set({ loading: true })
    try {
      const data = await fetchInspirationPage(
        1,
        30,
        mergeSourceFilter(mergeRatingFilter(filter, ratingFilter), sourceFilter),
        sort,
      )
      if (seq !== listRequestSeq) return
      set({ items: data.items, total: data.total, page: 1, error: null })
    } catch (e) {
      if (seq === listRequestSeq) {
        logger.error('加载素材失败', e)
        // 断网/后端没启动时不能显示「还没有素材」：交给页面的错误态与重试按钮
        set({ error: '加载失败，请检查网络或后端服务' })
      }
    } finally {
      // 只有最新请求能收尾；旧请求不要提前把 loading 关掉
      if (seq === listRequestSeq) set({ loading: false })
    }
  },

  /** 切换筛选：整体替换条件后重拉第一页（胶囊是互斥的，合并会残留上一个条件） */
  setFilter: async (filter: ListFilter) => {
    set({ filter, items: [], page: 1, error: null })
    await get().fetchInspirations()
  },

  /** 切换排序：更新后重拉第一页 */
  setSort: async (sort: SortKey) => {
    set({ sort, items: [], page: 1, error: null })
    await get().fetchInspirations()
  },

  /** 切换评分筛选：与基础筛选叠加（互不覆盖），重拉第一页 */
  setRatingFilter: async (ratingFilter: RatingFilterKey) => {
    set({ ratingFilter, items: [], page: 1, error: null })
    await get().fetchInspirations()
  },

  /** 切换来源筛选：与基础筛选、评分筛选叠加（互不覆盖），重拉第一页 */
  setSourceFilter: async (sourceFilter: SourceFilterKey) => {
    set({ sourceFilter, items: [], page: 1, error: null })
    await get().fetchInspirations()
  },

  /** 单条打分：先乐观更新，失败回滚并把异常抛给调用方（详情页要提示用户） */
  rateItem: async (id: string, rating: number) => {
    if (pendingRateIds.has(id)) return
    pendingRateIds.add(id)
    const before = get().items.find((i) => i.id === id)?.rating ?? 0
    set((state) => ({
      items: state.items.map((i) => (i.id === id ? { ...i, rating } : i)),
    }))
    try {
      await rateInspiration(id, rating)
      // 评分会影响「评分排序」和搜索结果：递增版本让本地列表回到页面时刷新
      set((state) => ({ favoriteRevision: state.favoriteRevision + 1 }))
    } catch (error) {
      set((state) => ({
        items: state.items.map((i) => (i.id === id ? { ...i, rating: before } : i)),
      }))
      throw error
    } finally {
      pendingRateIds.delete(id)
    }
  },

  /** 批量收藏 / 取消收藏：按 updated 校正本地；仅收藏筛选下取消后重拉收敛 */
  batchFavorite: async (ids: string[], isFavorite: boolean) => {
    const result = await apiBatchFavorite(ids, isFavorite)
    const updated = result.updated ?? ids.length
    const { filter } = get()
    // 仅收藏筛选下取消：列表必须重新收敛（分页 offset 也随之重算）
    if (filter.is_favorite && !isFavorite) {
      await get().fetchInspirations()
      set((state) => ({ favoriteRevision: state.favoriteRevision + 1 }))
      return
    }
    // 后端可能只更新部分（已删除/不存在），不要盲目把所有选中项改成目标值
    if (updated !== ids.length) {
      await get().fetchInspirations()
      set((state) => ({ favoriteRevision: state.favoriteRevision + 1 }))
      return
    }
    const idSet = new Set(ids)
    set((state) => ({
      items: state.items.map((i) =>
        idSet.has(i.id) ? { ...i, is_favorite: isFavorite } : i
      ),
      favoriteRevision: state.favoriteRevision + 1,
    }))
  },

  /** 批量移入垃圾桶：返回成功条数，本地移除 */
  batchTrash: async (ids: string[]) => {
    const result = await apiBatchTrash(ids)
    const trashed = result.trashed ?? ids.length
    const skipped = result.skipped ?? 0
    // 后端可能只成功一部分（已删除/不存在）；本地不能把所有请求 ID 都移掉，
    // 否则用户会在列表里看不到实际仍在库里的素材。部分成功时直接重拉第一页。
    if (skipped > 0 || trashed !== ids.length) {
      await get().fetchInspirations()
      return trashed
    }
    set((state) => ({
      items: state.items.filter((i) => !ids.includes(i.id)),
      total: Math.max(0, state.total - trashed),
    }))
    return trashed
  },

  /** 加载更多（无限滚动） */
  fetchMore: async () => {
    const { loading, page, items, total } = get()
    if (loading || items.length >= total) return

    const seq = ++listRequestSeq
    set({ loading: true })
    try {
      const { filter, sort, ratingFilter, sourceFilter } = get()
      const data = await fetchInspirationPage(
        page + 1,
        30,
        mergeSourceFilter(mergeRatingFilter(filter, ratingFilter), sourceFilter),
        sort,
      )
      if (seq !== listRequestSeq) return
      // 用函数式更新基于最新 state 拼接：期间被批量移入垃圾桶的素材不会被旧快照带回来
      set((state) => ({
        items: [...state.items, ...data.items],
        total: data.total,
        page: page + 1,
      }))
    } catch (e) {
      if (seq === listRequestSeq) {
        logger.error('加载更多失败', e)
        // 已有数据时不清空列表，只标记错误（页面用行内提示）
        set({ error: '加载更多失败，请下拉重试' })
      }
    } finally {
      if (seq === listRequestSeq) set({ loading: false })
    }
  },

  /** 上传单张图片（multipart 逻辑收敛在 services/api.ts） */
  uploadImage: async (uri: string) => {
    const data = await uploadInspirationImage(uri)

    // 插入到列表最前面
    set((state) => ({
      items: [data, ...state.items],
      total: state.total + 1,
    }))

    return data
  },

  /** 把一条新素材插到列表最前（多图上传逐张完成后调用） */
  prependItem: (item: Inspiration) => {
    set((state) => ({ items: [item, ...state.items], total: state.total + 1 }))
  },

  /** 切换收藏：显式传入目标状态；仅收藏筛选下取消立即移除并修正 total；防连点 */
  toggleFavorite: async (id: string, desiredState: boolean) => {
    if (pendingFavoriteIds.has(id)) return
    pendingFavoriteIds.add(id)
    try {
      await apiClient.patch(`/inspirations/${id}`, { is_favorite: desiredState })

      const { filter } = get()
      if (filter.is_favorite && !desiredState) {
        set((state) => ({
          items: state.items.filter((i) => i.id !== id),
          total: Math.max(0, state.total - 1),
          favoriteRevision: state.favoriteRevision + 1,
        }))
        return
      }
      set((state) => ({
        items: state.items.map((i) =>
          i.id === id ? { ...i, is_favorite: desiredState } : i
        ),
        favoriteRevision: state.favoriteRevision + 1,
      }))
    } finally {
      pendingFavoriteIds.delete(id)
    }
  },
}))

export type { Inspiration }
