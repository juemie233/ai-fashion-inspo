/** 收藏合集内容区：筛选/排序状态、分页与内容加载。 */

import { computed, onUnmounted, ref, type ComputedRef, type Ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { fetchCollectionInspirations, type CollectionOut } from '@/api/collections'
import {
  MEDIA_OPTIONS,
  QUALITY_OPTIONS,
  RATING_OPTIONS,
  buildCollectionContentParams,
  contentSortLabel as formatContentSortLabel,
  contentSortOptionsFor,
  defaultContentSort,
  isContentFilterActive,
  type ContentFilterState,
  type ContentMedia,
  type ContentQuality,
  type ContentRatingMin,
  type ContentSort,
} from '@/components/collection/contentFilters'
import { getApiErrorMessage } from '@/utils/apiError'
import type { InspirationOut } from '@/api/inspirations'

interface CollectionContentOptions {
  currentId: Ref<number | null>
  current: ComputedRef<CollectionOut | null>
  /** 离开手动顺序时通知排序编辑模式退出（由 useCollectionItemOrdering 提供）。 */
  onLeaveOrdering?: () => void
}

/** 合集内容区状态与加载。 */
export function useCollectionContent(options: CollectionContentOptions) {
  const items = ref<InspirationOut[]>([])
  const total = ref(0)
  const page = ref(1)
  const pageSize = ref(50)
  const contentLoading = ref(false)

  const contentKeyword = ref('')
  const contentMedia = ref<ContentMedia>('')
  const contentQuality = ref<ContentQuality>('')
  const contentRatingMin = ref<ContentRatingMin>('')
  const contentFavoriteOnly = ref(false)
  const contentSort = ref<ContentSort>('manual')
  let keywordTimer: ReturnType<typeof setTimeout> | null = null

  const mediaOptions = MEDIA_OPTIONS
  const qualityOptions = QUALITY_OPTIONS
  const ratingOptions = RATING_OPTIONS
  const contentSortOptions = computed(() =>
    contentSortOptionsFor(options.current.value?.kind ?? null),
  )
  const contentSortLabel = computed(() => formatContentSortLabel(contentSort.value))
  const canEditOrder = computed(
    () => options.current.value?.kind === 'manual' && contentSort.value === 'manual',
  )
  const canHoldMaterials = computed(
    () => options.current.value?.kind === 'manual' || Boolean(options.current.value?.semi_manual),
  )

  function currentContentFilterState(): ContentFilterState {
    return {
      keyword: contentKeyword.value,
      mediaType: contentMedia.value,
      quality: contentQuality.value,
      ratingMin: contentRatingMin.value,
      favoriteOnly: contentFavoriteOnly.value,
      sort: contentSort.value,
    }
  }

  const contentFiltersActive = computed(() => isContentFilterActive(currentContentFilterState()))

  function defaultSortForCurrent(): ContentSort {
    return defaultContentSort(options.current.value?.kind)
  }

  const clearKeywordTimer = () => {
    if (keywordTimer !== null) {
      clearTimeout(keywordTimer)
      keywordTimer = null
    }
  }

  function resetContentFilters(): void {
    clearKeywordTimer()
    contentKeyword.value = ''
    contentMedia.value = ''
    contentQuality.value = ''
    contentRatingMin.value = ''
    contentFavoriteOnly.value = false
    contentSort.value = defaultSortForCurrent()
  }

  function onKeywordInput(value: string): void {
    contentKeyword.value = value
    clearKeywordTimer()
    keywordTimer = setTimeout(() => {
      keywordTimer = null
      page.value = 1
      void loadContent()
    }, 300)
  }

  function onContentFilterChange(): void {
    page.value = 1
    if (contentSort.value !== 'manual') options.onLeaveOrdering?.()
    void loadContent()
  }

  function onContentSortChange(value: unknown): void {
    const next = String(value ?? '')
    if (next === 'manual' && options.current.value?.kind === 'smart') {
      contentSort.value = defaultSortForCurrent()
      onContentFilterChange()
      return
    }
    contentSort.value = (next || defaultSortForCurrent()) as ContentSort
    onContentFilterChange()
  }

  function clearContentFilters(): void {
    resetContentFilters()
    page.value = 1
    void loadContent()
  }

  async function loadContent(): Promise<void> {
    if (options.currentId.value === null) {
      items.value = []
      total.value = 0
      return
    }
    contentLoading.value = true
    try {
      const params = buildCollectionContentParams(
        currentContentFilterState(),
        page.value,
        pageSize.value,
      )
      const data = await fetchCollectionInspirations(options.currentId.value, params)
      items.value = data.items
      total.value = data.total
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载合集内容失败'))
    } finally {
      contentLoading.value = false
    }
  }

  onUnmounted(clearKeywordTimer)

  return {
    items,
    total,
    page,
    pageSize,
    contentLoading,
    contentKeyword,
    contentMedia,
    contentQuality,
    contentRatingMin,
    contentFavoriteOnly,
    contentSort,
    mediaOptions,
    qualityOptions,
    ratingOptions,
    contentSortOptions,
    contentSortLabel,
    canEditOrder,
    canHoldMaterials,
    contentFiltersActive,
    resetContentFilters,
    onKeywordInput,
    onContentFilterChange,
    onContentSortChange,
    clearContentFilters,
    loadContent,
  }
}
