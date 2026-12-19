/** Spider_XHS 采集结果浏览与审查：按任务批次清单拉取素材，支持筛选、勾选、
 * 移入垃圾桶、提交质量审核，以及把已通过质量审查的素材提交 AI 标签分析。
 *
 * 质量门禁由前端展示 + 后端双重保证：前端只把已通过项传给分析接口，后端仍会
 * 按 quality_status 再次过滤，避免绕过采集历史直接请求。
 */

import { computed, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { toggleAllInSet, toggleInSet } from '@/utils/setOps'
import { getApiErrorMessage } from '@/utils/apiError'
import { batchTrash, type TrashReason } from '@/api/inspirations'
import {
  fetchSpiderXhsTaskResults,
  startSpiderXhsTaskAnalyze,
  startSpiderXhsTaskQualityCheck,
} from '@/api/scraper'
import type {
  SpiderXhsResultCounts,
  SpiderXhsResultItem,
  SpiderXhsResultTaskBrief,
  SpiderXhsTaskActionResult,
  SpiderXhsTaskResultsResponse,
} from '@/types/scraper'

export type SpiderXhsResultFilter = 'all' | SpiderXhsResultItem['state']

const PAGE_SIZE = 60
const EMPTY_COUNTS: SpiderXhsResultCounts = {
  total: 0,
  live: 0,
  trash: 0,
  gone: 0,
  pending: 0,
  approved: 0,
  rejected: 0,
}

export function useSpiderXhsResults() {
  const openTaskId = ref<number | null>(null)
  const task = ref<SpiderXhsResultTaskBrief | null>(null)
  const batchId = ref('')
  const items = ref<SpiderXhsResultItem[]>([])
  const total = ref(0)
  const counts = ref<SpiderXhsResultCounts>({ ...EMPTY_COUNTS })
  const authors = ref<{ name: string; count: number }[]>([])
  const filter = ref<SpiderXhsResultFilter>('all')
  const authorFilter = ref('')
  const loading = ref(false)
  const error = ref<string | null>(null)
  const acting = ref(false)
  const selectedIds = ref<Set<string>>(new Set())

  let page = 1
  const hasMore = computed(() => items.value.length < total.value)
  const selectedItems = computed(() => items.value.filter((item) => selectedIds.value.has(item.id)))
  const selectedLive = computed(() =>
    selectedItems.value.filter((item) => item.state !== 'trash' && item.state !== 'gone'),
  )
  const selectedPending = computed(() =>
    selectedItems.value.filter((item) => item.state === 'pending'),
  )
  const selectedApproved = computed(() =>
    selectedItems.value.filter((item) => item.state === 'approved'),
  )

  async function fetchResults(taskId: number, targetPage: number, append: boolean) {
    loading.value = true
    error.value = null
    try {
      const data = await fetchSpiderXhsTaskResults<SpiderXhsTaskResultsResponse>(taskId, {
        page: targetPage,
        size: PAGE_SIZE,
        state: filter.value,
        author: authorFilter.value || undefined,
      })
      // 竞态防护：请求在途时用户切换了任务，旧响应直接丢弃
      if (openTaskId.value !== taskId) return
      const incoming = data.items || []
      if (append) {
        const existing = new Set(items.value.map((item) => item.id))
        items.value = [...items.value, ...incoming.filter((item) => !existing.has(item.id))]
      } else {
        items.value = [...incoming]
      }
      total.value = data.total || 0
      counts.value = data.counts || { ...EMPTY_COUNTS }
      authors.value = data.authors || []
      task.value = data.task || null
      batchId.value = data.batch_id || ''
      page = targetPage
    } catch (e) {
      error.value = getApiErrorMessage(e, '加载本批素材失败')
    } finally {
      loading.value = false
    }
  }

  async function open(taskId: number) {
    if (openTaskId.value === taskId) {
      close()
      return
    }
    openTaskId.value = taskId
    items.value = []
    total.value = 0
    counts.value = { ...EMPTY_COUNTS }
    selectedIds.value = new Set()
    filter.value = 'all'
    authorFilter.value = ''
    await fetchResults(taskId, 1, false)
  }

  function close() {
    openTaskId.value = null
    items.value = []
    total.value = 0
    counts.value = { ...EMPTY_COUNTS }
    authors.value = []
    batchId.value = ''
    task.value = null
    selectedIds.value = new Set()
    page = 1
  }

  async function reload() {
    if (openTaskId.value === null) return
    selectedIds.value = new Set()
    await fetchResults(openTaskId.value, 1, false)
  }

  async function setFilter(next: SpiderXhsResultFilter) {
    filter.value = next
    await reload()
  }

  async function setAuthor(next: string) {
    authorFilter.value = next
    await reload()
  }

  async function loadMore() {
    if (openTaskId.value === null || loading.value || !hasMore.value) return
    await fetchResults(openTaskId.value, page + 1, true)
  }

  function toggleSelect(id: string) {
    selectedIds.value = toggleInSet(selectedIds.value, id)
  }

  function selectAllLoaded() {
    const selectable = items.value.filter((item) => item.state !== 'gone').map((item) => item.id)
    selectedIds.value = toggleAllInSet(selectable, selectedIds.value)
  }

  async function afterAction() {
    selectedIds.value = new Set()
    if (openTaskId.value === null) return
    await fetchResults(openTaskId.value, 1, false)
  }

  async function trashSelected(reason: TrashReason) {
    const targets = selectedLive.value.map((item) => item.id)
    if (!targets.length) {
      Message.warning('选中的素材都不在库（已在垃圾桶或已彻底删除）')
      return
    }
    acting.value = true
    try {
      const data = await batchTrash(targets, reason)
      Message.success(
        data.skipped
          ? `已移入垃圾桶 ${data.trashed} 个（${data.skipped} 个跳过）`
          : `已移入垃圾桶 ${data.trashed} 个`,
      )
      await afterAction()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '移入垃圾桶失败'))
    } finally {
      acting.value = false
    }
  }

  async function submitQualityCheck(ids?: string[]): Promise<SpiderXhsTaskActionResult | null> {
    if (openTaskId.value === null) return null
    if (ids !== undefined && ids.length === 0) {
      Message.warning('所选素材中没有待质量审核的素材')
      return null
    }
    if (ids === undefined && counts.value.pending === 0) {
      Message.info('本批没有待质量审核的素材')
      return null
    }
    acting.value = true
    try {
      const data = await startSpiderXhsTaskQualityCheck<SpiderXhsTaskActionResult>(
        openTaskId.value,
        ids,
      )
      Message.success(data.message || `已提交质量审核任务 #${data.task_id}`)
      return data
    } catch (e) {
      Message.error(getApiErrorMessage(e, '提交质量审核失败'))
      return null
    } finally {
      acting.value = false
    }
  }

  async function submitAnalysis(ids?: string[]): Promise<SpiderXhsTaskActionResult | null> {
    if (openTaskId.value === null) return null
    if (ids !== undefined && ids.length === 0) {
      Message.warning('所选素材中没有已通过质量审查的素材')
      return null
    }
    if (ids === undefined && counts.value.approved === 0) {
      Message.warning('本批没有通过质量审查的素材，请先完成质量审核')
      return null
    }
    acting.value = true
    try {
      const data = await startSpiderXhsTaskAnalyze<SpiderXhsTaskActionResult>(openTaskId.value, ids)
      Message.success(data.message || `已提交 AI 标签分析任务 #${data.task_id}`)
      return data
    } catch (e) {
      Message.error(getApiErrorMessage(e, '提交 AI 标签分析失败'))
      return null
    } finally {
      acting.value = false
    }
  }

  return {
    openTaskId,
    task,
    batchId,
    items,
    total,
    counts,
    authors,
    filter,
    authorFilter,
    loading,
    error,
    acting,
    selectedIds,
    selectedItems,
    selectedLive,
    selectedPending,
    selectedApproved,
    open,
    close,
    reload,
    setFilter,
    setAuthor,
    loadMore,
    toggleSelect,
    selectAllLoaded,
    trashSelected,
    submitQualityCheck,
    submitAnalysis,
  }
}
