/** 任务中心域：通过 GET /api/tasks/unified 做服务端分页/筛选，统一轮询与操作。
 *
 * 后端统一接口同时返回队列任务与采集任务（items 带 source），并给出服务端 total、
 * has_active、has_failed_scraper；前端只保存当前页，不再并发拉两个 200 条列表做客户端分页。
 *
 * 轮询节奏：有活动任务 5s、空闲 15s，空闲时也不停止轮询——worker 在独立进程里，
 * 其它页面新建的任务事件不一定能推到本页，保持低频刷新才能让新任务自动出现。
 */

import { getApiErrorMessage } from '@/utils/apiError'
import { ref, computed, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { fetchUnifiedTasks } from '@/api/tasks'
import type {
  TaskEventPayload,
  UnifiedTask,
  UnifiedTaskItem,
  UnifiedTasksResponse,
} from '@/types/task'
import { isTaskTerminalStatus } from '@/types/task'
import { usePolling } from '@/composables/usePolling'
import { useTaskActions } from '@/composables/useTaskActions'
import { subscribeWs, onWsReconnected } from '@/composables/useWebSocket'
import {
  compareUnifiedTasks,
  normalizeQueueTask,
  normalizeScraperTask,
  type QueueTask,
  type ScraperTaskRaw,
} from '@/utils/taskPresentation'

/** 每页条数（服务端分页） */
export const TASK_CENTER_PAGE_SIZE = 20

/** 有活动任务时的轮询间隔（毫秒） */
const ACTIVE_POLL_MS = 5000
/** 空闲时的保底轮询间隔（毫秒）：确保其它页面新建的任务也能出现 */
const IDLE_POLL_MS = 15000

/** 把统一列表条目按 source 归一化（保留来源，字段与单来源接口一致） */
function normalizeUnifiedItem(item: UnifiedTaskItem): UnifiedTask {
  // 后端契约带 source='queue'|'scraper'；缺失时按采集任务特征字段兜底识别
  const isScraper =
    item.source === 'scraper' ||
    (item.source === undefined && ('platform' in item || 'items_found' in item))
  return isScraper
    ? normalizeScraperTask(item as unknown as ScraperTaskRaw)
    : normalizeQueueTask(item as unknown as QueueTask)
}

export function useTaskCenter() {
  const tasks = ref<UnifiedTask[]>([])
  const loading = ref(false)
  const statusFilter = ref('')
  const typeFilter = ref('')
  const page = ref(1)
  const total = ref(0)
  /** 服务端 has_active：是否存在活动任务（轮询间隔据此切换 5s/15s） */
  const hasActive = ref(false)
  /** 服务端 has_failed_scraper：是否存在失败采集任务（决定「重试失败采集任务」按钮） */
  const hasFailedScraper = ref(false)
  const retrying = ref(false)

  let loadSeq = 0 // 列表加载序号：慢的旧响应不能覆盖新响应
  let suppressPageWatch = false // 内部夹取页码/筛选重置页码时，避免 watch 重复触发加载

  // ===== 数据加载 =====

  async function fetchPage(targetPage: number): Promise<UnifiedTasksResponse> {
    const params: { page: number; size: number; status?: string; type?: string } = {
      page: targetPage,
      size: TASK_CENTER_PAGE_SIZE,
    }
    if (statusFilter.value) params.status = statusFilter.value
    if (typeFilter.value) params.type = typeFilter.value
    return fetchUnifiedTasks(params)
  }

  function applyPage(data: UnifiedTasksResponse) {
    // 后端已按「running 优先、pending 时间正序、paused/终态倒序」排序；这里用同一
    // 口径做稳定兜底，保证异常响应下顺序不会乱（与 compareUnifiedTasks 一致）。
    tasks.value = (data.items || [])
      .map((item) => normalizeUnifiedItem(item))
      .sort(compareUnifiedTasks)
    total.value = data.total || 0
    hasActive.value = data.has_active === true
    hasFailedScraper.value = data.has_failed_scraper === true
  }

  /**
   * 拉取当前页（服务端分页/筛选）。
   * 当前页越界（删除/筛选后总数缩减）时自动夹取到最后一页并重拉一次。
   */
  async function loadTasks() {
    const seq = ++loadSeq
    loading.value = true
    try {
      let targetPage = page.value
      let data = await fetchPage(targetPage)
      if (seq !== loadSeq) return
      const maxPage = Math.max(1, Math.ceil((Number(data.total) || 0) / TASK_CENTER_PAGE_SIZE))
      if (targetPage > maxPage) {
        targetPage = maxPage
        suppressPageWatch = true
        page.value = maxPage
        data = await fetchPage(targetPage)
        if (seq !== loadSeq) return
      }
      applyPage(data)
    } catch {
      if (seq === loadSeq) Message.error('加载任务失败')
    } finally {
      if (seq === loadSeq) loading.value = false
    }
  }

  // ===== 筛选与分页（全部走服务端） =====

  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / TASK_CENTER_PAGE_SIZE)))
  /** 服务端分页后 tasks 即当前页列表；保留 pageItems 名以兼容既有模板/调用方 */
  const pageItems = computed(() => tasks.value)

  /** 筛选变化：重置页码为 1 并按新条件加载（页内表头/下拉变化统一走这里） */
  async function onFilterChange() {
    if (page.value !== 1) {
      suppressPageWatch = true
      page.value = 1
    }
    await loadTasks()
  }

  // 分页器 v-model 改页码 → 触发当前页加载；内部夹取页码时用 suppressPageWatch 跳过
  watch(page, () => {
    if (suppressPageWatch) {
      suppressPageWatch = false
      return
    }
    void loadTasks()
  })

  // ===== 操作 =====
  // 四个操作收敛在 useTaskActions（采集管理页的抖音采集历史复用同一份实现）

  const { cancelTask, deleteTask, pauseTask, resumeTask } = useTaskActions({
    onQueueTaskDeleted: (t) => {
      // 本地先移除该行即时反馈（无需整页刷新），随后按当前页重新加载并夹取页码
      tasks.value = tasks.value.filter((x) => !(x.source === 'queue' && x.id === t.id))
      total.value = Math.max(0, total.value - 1)
      const maxPage = Math.max(1, Math.ceil(total.value / TASK_CENTER_PAGE_SIZE))
      if (page.value > maxPage) {
        suppressPageWatch = true
        page.value = maxPage
      }
    },
    reload: loadTasks,
  })

  async function retryFailedScraper() {
    try {
      retrying.value = true
      const { data } = await apiClient.post('/scraper/tasks/retry-failed')
      Message.success(data.message || '已重试')
      await loadTasks()
    } catch (e) {
      const is404 = (e as { response?: { status?: number } })?.response?.status === 404
      Message.info(is404 ? '没有失败任务' : getApiErrorMessage(e, '重试失败'))
    } finally {
      retrying.value = false
    }
  }

  // ===== 轮询：有活动任务 5s、空闲 15s；空闲不停止，保证其它页面新建任务能出现 =====

  const pollIntervalMs = computed(() => (hasActive.value ? ACTIVE_POLL_MS : IDLE_POLL_MS))

  const {
    start: startPoll,
    stop: stopPoll,
    running: pollRunning,
  } = usePolling({
    intervalMs: () => pollIntervalMs.value,
    immediate: false,
    callback: () => {
      // 空闲也继续低频刷新：其它页面新建的任务没有本页 WS 事件时只能靠它出现
      void loadTasks()
    },
  })

  // 间隔变化（活动/空闲切换）后重建定时器：usePolling 的间隔在 start 时解析一次
  watch(pollIntervalMs, () => {
    if (!pollRunning.value) return
    stopPoll()
    startPoll()
  })

  // 尚未启动轮询时出现活动任务：自动启动（例如手动刷新后才发现有任务在跑）
  watch(hasActive, (active) => {
    if (active && !pollRunning.value) startPoll()
  })

  // ===== WebSocket 推送：任务事件驱动即时更新（WS 只做即时合并，不承担降频依据） =====

  // 全量刷新去抖：终态/新任务事件触发，300ms 合并避免事件风暴下频繁拉取
  let reloadTimer: ReturnType<typeof setTimeout> | null = null
  function scheduleReload(delay = 300) {
    if (reloadTimer) clearTimeout(reloadTimer)
    reloadTimer = setTimeout(() => {
      reloadTimer = null
      void loadTasks()
    }, delay)
  }

  subscribeWs('task_event', (raw) => {
    const ev = raw as unknown as TaskEventPayload
    if (!ev || typeof ev.task_id !== 'number') return
    // 就地更新匹配的队列任务行（采集任务不走 task_event，仍靠自身轮询）
    const row = tasks.value.find((t) => t.source === 'queue' && t.id === ev.task_id)
    if (row) {
      if (typeof ev.progress === 'number') row.progress = ev.progress
      if (typeof ev.done === 'number') row.done = ev.done
      if (typeof ev.total === 'number') row.total = ev.total
      if (ev.status) row.status = ev.status
      if (ev.event === 'failed' && ev.error) row.error = ev.error
    }
    // 列表里没有该任务（新建）或已到终态：全量刷新校正计数、服务端 has_active 与页码
    if (!row || isTaskTerminalStatus(ev.status)) scheduleReload()
  })

  // 断线重连成功：全量刷新一次，补齐断线期间漏掉的事件
  onWsReconnected(() => scheduleReload(0))

  return {
    tasks,
    loading,
    statusFilter,
    typeFilter,
    page,
    pageCount,
    retrying,
    total,
    pageItems,
    hasActive,
    hasFailedScraper,
    loadTasks,
    onFilterChange,
    cancelTask,
    deleteTask,
    pauseTask,
    resumeTask,
    retryFailedScraper,
    startPoll,
    stopPoll,
  }
}
