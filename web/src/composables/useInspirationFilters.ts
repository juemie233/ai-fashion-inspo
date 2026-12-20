/** 素材库筛选域：筛选状态、选项配置、定位模式与快捷入口。
 *
 * 为什么单独抽出：首页（HomeView）把「筛选状态 + 选项 + setter」和「分页 /
 * 数据加载 / 合集 / 垃圾桶 / 质量审核 / 批量选择」混在一个 1027 行的视图里。
 * 这里只搬筛选这一条链路（含定位模式与主色调选项的加载），分页与数据加载仍留在
 * 视图——它们是「查询 → 拉数据 + 滚动」的编排，与 store 绑得更紧。
 *
 * 跨域依赖以回调注入（与 useAnalysisQueue / useF2Import 等 composable 的既有做法一致）：
 *   - reloadFirstPage：任一筛选/排序变更后退出定位、回第一页、重新加载并同步 URL
 *   - loadPage：退出定位模式时按指定页加载
 */

import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { fetchDominantColors, type DominantColorItem } from '@/api/inspirations'
import { useTagsStore } from '@/stores/tags'
import { buildSourceOptions } from '@/utils/sourceLabel'
import { hasActiveFilters, type BrowseFilterState } from '@/utils/collectionQuery'
import {
  firstQueryString,
  MEDIA_STORAGE_KEY,
  normalizeBrowseSort,
  normalizeRandomSeed,
  parseFocusIds,
  storedBrowseMedia,
  storedBrowseSort,
} from '@/utils/browseQuery'

export type SourceFilter =
  | 'all'
  | 'manual_upload'
  | 'scraper'
  | 'xiaohongshu'
  | 'douyin'
  | 'browser_extension'
  | 'generated'
  | 'batch_import'
  | 'url_import'
export type MediaFilter = 'all' | 'image' | 'video'
export type StatusFilter = 'all' | 'done' | 'pending' | 'untagged' | 'favorites'
export type QualityFilter = 'all' | 'pending' | 'approved' | 'rejected' | 'ai'
export type SortMode =
  | 'newest'
  | 'oldest'
  | 'updated'
  | 'largest'
  | 'tag_count'
  | 'random'
  | 'rating'
  | 'rating_asc'
  | 'unrated_first'

const MEDIA_FILTER_VALUES: readonly MediaFilter[] = ['all', 'image', 'video']
const STATUS_FILTER_VALUES: readonly StatusFilter[] = [
  'all',
  'done',
  'pending',
  'untagged',
  'favorites',
]
const QUALITY_FILTER_VALUES: readonly QualityFilter[] = [
  'all',
  'pending',
  'approved',
  'rejected',
  'ai',
]
const RATING_FILTER_VALUES = new Set(['', '1', '2', '3', '4', '5'])
const COLOR_HEX_RE = /^#[0-9a-fA-F]{3,8}$/
const RUN_ID_RE = /^\d{1,18}$/

function makeRandomSeed(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

export interface UseInspirationFiltersOptions {
  /** 任一筛选/排序变更后：退出定位模式、回第一页、重新加载并同步 URL */
  reloadFirstPage: () => void
  /** 退出定位模式时按指定页加载 */
  loadPage: (page: number) => void
}

export function useInspirationFilters(options: UseInspirationFiltersOptions) {
  const route = useRoute()
  const tagsStore = useTagsStore()

  // ── 筛选选项配置 ──
  // 来源选项由 sourceLabel.ts 统一生成（新增来源类型只改一处）
  const sourceOptions = buildSourceOptions('all').map((o) => ({
    ...o,
    value: o.value as SourceFilter,
  }))
  const validSources = new Set<string>(sourceOptions.map((o) => o.value))

  // ── 筛选状态（从 URL query 初始化，非法值一律回退默认值，避免把脏参数发给后端 422）──
  const rawSource = firstQueryString(route.query.source)
  const sourceFilter = ref<SourceFilter>(
    validSources.has(rawSource) ? (rawSource as SourceFilter) : 'all',
  )
  const rawMedia = firstQueryString(route.query.media)
  const mediaFilter = ref<MediaFilter>(
    (MEDIA_FILTER_VALUES as readonly string[]).includes(rawMedia)
      ? (rawMedia as MediaFilter)
      : (storedBrowseMedia() as MediaFilter),
  )
  const rawStatus = firstQueryString(route.query.status)
  const statusFilter = ref<StatusFilter>(
    (STATUS_FILTER_VALUES as readonly string[]).includes(rawStatus)
      ? (rawStatus as StatusFilter)
      : 'all',
  )
  const rawQuality = firstQueryString(route.query.quality)
  const qualityFilter = ref<QualityFilter>(
    (QUALITY_FILTER_VALUES as readonly string[]).includes(rawQuality)
      ? (rawQuality as QualityFilter)
      : 'all',
  )
  const rawSort = firstQueryString(route.query.sort)
  const sortMode = ref<SortMode>(normalizeBrowseSort(rawSort || storedBrowseSort()) as SortMode)
  const rawSeed = normalizeRandomSeed(route.query.seed)
  const randomSeed = ref<string>(sortMode.value === 'random' ? rawSeed || makeRandomSeed() : '')

  // 持久化浏览模式（排序，含「随机」）：刷新或再次进入素材库时保持上次的选择
  watch(sortMode, (v) => {
    localStorage.setItem('masonry-sort', v)
    if (v === 'random') {
      if (!randomSeed.value) randomSeed.value = makeRandomSeed()
    } else {
      randomSeed.value = ''
    }
  })

  // 媒体类型偏好同样持久化：选择「图片」+「随机」后，新打开 / 刷新素材库仍保持
  // 图片随机浏览（此前只记录了排序，媒体类型回落 all 导致随机浏览混入视频）。
  // URL 显式带 media 时（分享/定位链接）优先用 URL，不会被本地偏好覆盖。
  watch(mediaFilter, (v) => {
    localStorage.setItem(MEDIA_STORAGE_KEY, v)
  })

  // ── 定位模式（裁剪跳过素材跳转）：/ ?focus=id1,id2 ──
  // 从 URL query 恢复待定位素材 ID；定位期间列表仅展示这些素材并高亮，
  // 修改任何筛选/排序会退出定位模式，回到完整列表。
  const focusedIds = ref<string[]>(parseFocusIds(route.query))

  /** 定位模式入口：重置筛选状态，仅按 ID 精确展示被定位的素材 */
  function resetFiltersForFocus() {
    sourceFilter.value = 'all'
    mediaFilter.value = 'all'
    statusFilter.value = 'all'
    qualityFilter.value = 'all'
    selectedTags.value = []
    colorFilter.value = ''
    ratingMin.value = ''
    generationRunId.value = ''
    randomSeed.value = ''
    sortMode.value = 'newest'
  }

  /** 清除定位，回到完整列表 */
  function clearFocus() {
    if (focusedIds.value.length === 0) return
    focusedIds.value = []
    options.loadPage(1)
  }

  // 同路由内 focus 参数变化（如从其他页面再次跳转定位）：重新进入定位模式
  watch(
    () => route.query.focus,
    (v) => {
      const ids = typeof v === 'string' ? parseFocusIds({ focus: v }) : []
      if (ids.join(',') === focusedIds.value.join(',')) return
      focusedIds.value = ids
      if (ids.length > 0) {
        resetFiltersForFocus()
        options.loadPage(1)
      } else {
        options.loadPage(1)
      }
    },
  )

  // ── 标签筛选 ──
  // 从 URL query 恢复（逗号分隔），刷新/详情返回时保持
  const selectedTags = ref<string[]>(
    Array.from(
      new Set(
        firstQueryString(route.query.tags)
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean),
      ),
    ),
  )
  // 标签下拉：按类别分组，支持搜索与多选
  const tagFilterOptions = computed(() =>
    tagsStore.groups.map((g) => ({
      // Arco Select 的分组项要求 { isGroup: true, options }；旧的 type/children
      // 不会被识别为分组，下拉只会显示类别名，标签本身无法选择。
      isGroup: true as const,
      label: tagsStore.getCategoryLabel(g.category),
      options: g.tags.map((t) => ({ label: t.name, value: t.name })),
    })),
  )
  /** 全部已有标签名（供批量加标签候选，避免重复录入） */
  const allTagNames = computed(() => tagsStore.groups.flatMap((g) => g.tags.map((t) => t.name)))

  // ── 颜色筛选 ──
  // 从 URL query 恢复选中的主色调（hex），非法值忽略，刷新/详情返回时保持
  const rawColor = firstQueryString(route.query.color)
  const colorFilter = ref<string>(COLOR_HEX_RE.test(rawColor) ? rawColor : '')
  /** 库内实际出现的主色调（数据驱动，避免硬编码可能不存在的色板） */
  const dominantColors = ref<DominantColorItem[]>([])

  // ── 评分筛选 ──
  // 从 URL query 恢复（rating >= 指定值），非 1~5 的值忽略
  const rawRating = firstQueryString(route.query.rating_min)
  const ratingMin = ref<string>(RATING_FILTER_VALUES.has(rawRating) ? rawRating : '')

  // ── 出图批次筛选（B5：从生成历史「已入库 N 张」点进来）──
  // 只展示某个出图批次入库的素材；非数字/过长值忽略
  const rawRunId = firstQueryString(route.query.run_id)
  const generationRunId = ref<string>(RUN_ID_RE.test(rawRunId) ? rawRunId : '')

  async function loadDominantColors() {
    try {
      dominantColors.value = await fetchDominantColors(30)
    } catch {
      dominantColors.value = []
    }
  }

  // ── 筛选选项配置 ──
  const mediaOptions: { label: string; value: MediaFilter }[] = [
    { label: '全部', value: 'all' },
    { label: '图片', value: 'image' },
    { label: '视频', value: 'video' },
  ]

  const statusOptions: { label: string; value: StatusFilter }[] = [
    { label: '全部状态', value: 'all' },
    { label: '已分析', value: 'done' },
    { label: '未分析', value: 'pending' },
    { label: '无标签', value: 'untagged' },
    { label: '仅收藏', value: 'favorites' },
  ]

  const qualityOptions: { label: string; value: QualityFilter }[] = [
    { label: '全部审核', value: 'all' },
    { label: '待审核', value: 'pending' },
    { label: '已通过', value: 'approved' },
    { label: '已拒绝', value: 'rejected' },
    { label: 'AI 标记', value: 'ai' },
  ]

  const sortOptions: { label: string; value: SortMode }[] = [
    { label: '最新在前', value: 'newest' },
    { label: '最旧在前', value: 'oldest' },
    { label: '最近更新', value: 'updated' },
    { label: '评分最高', value: 'rating' },
    { label: '评分最低（仅已评分）', value: 'rating_asc' },
    { label: '未评分优先', value: 'unrated_first' },
    { label: '文件最大', value: 'largest' },
    { label: '标签最多', value: 'tag_count' },
    { label: '随机', value: 'random' },
  ]

  /** 评分筛选选项（rating >= 指定值） */
  const ratingOptions: { label: string; value: string }[] = [
    { label: '全部评分', value: '' },
    { label: '≥1 星', value: '1' },
    { label: '≥2 星', value: '2' },
    { label: '≥3 星', value: '3' },
    { label: '≥4 星', value: '4' },
    { label: '5 星', value: '5' },
  ]

  // ── 筛选/排序快捷入口 ──
  // 模板事件统一走函数：内联多语句表达式（a = b; fn()）会被格式化工具拆成
  // 换行形式导致 Vue 模板编译失败，故全部收敛为具名函数。

  function setSourceFilter(v: SourceFilter) {
    sourceFilter.value = v
    options.reloadFirstPage()
  }

  function setMediaFilter(v: MediaFilter) {
    mediaFilter.value = v
    options.reloadFirstPage()
  }

  function setStatusFilter(v: StatusFilter) {
    statusFilter.value = v
    options.reloadFirstPage()
  }

  function setQualityFilter(v: QualityFilter) {
    qualityFilter.value = v
    options.reloadFirstPage()
  }

  function setColorFilter(v: string) {
    colorFilter.value = v
    options.reloadFirstPage()
  }

  function setSortMode(v: SortMode) {
    sortMode.value = v
    if (v === 'random') {
      ensureRandomSeed()
    } else {
      randomSeed.value = ''
    }
    options.reloadFirstPage()
  }

  function setRatingMin(v: string) {
    ratingMin.value = RATING_FILTER_VALUES.has(v) ? v : ''
    options.reloadFirstPage()
  }

  /** 随机排序进入时确保有种子（HomeView 在筛选变更同步取参数前调用） */
  function ensureRandomSeed(): string {
    if (sortMode.value === 'random' && !randomSeed.value) {
      randomSeed.value = makeRandomSeed()
    }
    return randomSeed.value
  }

  /** 换一批：生成新种子并返回，供随机模式刷新当前页 */
  function regenerateRandomSeed(): string {
    randomSeed.value = makeRandomSeed()
    return randomSeed.value
  }

  /** 移除单个标签筛选 */
  function removeTagFilter(tag: string) {
    selectedTags.value = selectedTags.value.filter((t) => t !== tag)
    options.reloadFirstPage()
  }

  /** 清除全部筛选（不含定位模式） */
  function clearAllFilters() {
    sourceFilter.value = 'all'
    mediaFilter.value = 'all'
    statusFilter.value = 'all'
    qualityFilter.value = 'all'
    selectedTags.value = []
    colorFilter.value = ''
    ratingMin.value = ''
    generationRunId.value = ''
    randomSeed.value = ''
    sortMode.value = 'newest'
    options.reloadFirstPage()
  }

  /** 当前筛选是否含实质条件（无条件下保存=动态全库合集，需二次确认） */
  const filtersActive = computed(() =>
    hasActiveFilters({
      source: sourceFilter.value,
      media: mediaFilter.value,
      status: statusFilter.value,
      quality: qualityFilter.value,
      tags: selectedTags.value,
      color: colorFilter.value,
      ratingMin: ratingMin.value,
      keyword: '',
    } satisfies BrowseFilterState),
  )

  return {
    sourceFilter,
    mediaFilter,
    statusFilter,
    qualityFilter,
    colorFilter,
    sortMode,
    ratingMin,
    generationRunId,
    randomSeed,
    selectedTags,
    focusedIds,
    dominantColors,
    tagFilterOptions,
    allTagNames,
    sourceOptions,
    mediaOptions,
    statusOptions,
    qualityOptions,
    sortOptions,
    ratingOptions,
    filtersActive,
    loadDominantColors,
    resetFiltersForFocus,
    clearFocus,
    setSourceFilter,
    setMediaFilter,
    setStatusFilter,
    setQualityFilter,
    setColorFilter,
    setSortMode,
    setRatingMin,
    ensureRandomSeed,
    regenerateRandomSeed,
    removeTagFilter,
    clearAllFilters,
  }
}
