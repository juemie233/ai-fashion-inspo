/**
 * 按任务类型筛选的采集历史（任务队列）：状态、分页、轮询、WS 刷新与任务操作。
 *
 * 从原 `useF2TaskHistory` 抽出的公共实现，抖音 f2 / 小红书 Spider_XHS 等采集
 * 历史共用；差异只有 task_type、错误文案与「哪些任务有结果可查看」的判定。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { getApiErrorMessage } from '@/utils/apiError'
import type { TaskEventPayload, UnifiedTask } from '@/types/task'
import { normalizeQueueTask, type QueueTask } from '@/utils/taskPresentation'
import { usePolling } from '@/composables/usePolling'
import { useTaskActions } from '@/composables/useTaskActions'
import { subscribeWs } from '@/composables/useWebSocket'

/** 每页条数（服务端分页） */
export const TASK_HISTORY_PAGE_SIZE = 10

/** 有任务进行中时的进度轮询间隔（毫秒） */
const POLL_INTERVAL_MS = 5000

interface TaskTypeHistoryOptions {
  taskType: string
  pageSize?: number
  errorMessage?: string
  /** 哪些任务有可浏览的结果（默认 false：不显示「查看结果」） */
  hasResults?: (task: QueueTask) => boolean
}

export function useTaskTypeHistory(options: TaskTypeHistoryOptions) {
  const pageSize = options.pageSize ?? TASK_HISTORY_PAGE_SIZE
  const tasks = ref<UnifiedTask[]>([])
  const loading = ref(false)
  const total = ref(0)
  const page = ref(1)
  const resultTaskIds = ref<Set<number>>(new Set())

  const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
  const hasActive = computed(() =>
    tasks.value.some((t) => t.status === 'pending' || t.status === 'running'),
  )

  async function loadTasks(loadOptions: { silent?: boolean } = {}): Promise<boolean> {
    if (!loadOptions.silent) loading.value = true
    try {
      const { data } = await apiClient.get<{ items: QueueTask[]; total: number }>('/tasks', {
        params: { type: options.taskType, page: page.value, size: pageSize },
      })
      const items = data.items || []
      tasks.value = items.map(normalizeQueueTask)
      resultTaskIds.value = new Set(
        items.filter((t) => options.hasResults?.(t) ?? false).map((t) => t.id),
      )
      total.value = data.total || 0
      page.value = Math.min(page.value, pageCount.value)
      return true
    } catch (e) {
      if (!loadOptions.silent) {
        Message.error(getApiErrorMessage(e, options.errorMessage || '加载采集历史失败'))
      }
      return false
    } finally {
      loading.value = false
    }
  }

  function onPageChange(next: number) {
    page.value = next
    void loadTasks()
  }

  const { start: startPoll, stop: stopPoll } = usePolling({
    intervalMs: POLL_INTERVAL_MS,
    immediate: false,
    callback: async () => {
      if (!hasActive.value) {
        stopPoll()
        return
      }
      if (!(await loadTasks({ silent: true }))) stopPoll()
    },
  })
  watch(hasActive, (active) => {
    if (active) startPoll()
    else stopPoll()
  })

  let reloadTimer: ReturnType<typeof setTimeout> | null = null
  subscribeWs('task_event', (raw) => {
    const ev = raw as unknown as TaskEventPayload
    if (!ev || typeof ev.task_id !== 'number') return
    if (reloadTimer) clearTimeout(reloadTimer)
    reloadTimer = setTimeout(() => {
      reloadTimer = null
      void loadTasks({ silent: true })
    }, 300)
  })

  const { cancelTask, deleteTask, pauseTask, resumeTask } = useTaskActions({
    onQueueTaskDeleted: () => {
      void loadTasks({ silent: true })
    },
    reload: () => void loadTasks({ silent: true }),
  })

  return {
    tasks,
    loading,
    total,
    page,
    pageSize,
    pageCount,
    hasActive,
    resultTaskIds,
    loadTasks,
    onPageChange,
    startPoll,
    stopPoll,
    cancelTask,
    deleteTask,
    pauseTask,
    resumeTask,
  }
}
