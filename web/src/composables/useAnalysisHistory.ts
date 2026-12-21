/** AI 分析历史 composable：历史列表、筛选、分页、批量操作与失败处理。
 *
 * 关键契约：
 * - 日期筛选发送带时区的 ISO 瞬时（本地起始日 00:00:00 与结束日次日 00:00:00 前 1ms），
 *   由后端按带时区时间解析，避免「无后缀时间被当本地/UTC」的 8 小时偏差；
 * - 翻页/筛选清空选择，批量删除/重试只作用于当前页选中的记录；
 * - 列表加载（含删除/清空后）按 `ceil(total/pageSize)` 夹取页码，越界回退最后一页并重拉；
 * - 批量重试/一键重试按 `count`/`task_id` 分支：0 条只提示、不弹「已启动」桌面通知，
 *   有任务时刷新队列统计、任务列表并接管轮询。
 */

import { getApiErrorMessage } from '@/utils/apiError'
import { HISTORY_CSV_EXPORT_LIMIT } from '@/constants/analysis'
import { ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { moveToTrash as moveToTrashApi, type TrashReason } from '@/api/inspirations'
import { useNotification } from '@/composables/useNotification'
import type { HistoryItem } from '@/types/analysis'

/** 分析历史 composable 配置 */
export interface UseAnalysisHistoryOptions {
  /** 队列统计刷新回调 */
  loadQueue?: () => void
  /** 活动分析刷新回调（兼容占位） */
  loadActiveAnalyses?: () => void
  /** 分析任务列表刷新回调（批量重试/一键重试创建任务后调用） */
  loadAnalysisTasks?: () => void | Promise<void>
  /** 接管最新活动任务的轮询（批量重试/一键重试创建任务后调用） */
  syncActiveTask?: () => void
}

export function useAnalysisHistory(options: UseAnalysisHistoryOptions = {}) {
  const { requestAndNotify } = useNotification()

  const history = ref<HistoryItem[]>([])
  const historyTotal = ref(0)
  const historyPage = ref(1)
  const historyPageSize = 20
  const historyFilter = ref<string | null>(null)
  const historyModelFilter = ref<string | null>(null)
  const historyPromptFilter = ref<string | null>(null)
  const historyPromptNameFilter = ref<string | null>(null)
  const historySearchId = ref('')
  const historyStartDate = ref<number | null>(null)
  const historyEndDate = ref<number | null>(null)
  const historySortBy = ref<string | null>(null)
  const historyLoading = ref(false)
  const selectedHistoryIds = ref<Set<number>>(new Set())
  const historyModelNames = ref<string[]>([])
  /** 历史中出现过的提示词版本（内容哈希 + 记录数），供筛选下拉 */
  const historyPromptVersions = ref<Array<{ prompt_version: string; count: number }>>([])
  /** 历史中出现过的提示词名称（当时名称快照 + 记录数），供筛选下拉 */
  const historyPromptNames = ref<Array<{ prompt_name: string; count: number }>>([])
  const clearingFailed = ref(false)
  const retryingAll = ref(false)

  let historyAbort: AbortController | null = null
  let historySeq = 0 // 请求序号，防止取消竞态导致 loading 提前熄灭
  let lastOptionsRefreshAt = 0 // 下拉选项最近刷新时间（轮询期间节流，避免每 3s 打两个下拉接口）
  const OPTIONS_REFRESH_MIN_MS = 5000

  /** 本地起始日 00:00:00 的带时区 ISO 瞬时（toISOString 始终输出 UTC Z 后缀） */
  function toStartIso(ts: number): string {
    const d = new Date(ts)
    d.setHours(0, 0, 0, 0)
    return d.toISOString()
  }

  /** 本地结束日次日 00:00:00 前 1ms 的带时区 ISO 瞬时（包含结束日全天） */
  function toEndIso(ts: number): string {
    const d = new Date(ts)
    const nextDayStart = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1, 0, 0, 0, 0)
    return new Date(nextDayStart.getTime() - 1).toISOString()
  }

  /** 当前筛选条件转查询参数（不含分页） */
  function buildFilterParams(): Record<string, string> {
    const params: Record<string, string> = {}
    if (historyFilter.value) params.status = historyFilter.value
    if (historyModelFilter.value) params.model_name = historyModelFilter.value
    if (historyPromptNameFilter.value) params.prompt_name = historyPromptNameFilter.value
    if (historyPromptFilter.value) params.prompt_version = historyPromptFilter.value
    if (historySearchId.value.trim()) params.inspiration_id = historySearchId.value.trim()
    if (historyStartDate.value) params.start_date = toStartIso(historyStartDate.value)
    if (historyEndDate.value) params.end_date = toEndIso(historyEndDate.value)
    if (historySortBy.value) params.sort_by = historySortBy.value
    return params
  }

  /** 选中项收敛到当前页（翻页/删除后不残留跨页选择；批量操作只作用于当前页） */
  function narrowSelectionToCurrentPage() {
    if (selectedHistoryIds.value.size === 0) return
    const pageIds = new Set(history.value.map((item) => item.id))
    const kept = [...selectedHistoryIds.value].filter((id) => pageIds.has(id))
    if (kept.length !== selectedHistoryIds.value.size) {
      selectedHistoryIds.value = new Set(kept)
    }
  }

  /** 当前页上被选中的记录 id（批量删除/重试的唯一作用范围） */
  function currentPageSelectedIds(): number[] {
    const pageIds = new Set(history.value.map((item) => item.id))
    return [...selectedHistoryIds.value].filter((id) => pageIds.has(id))
  }

  /** 加载分析历史列表（页码越界时回退最后一页并重拉） */
  async function loadHistory() {
    if (historyAbort) historyAbort.abort()
    const controller = new AbortController()
    historyAbort = controller
    historyLoading.value = true
    const seq = ++historySeq
    try {
      const fetchPage = async (targetPage: number) => {
        const params = {
          ...buildFilterParams(),
          page: targetPage,
          size: historyPageSize,
        }
        return apiClient.get('/ai/history', { params, signal: controller.signal })
      }
      let data = (await fetchPage(historyPage.value)).data
      if (seq !== historySeq) return
      let total = Number(data?.total) || 0
      const maxPage = Math.max(1, Math.ceil(total / historyPageSize))
      if (historyPage.value > maxPage) {
        // 当前页越界（删除/清空后总数缩减）：回退到最后一页并重拉
        historyPage.value = maxPage
        data = (await fetchPage(maxPage)).data
        if (seq !== historySeq) return
        total = Number(data?.total) || 0
      }
      history.value = Array.isArray(data?.items) ? data.items : []
      historyTotal.value = total
      narrowSelectionToCurrentPage()
    } catch (e) {
      // 请求被主动取消（切换筛选触发新请求）时不提示错误
      if ((e as { code?: string })?.code !== 'ERR_CANCELED') Message.error('加载历史失败')
    } finally {
      if (seq === historySeq) historyLoading.value = false
    }
  }

  /** 筛选变化时统一重置页码与选中 */
  function resetPagingAndSelection() {
    historyPage.value = 1
    selectedHistoryIds.value = new Set()
  }

  /** 按状态筛选 */
  function filterHistory(status: string | null) {
    historyFilter.value = status
    resetPagingAndSelection()
    loadHistory()
  }

  /** 按模型筛选 */
  function filterByModel(model: string | null) {
    historyModelFilter.value = model
    resetPagingAndSelection()
    loadHistory()
  }

  /** 按提示词版本（内容哈希）筛选 */
  function filterByPrompt(version: string | null) {
    historyPromptFilter.value = version
    resetPagingAndSelection()
    loadHistory()
  }

  /** 按提示词名称（当时名称快照）筛选 */
  function filterByPromptName(name: string | null) {
    historyPromptNameFilter.value = name
    resetPagingAndSelection()
    loadHistory()
  }

  /** 按素材 ID 搜索 */
  function searchById() {
    resetPagingAndSelection()
    loadHistory()
  }

  /** 按时间范围筛选 */
  function filterByDate(start: number | null, end: number | null) {
    historyStartDate.value = start
    historyEndDate.value = end
    resetPagingAndSelection()
    loadHistory()
  }

  /** 按耗时排序（time_asc | time_desc | null=按时间倒序） */
  function sortByTime(value: string | null) {
    historySortBy.value = value
    resetPagingAndSelection()
    loadHistory()
  }

  /** 导出当前筛选条件下的历史为 CSV 文件 */
  async function exportHistoryCsv() {
    try {
      const params = buildFilterParams()
      const response = await apiClient.get('/ai/history/export', { params, responseType: 'blob' })
      const blob = new Blob([response.data], { type: 'text/csv;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = 'analysis_history.csv'
      link.click()
      // 部分浏览器在 link.click() 后异步启动下载，立即 revoke 会让下载拿不到
      // blob URL；延迟回收，给浏览器留出启动下载的窗口。
      setTimeout(() => URL.revokeObjectURL(url), 1000)
      Message.success('已导出 CSV')
      if (historyTotal.value > HISTORY_CSV_EXPORT_LIMIT) {
        Message.warning(
          `当前筛选结果超过 ${HISTORY_CSV_EXPORT_LIMIT} 条，CSV 仅导出前 ${HISTORY_CSV_EXPORT_LIMIT} 条`,
        )
      }
    } catch (e) {
      Message.error(getApiErrorMessage(e, '导出失败'))
    }
  }

  /** 加载历史模型下拉选项 */
  async function loadModelNames() {
    try {
      const { data } = await apiClient.get<{ models: string[] }>('/ai/history/model-names')
      historyModelNames.value = data.models
    } catch {
      /* 静默 */
    }
  }

  /** 加载历史提示词版本下拉选项 */
  async function loadPromptVersions() {
    try {
      const { data } = await apiClient.get<{
        versions: Array<{ prompt_version: string; count: number }>
      }>('/ai/history/prompt-versions')
      historyPromptVersions.value = data.versions
    } catch {
      /* 静默 */
    }
  }

  /** 加载历史提示词名称下拉选项 */
  async function loadPromptNames() {
    try {
      const { data } = await apiClient.get<{
        names: Array<{ prompt_name: string; count: number }>
      }>('/ai/history/prompt-names')
      historyPromptNames.value = data.names
    } catch {
      /* 静默 */
    }
  }

  /**
   * 刷新历史筛选的模型/提示词下拉选项（任务完成/历史刷新时调用）。
   *
   * 默认 5s 节流：分析进行中历史轮询每 3s 触发一次，不需要每次都打两个下拉接口；
   * 任务完成/用户点刷新等关键时机传 `force=true` 强制刷新。
   */
  async function refreshFilterOptions(force = false) {
    const now = Date.now()
    if (!force && now - lastOptionsRefreshAt < OPTIONS_REFRESH_MIN_MS) return
    lastOptionsRefreshAt = now
    await Promise.all([loadModelNames(), loadPromptVersions(), loadPromptNames()])
  }

  /** 把某条分析记录提取的标签应用到素材（覆盖 AI 标签，保留手动标签） */
  async function applyLogToMaterial(logId: number) {
    try {
      const { data } = await apiClient.post<{
        message: string
        applied: number
        inspiration_id: string
      }>(`/ai/history/${logId}/apply`)
      Message.success(data.message || '已应用到素材')
      loadHistory()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '应用失败'))
    }
  }

  /** 切换单条记录选中状态 */
  function toggleSelectHistory(logId: number) {
    const next = new Set(selectedHistoryIds.value)
    if (next.has(logId)) next.delete(logId)
    else next.add(logId)
    selectedHistoryIds.value = next
  }

  /** 全选 / 取消全选（按当前页 ids 判断，不把跨页/已失效 id 算进来） */
  function selectAllHistory() {
    const pageIds = history.value.map((item) => item.id)
    const allSelected =
      pageIds.length > 0 && pageIds.every((id) => selectedHistoryIds.value.has(id))
    selectedHistoryIds.value = allSelected ? new Set() : new Set(pageIds)
  }

  /** 批量删除当前页选中的历史记录 */
  async function batchDeleteHistory() {
    const ids = currentPageSelectedIds()
    if (ids.length === 0) return
    try {
      await apiClient.post('/ai/history/batch-delete', { ids })
      Message.success(`已删除 ${ids.length} 条记录`)
      selectedHistoryIds.value = new Set()
      await loadHistory()
      options.loadQueue?.()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '批量删除失败'))
    }
  }

  /** 批量重新分析当前页选中的历史记录（0 条时不启动任务、不弹桌面通知） */
  async function batchRetryHistory() {
    const ids = currentPageSelectedIds()
    if (ids.length === 0) return
    try {
      const { data } = await apiClient.post<{
        message?: string
        count?: number
        task_id?: number | null
      }>('/ai/history/batch-retry', { ids })
      const count = typeof data?.count === 'number' ? data.count : 0
      const taskId = typeof data?.task_id === 'number' ? data.task_id : null
      if (count <= 0 || taskId === null) {
        // 没有可重试素材：只提示，不能假装「已启动」也不发桌面通知
        Message.warning(data?.message || '没有可重试的记录')
        return
      }
      Message.success(data?.message || `已将 ${count} 条记录重新加入分析队列`)
      requestAndNotify('批量重试已启动', {
        body: data?.message || `共 ${count} 条记录已加入分析队列（任务 #${taskId}）`,
        tag: 'batch-retry',
      })
      selectedHistoryIds.value = new Set()
      await loadHistory()
      options.loadQueue?.()
      options.loadActiveAnalyses?.()
      await options.loadAnalysisTasks?.()
      options.syncActiveTask?.()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '批量重试失败'))
    }
  }

  /** 分页切换：翻页清空选择，再加载目标页（越界时由 loadHistory 夹取） */
  function onHistoryPageChange(page: number) {
    if (page !== historyPage.value) selectedHistoryIds.value = new Set()
    historyPage.value = page
    loadHistory()
  }

  /** 删除单条历史记录 */
  async function deleteLog(logId: number) {
    try {
      await apiClient.delete(`/ai/history/${logId}`)
      Message.success('分析记录已删除')
      if (selectedHistoryIds.value.has(logId)) {
        const next = new Set(selectedHistoryIds.value)
        next.delete(logId)
        selectedHistoryIds.value = next
      }
      await loadHistory()
      options.loadQueue?.()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '删除失败'))
    }
  }

  /** 将素材移入垃圾桶（软删除，可在垃圾桶恢复）。
   *
   * 用于处置质量审核不到位混入的低质量素材：在分析历史中直接移入垃圾桶，
   * 移入后该素材从正常列表/统计中过滤，历史列表自动刷新。
   *
   * @param inspirationId 素材 ID
   * @param reason 删除原因（质量差/重复/不喜欢/隐私/其他/AI生成），不传时后端自动推断
   */
  async function deleteInspirationFromHistory(inspirationId: string, reason?: TrashReason) {
    try {
      await moveToTrashApi(inspirationId, reason)
      Message.success('素材已移入垃圾桶（可在垃圾桶恢复）')
      loadHistory()
      options.loadQueue?.()
      options.loadActiveAnalyses?.()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '移入垃圾桶失败'))
    }
  }

  /** 一键重试所有失败记录（0 条时不启动任务、不弹桌面通知） */
  async function retryAllFailed() {
    retryingAll.value = true
    try {
      const { data } = await apiClient.post<{
        message?: string
        count?: number
        task_id?: number | null
      }>('/ai/retry-all-failed')
      const count = typeof data?.count === 'number' ? data.count : 0
      const taskId = typeof data?.task_id === 'number' ? data.task_id : null
      if (count <= 0 || taskId === null) {
        Message.info(data?.message || '没有失败的记录')
        return
      }
      Message.success(data?.message || '已加入重试队列')
      requestAndNotify('失败重试已启动', {
        body: data?.message || `共 ${count} 条失败记录已加入分析队列（任务 #${taskId}）`,
        tag: 'retry-failed',
      })
      options.loadQueue?.()
      await loadHistory()
      options.loadActiveAnalyses?.()
      await options.loadAnalysisTasks?.()
      options.syncActiveTask?.()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '重试失败'))
    } finally {
      retryingAll.value = false
    }
  }

  /** 清空所有失败记录 */
  async function deleteAllFailed() {
    clearingFailed.value = true
    try {
      const { data } = await apiClient.delete('/ai/history/failed/all')
      Message.success(data.message || '已清空失败记录')
      selectedHistoryIds.value = new Set()
      await loadHistory()
      options.loadQueue?.()
    } catch (e) {
      Message.error(getApiErrorMessage(e, '清空失败'))
    } finally {
      clearingFailed.value = false
    }
  }

  /** 中止在途的历史请求（组件卸载时调用） */
  function abortHistoryRequest() {
    if (historyAbort) historyAbort.abort()
  }

  return {
    history,
    historyTotal,
    historyPage,
    historyPageSize,
    historyFilter,
    historyModelFilter,
    historyPromptFilter,
    historyPromptNameFilter,
    historySearchId,
    historyStartDate,
    historyEndDate,
    historySortBy,
    historyLoading,
    selectedHistoryIds,
    historyModelNames,
    historyPromptVersions,
    historyPromptNames,
    clearingFailed,
    retryingAll,
    loadHistory,
    filterHistory,
    filterByModel,
    filterByPrompt,
    filterByPromptName,
    searchById,
    filterByDate,
    sortByTime,
    exportHistoryCsv,
    loadModelNames,
    loadPromptVersions,
    loadPromptNames,
    refreshFilterOptions,
    applyLogToMaterial,
    toggleSelectHistory,
    selectAllHistory,
    batchDeleteHistory,
    batchRetryHistory,
    onHistoryPageChange,
    deleteLog,
    deleteInspirationFromHistory,
    retryAllFailed,
    deleteAllFailed,
    abortHistoryRequest,
  }
}
