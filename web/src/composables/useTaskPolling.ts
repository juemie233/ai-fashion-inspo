/** 通用后台任务轮询 composable：创建任务后轮询进度直至终态。
 *
 * 进度来源双通道：WS task_event 推送（即时合并 API 广播的 pause/cancel 等事件）+
 * 1s 轮询（主通道，不因 WS 已连接而放慢——worker 是独立进程，其 task_event 实际到不了
 * API 前端，只靠 WS 降频会让进度条与终态长时间不更新）。
 *
 * 终态必须通过 GET /tasks/{id}/result 拉取完整 result 再回调 onDone；详情接口只返回
 * 裁剪后的 result_summary，WS 终态事件也不带 result，只有补拉失败时才降级到摘要/当前值。
 * 终态副作用由 settled 标记保证只执行一次，异步补拉带代际号与任务 id 双重校验防陈旧。
 *
 * 轮询因不可恢复原因停止（连续失败 5 次 / 任务被删除 404）时：
 * - 404 立即停止（重试无意义）并提示「任务不存在或已被删除」；
 * - 连续失败 5 次：提示后停止（原有行为）；
 * - 传入可选 `onError` 时回调调用方（用于复位 loading、允许手动刷新重新接管）；
 *   不传时保持原有停止/提示行为，现有调用方无需修改。
 */

import { ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import apiClient from '@/api/client'
import { fetchTaskResult } from '@/api/tasks'
import type { TaskStatus } from '@/types/tagAdvanced'
import { isTaskTerminalStatus } from '@/types/task'
import { subscribeWs } from '@/composables/useWebSocket'

/** 任务轮询正常间隔（毫秒）：终端轮询保持 1s，不再因 WS 连接降频 */
const POLL_NORMAL_MS = 1000
/** 任务轮询失败重试间隔（毫秒） */
const POLL_RETRY_MS = 3000

/** useTaskPolling 可选配置（不传时保持既有行为，兼容所有现有调用方） */
interface UseTaskPollingOptions {
  /**
   * 轮询因不可恢复原因被停止时回调（连续失败达到上限、任务已被删除 404）。
   *
   * 用于调用方复位 loading / 允许手动刷新重新接管；正常终态（成功/失败/取消）不触发。
   */
  onError?: (error: unknown) => void
  /** 正常轮询间隔（毫秒或动态 getter）；默认 1s */
  pollIntervalMs?: number | (() => number)
  /** 连续失败重试间隔；默认 3s */
  failureRetryMs?: number
  /** 连续失败多少次后停止；默认 5 次 */
  failureLimit?: number
  /** 成功终态是否补拉 /tasks/{id}/result；默认 true */
  fetchResultOnSuccess?: boolean
}

export function useTaskPolling(options: UseTaskPollingOptions = {}) {
  const task = ref<TaskStatus | null>(null)
  let timer: ReturnType<typeof setTimeout> | null = null
  let seq = 0 // 代际号：stop/重启时自增，使在途请求返回后不再续排
  let settled = false // 终态幂等标记：WS 推送与轮询合流后，终态副作用只执行一次
  let settling = false // 终态补拉在途标记：避免轮询与 WS 同时触发两次补拉
  let settleSeq = 0 // 终态结算代际号：stop/新轮询/新结算时自增，使旧补拉失效
  let currentOnDone: ((result: Record<string, unknown> | null) => void) | null = null

  /** 通知调用方轮询已因不可恢复原因停止；回调异常不能反过来打断收尾 */
  function notifyError(error: unknown) {
    try {
      options.onError?.(error)
    } catch {
      /* 调用方回调异常不影响轮询收尾 */
    }
  }

  function stopPolling() {
    seq += 1
    // 停止后不再允许在途的终态补拉触发 onDone（页面已关/已切换任务）
    settleSeq += 1
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
  }

  /** 终态收尾：校验代际与任务 id 后只执行一次副作用（onDone / 失败提示 / 取消提示） */
  function finishSettlement(
    data: TaskStatus,
    result: Record<string, unknown> | null,
    token: number,
    onDone: (result: Record<string, unknown> | null) => void,
  ) {
    if (token !== settleSeq || task.value?.id !== data.id) return
    if (settled) return
    settled = true
    settling = false
    task.value = { ...data, result }
    if (data.status === 'success') {
      onDone(result)
    } else if (data.status === 'failed') {
      Message.error(`任务失败：${data.error || '未知错误'}`)
    } else {
      Message.info('任务已取消')
    }
  }

  /**
   * 处理终态快照：成功时先拉完整 /tasks/{id}/result，失败才降级到快照里的摘要结果；
   * 异步补拉期间用 settleSeq + 任务 id 双校验，旧任务的响应不能覆盖/结算新任务。
   */
  function settleTerminal(
    data: TaskStatus,
    onDone: (result: Record<string, unknown> | null) => void,
  ) {
    if (settled || settling) return
    settling = true
    // 先停掉轮询链（清定时器并让在途轮询失效），再开启本次结算代际
    stopPolling()
    const token = ++settleSeq
    const targetId = data.id
    const stillCurrent = () => token === settleSeq && task.value?.id === targetId
    task.value = data
    if (data.status !== 'success' || options.fetchResultOnSuccess === false) {
      finishSettlement(data, data.result ?? null, token, onDone)
      return
    }
    void fetchTaskResult(targetId)
      .then((res) => {
        if (!stillCurrent()) return
        // 响应 id 必须与当前任务一致：不一致时不能把别的任务结果套到当前任务上，降级摘要
        const full =
          res.id === targetId ? (res.result ?? data.result ?? null) : (data.result ?? null)
        finishSettlement(data, full, token, onDone)
      })
      .catch(() => {
        if (!stillCurrent()) return
        // 完整结果补拉失败：降级到详情接口返回的 result_summary（旧行为兜底）
        finishSettlement(data, data.result ?? null, token, onDone)
      })
  }

  /**
   * 统一处理一次任务快照（轮询返回 / WS 推送合流后共用）：更新状态 + 终态副作用。
   * 成功时先补拉完整结果再以结果调用 onDone(result)；失败/取消自动提示；settled 保证幂等。
   */
  function handleSnapshot(
    data: TaskStatus,
    onDone: (result: Record<string, unknown> | null) => void,
  ) {
    if (!isTaskTerminalStatus(data.status)) {
      task.value = data
      return
    }
    settleTerminal(data, onDone)
  }

  /**
   * 轮询任务直至终态（固定约 1 秒一次，不因 WS 连接降频）。
   * 成功时以完整任务结果调用 onDone(result)；失败/取消自动提示。
   */
  function pollTask(taskId: number, onDone: (result: Record<string, unknown> | null) => void) {
    stopPolling()
    settled = false
    settling = false
    currentOnDone = onDone
    // 先清空旧任务：避免上一个任务的 WS 事件/迟到响应合流到新任务
    task.value = null
    const mySeq = seq
    let consecutiveFailures = 0

    const poll = async () => {
      if (mySeq !== seq) return
      try {
        const { data } = await apiClient.get<TaskStatus>(`/tasks/${taskId}`)
        if (mySeq !== seq) return
        consecutiveFailures = 0
        handleSnapshot(data, onDone)
        if (mySeq === seq && task.value && !isTaskTerminalStatus(task.value.status)) {
          const interval =
            typeof options.pollIntervalMs === 'function'
              ? options.pollIntervalMs()
              : (options.pollIntervalMs ?? POLL_NORMAL_MS)
          timer = setTimeout(poll, interval)
        }
      } catch (e) {
        if (mySeq !== seq) return
        // 任务不存在（pending 取消 = 物理删除 / 记录被清理）：重试无意义，立即停止并通知调用方
        const status = (e as { response?: { status?: number } } | null | undefined)?.response
          ?.status
        if (status === 404) {
          stopPolling()
          Message.info('任务不存在或已被删除，已停止轮询')
          notifyError(e)
          return
        }
        consecutiveFailures += 1
        if (consecutiveFailures >= (options.failureLimit ?? 5)) {
          stopPolling()
          Message.error('获取任务状态多次失败，已停止轮询，请稍后手动刷新')
          notifyError(e)
          return
        }
        timer = setTimeout(poll, options.failureRetryMs ?? POLL_RETRY_MS)
      }
    }
    poll()
  }

  // WS 推送合流：收到当前跟踪任务的 task_event 时即时合并进度/状态，
  // 终态事件与轮询返回走同一处理（settled/settling 保证副作用只执行一次）。
  // 注意：WS 事件不带 result，终态成功必须补拉 GET /tasks/{id}/result。
  subscribeWs('task_event', (raw) => {
    if (settled || settling) return
    const ev = raw as {
      task_id?: number
      status?: string
      progress?: number
      done?: number
      total?: number
      error?: string | null
    }
    const current = task.value
    if (!current || !ev || ev.task_id !== current.id) return
    handleSnapshot(
      {
        ...current,
        status: (ev.status as TaskStatus['status']) ?? current.status,
        progress: typeof ev.progress === 'number' ? ev.progress : current.progress,
        done: typeof ev.done === 'number' ? ev.done : current.done,
        total: typeof ev.total === 'number' ? ev.total : current.total,
        error: ev.error !== undefined ? ev.error : current.error,
      },
      currentOnDone ?? (() => {}),
    )
  })

  return { task, pollTask, stopPolling }
}
