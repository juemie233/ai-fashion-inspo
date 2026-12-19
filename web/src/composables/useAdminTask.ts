/** 后台任务轮询 composable：批量删除/去重的进度查询、恢复与停止。
 *
 * 复用 useTaskPolling 的 WS 合流、终态幂等与失败重试；仅保留管理任务
 * 特有的「WS 已连接时 5s 兜底轮询」和恢复查询逻辑。
 */

import { computed } from 'vue'
import apiClient from '@/api/client'
import type { AdminTask } from '@/types/admin'
import type { TaskStatus } from '@/types/tagAdvanced'
import { useTaskPolling } from '@/composables/useTaskPolling'
import { isWsConnected } from '@/composables/useWebSocket'

export function useAdminTask() {
  const { task, pollTask, stopPolling } = useTaskPolling({
    pollIntervalMs: () => (isWsConnected() ? 5000 : 1000),
    fetchResultOnSuccess: false,
  })
  const adminTask = computed<AdminTask | null>({
    get: () => task.value as unknown as AdminTask | null,
    set: (value) => {
      task.value = value as unknown as TaskStatus | null
    },
  })

  function startAdminPolling(taskId: number, onDone: () => void) {
    pollTask(taskId, () => onDone())
  }

  function stopAdminPolling() {
    stopPolling()
  }

  /** 恢复进行中的后台任务：刷新页面后查询是否有 pending/running 的删除/去重/向量回填任务并继续轮询 */
  async function resumeAdminTask(onDone: () => void) {
    try {
      // 取 100 条而不是 20 条：任务列表现在「已暂停的任务排最前」，暂停任务多了会把
      // 在跑的删除/去重任务挤出最近 20 条，导致刷新后进度条不再续接（任务本身照跑）
      const { data } = await apiClient.get<{ items: AdminTask[] }>('/tasks', {
        params: { size: 100 },
      })
      const active = data.items.find(
        (t) =>
          (t.type === 'batch_delete' || t.type === 'deduplicate' || t.type === 'vector_backfill') &&
          (t.status === 'pending' || t.status === 'running'),
      )
      if (active) {
        startAdminPolling(active.id, onDone)
        // 保留旧行为：立即展示恢复出来的任务，不等第一次轮询返回
        adminTask.value = active
      }
    } catch {
      /* 静默 */
    }
  }

  return { adminTask, startAdminPolling, stopAdminPolling, resumeAdminTask }
}
