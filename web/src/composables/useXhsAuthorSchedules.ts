/** 小红书博主自动采集排期域：列表、创建、更新、启停、批量开启、立即执行与关注同步。 */

import { onUnmounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { getApiErrorMessage } from '@/utils/apiError'
import type { XhsAuthorSchedule, XhsEligibleBlogger } from '@/types/scraper'

interface XhsAuthorScheduleCreatePayload {
  blogger_id: number
  interval_minutes: number
  max_notes: number
  enabled: boolean
}

interface XhsAuthorScheduleUpdatePayload {
  interval_minutes?: number
  max_notes?: number
  enabled?: boolean
}

interface SyncTaskState {
  id: number
  status: string
  progress: number
  error?: string | null
}

/** 定时采集页签的「小红书博主自动采集」卡片状态与动作。 */
export function useXhsAuthorSchedules() {
  const schedules = ref<XhsAuthorSchedule[]>([])
  const eligibleBloggers = ref<XhsEligibleBlogger[]>([])
  const loading = ref(false)
  const creating = ref(false)
  const updatingId = ref<number | null>(null)
  const togglingId = ref<number | null>(null)
  const runningId = ref<number | null>(null)
  const deletingId = ref<number | null>(null)
  const bulkBusy = ref(false)
  const fetchAllBusy = ref(false)
  const syncing = ref(false)
  const syncProgress = ref(0)
  const syncMessage = ref('')
  let syncPollSeq = 0

  async function loadSchedules() {
    loading.value = true
    try {
      const { data } = await apiClient.get<XhsAuthorSchedule[]>('/scraper/xhs-author-schedules')
      schedules.value = Array.isArray(data) ? data : []
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载小红书博主排期失败'))
    } finally {
      loading.value = false
    }
  }

  async function loadEligibleBloggers() {
    try {
      const { data } = await apiClient.get<XhsEligibleBlogger[]>(
        '/scraper/xhs-author-schedules/eligible-bloggers',
      )
      eligibleBloggers.value = Array.isArray(data) ? data : []
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载小红书博主失败'))
    }
  }

  async function createSchedule(payload: XhsAuthorScheduleCreatePayload): Promise<boolean> {
    if (creating.value) return false
    creating.value = true
    try {
      await apiClient.post('/scraper/xhs-author-schedules', payload)
      Message.success('已创建小红书博主自动采集排期')
      await Promise.all([loadSchedules(), loadEligibleBloggers()])
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '创建小红书博主排期失败'))
      return false
    } finally {
      creating.value = false
    }
  }

  async function updateSchedule(
    id: number,
    payload: XhsAuthorScheduleUpdatePayload,
  ): Promise<boolean> {
    if (updatingId.value !== null || togglingId.value !== null) return false
    try {
      if ('enabled' in payload) togglingId.value = id
      else updatingId.value = id
      await apiClient.patch(`/scraper/xhs-author-schedules/${id}`, payload)
      Message.success('小红书博主排期已更新')
      await loadSchedules()
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '更新小红书博主排期失败'))
      return false
    } finally {
      updatingId.value = null
      togglingId.value = null
    }
  }

  async function deleteSchedule(id: number): Promise<boolean> {
    if (deletingId.value !== null) return false
    deletingId.value = id
    try {
      await apiClient.delete(`/scraper/xhs-author-schedules/${id}`)
      Message.success('已删除；不再自动采集该博主')
      await Promise.all([loadSchedules(), loadEligibleBloggers()])
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '删除小红书博主排期失败'))
      return false
    } finally {
      deletingId.value = null
    }
  }

  async function runNow(id: number): Promise<boolean> {
    if (runningId.value !== null) return false
    runningId.value = id
    try {
      const { data } = await apiClient.post<{ message: string; task_id: number }>(
        `/scraper/xhs-author-schedules/${id}/run`,
      )
      Message.success(data.message || `已提交小红书采集任务 #${data.task_id}`)
      await loadSchedules()
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '立即执行小红书博主排期失败'))
      return false
    } finally {
      runningId.value = null
    }
  }

  async function bulkEnable(intervalMinutes: number, maxNotes: number): Promise<boolean> {
    if (bulkBusy.value || syncing.value || fetchAllBusy.value) return false
    bulkBusy.value = true
    try {
      const { data } = await apiClient.post<{ message: string }>(
        '/scraper/xhs-author-schedules/bulk',
        {
          interval_minutes: intervalMinutes,
          max_notes: maxNotes,
          enable_existing: true,
        },
      )
      Message.success(data.message || '已补齐小红书博主自动采集排期')
      await Promise.all([loadSchedules(), loadEligibleBloggers()])
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '批量开启小红书自动采集失败'))
      return false
    } finally {
      bulkBusy.value = false
    }
  }

  async function syncFollowing(): Promise<boolean> {
    if (syncing.value || bulkBusy.value || fetchAllBusy.value) return false
    syncing.value = true
    syncProgress.value = 0
    syncMessage.value = ''
    const seq = ++syncPollSeq
    try {
      const { data } = await apiClient.post<{ task_id: number; message: string }>(
        '/scraper/xhs-follow-sync',
      )
      syncMessage.value = data.message || '正在同步关注列表…'
      let task: SyncTaskState | null = null
      // 关注同步需要启动浏览器并等待接口，慢的时候可能超过 3 分钟；
      // 给足 15 分钟轮询，仍超时则不误报失败，提示用户去任务中心查看。
      for (let i = 0; i < 600; i += 1) {
        if (seq !== syncPollSeq) return false
        const resp = await apiClient.get<SyncTaskState>(`/tasks/${data.task_id}`)
        task = resp.data
        syncProgress.value = Number(task.progress) || 0
        if (!['pending', 'running'].includes(task.status)) break
        await new Promise((resolve) => setTimeout(resolve, 1500))
      }
      if (!task || ['pending', 'running'].includes(task.status)) {
        syncMessage.value = '关注同步仍在后台执行，请稍后在任务中心查看结果'
        Message.warning(syncMessage.value)
        return true
      }
      if (task.status === 'failed') {
        throw new Error(task.error || '小红书关注列表同步失败')
      }
      if (task.status === 'cancelled') {
        throw new Error('小红书关注列表同步已取消')
      }
      const full = await apiClient.get<{ result: Record<string, unknown> | null }>(
        `/tasks/${data.task_id}/result`,
      )
      const message = String(full.data?.result?.message || '')
      syncMessage.value = message || '小红书关注列表同步完成'
      Message.success(syncMessage.value)
      await Promise.all([loadEligibleBloggers(), loadSchedules()])
      return true
    } catch (e) {
      const message = getApiErrorMessage(e, '同步关注列表失败')
      syncMessage.value = message
      Message.error(message)
      return false
    } finally {
      syncing.value = false
    }
  }

  async function fetchAllHistory(): Promise<boolean> {
    if (fetchAllBusy.value || syncing.value || bulkBusy.value) return false
    fetchAllBusy.value = true
    try {
      const { data } = await apiClient.post<{
        task_id: number
        blogger_count: number
        message: string
      }>('/scraper/xhs-author-schedules/fetch-all-history')
      Message.success(
        `${
          data.message || `已提交全量历史采集任务 #${data.task_id}（${data.blogger_count} 位博主）`
        }；请在「采集任务」页签查看进度`,
      )
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '提交全量历史采集失败'))
      return false
    } finally {
      fetchAllBusy.value = false
    }
  }

  onUnmounted(() => {
    syncPollSeq += 1
  })

  return {
    schedules,
    eligibleBloggers,
    loading,
    creating,
    updatingId,
    togglingId,
    runningId,
    deletingId,
    bulkBusy,
    fetchAllBusy,
    syncing,
    syncProgress,
    syncMessage,
    loadSchedules,
    loadEligibleBloggers,
    createSchedule,
    updateSchedule,
    deleteSchedule,
    runNow,
    bulkEnable,
    syncFollowing,
    fetchAllHistory,
  }
}
