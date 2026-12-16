/** 抖音「我的关注」同步：提交后台任务并轮询，完成后刷新人物列表。 */

import { computed } from 'vue'
import { Message } from '@arco-design/web-vue'
import { bloggersApi } from '@/api/persons'
import { getApiErrorMessage } from '@/utils/apiError'
import { useTaskPolling } from '@/composables/useTaskPolling'
import { isTaskTerminalStatus } from '@/types/task'

interface DouyinFollowSyncResult {
  following_total?: number
  followed?: number
  not_followed?: number
  unknown?: number
}

export function useDouyinFollowSync(onFinished: () => void | Promise<void>) {
  const { task, pollTask, stopPolling } = useTaskPolling()
  const running = computed(() => task.value !== null && !isTaskTerminalStatus(task.value.status))
  const progressText = computed(() => {
    const current = task.value
    if (!current || isTaskTerminalStatus(current.status)) return ''
    if (current.total > 0) return `${current.done ?? 0}/${current.total}`
    return '同步中'
  })

  async function sync(): Promise<void> {
    if (running.value) return
    try {
      const data = await bloggersApi.syncDouyinFollows()
      Message.success(data.message)
      pollTask(data.task_id, (raw) => {
        const result = (raw ?? {}) as DouyinFollowSyncResult
        const parts = [
          result.followed != null ? `已关注 ${result.followed}` : '',
          result.not_followed != null ? `未关注 ${result.not_followed}` : '',
          result.unknown ? `无法判断 ${result.unknown}` : '',
          result.following_total != null ? `关注列表 ${result.following_total}` : '',
        ].filter(Boolean)
        Message.success(
          parts.length > 0 ? `抖音关注同步完成：${parts.join(' · ')}` : '抖音关注同步完成',
        )
        void onFinished()
      })
    } catch (e) {
      Message.error(getApiErrorMessage(e, '提交抖音关注同步失败'))
    }
  }

  return { task, running, progressText, sync, stop: stopPolling }
}
