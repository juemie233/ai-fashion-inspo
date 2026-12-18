/** f2 按博主独立排期域：列表、创建、更新、启停、立即执行与删除。 */

import { ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { getApiErrorMessage } from '@/utils/apiError'
import type { F2AuthorSchedule } from '@/types/scraper'

/** 独立排期间隔选项（分钟）；后端上限 30 天。 */
export const F2_AUTHOR_INTERVAL_OPTIONS = [
  { label: '每 1 小时', value: 60 },
  { label: '每 6 小时', value: 360 },
  { label: '每 12 小时', value: 720 },
  { label: '每天', value: 1440 },
  { label: '每 3 天', value: 4320 },
  { label: '每周', value: 10080 },
  { label: '每 14 天', value: 20160 },
  { label: '每 30 天', value: 43200 },
]

/** 间隔分钟数转中文文案；非预设值保留分钟数兜底。 */
export function f2ScheduleIntervalLabel(minutes: number): string {
  return (
    F2_AUTHOR_INTERVAL_OPTIONS.find((item) => item.value === minutes)?.label || `${minutes} 分钟`
  )
}

interface F2AuthorScheduleCreatePayload {
  author_sec_user_id: string
  interval_minutes: number
  since_days: number | null
  enabled: boolean
}

interface F2AuthorScheduleUpdatePayload {
  interval_minutes?: number
  since_days?: number | null
  enabled?: boolean
}

/** 定时采集页签的「f2 博主独立排期」卡片状态与动作。 */
export function useF2AuthorSchedules() {
  const schedules = ref<F2AuthorSchedule[]>([])
  const loading = ref(false)
  const creating = ref(false)
  const updatingId = ref<number | null>(null)
  const togglingId = ref<number | null>(null)
  const runningId = ref<number | null>(null)
  const deletingId = ref<number | null>(null)

  async function loadSchedules() {
    loading.value = true
    try {
      const { data } = await apiClient.get<F2AuthorSchedule[]>('/scraper/f2-schedules')
      schedules.value = Array.isArray(data) ? data : []
    } catch (e) {
      Message.error(getApiErrorMessage(e, '加载 f2 博主排期失败'))
    } finally {
      loading.value = false
    }
  }

  async function createSchedule(payload: F2AuthorScheduleCreatePayload): Promise<boolean> {
    if (creating.value) return false
    creating.value = true
    try {
      await apiClient.post('/scraper/f2-schedules', payload)
      Message.success('已创建 f2 博主独立排期')
      await loadSchedules()
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '创建 f2 博主排期失败'))
      return false
    } finally {
      creating.value = false
    }
  }

  async function updateSchedule(
    id: number,
    payload: F2AuthorScheduleUpdatePayload,
  ): Promise<boolean> {
    if (updatingId.value !== null || togglingId.value !== null) return false
    try {
      if ('enabled' in payload) togglingId.value = id
      else updatingId.value = id
      await apiClient.patch(`/scraper/f2-schedules/${id}`, payload)
      Message.success('f2 博主排期已更新')
      await loadSchedules()
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '更新 f2 博主排期失败'))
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
      await apiClient.delete(`/scraper/f2-schedules/${id}`)
      Message.success('已删除；该博主恢复按全局自动获取')
      await loadSchedules()
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '删除 f2 博主排期失败'))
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
        `/scraper/f2-schedules/${id}/run`,
      )
      Message.success(data.message || `已提交 f2 获取任务 #${data.task_id}`)
      await loadSchedules()
      return true
    } catch (e) {
      Message.error(getApiErrorMessage(e, '立即执行 f2 博主排期失败'))
      return false
    } finally {
      runningId.value = null
    }
  }

  return {
    schedules,
    loading,
    creating,
    updatingId,
    togglingId,
    runningId,
    deletingId,
    loadSchedules,
    createSchedule,
    updateSchedule,
    deleteSchedule,
    runNow,
  }
}
