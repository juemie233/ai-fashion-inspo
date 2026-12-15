/**
 * 后台任务轮询（`useTaskPolling`）的测试。
 *
 * 这是「创建任务 → 等结果」的唯一通道（出图、标签分析、质量审核、向量回填都用它），
 * 契约要点：
 *
 * 1. **终态成功必须拉完整结果**：GET /tasks/{id} 只返回裁剪后的 result_summary，
 *    WS task_event 也不带 result；成功终态必须再调 GET /tasks/{id}/result 才回调 onDone，
 *    补拉失败才降级到详情里的 result_summary；
 * 2. **终态副作用只执行一次**：WS 推送与轮询会同时到达终态，`settled/settling` 必须保证
 *    `onDone` 只跑一次（否则「出图 4 张」会被插两次库 / 弹两次提示）；
 * 3. **代际号（seq）与任务 id 防陈旧**：`stopPolling` / 新任务启动后，旧任务的在途
 *    轮询或结果补拉返回时不能覆盖新任务、也不能再回调 onDone；
 * 4. **固定 1s 轮询**：worker 是独立进程，其 task_event 到不了 API 前端，不能因 WS
 *    已连接而降频；WS 只用于即时合并 API 广播的 pause/cancel 等事件；
 * 5. **连续失败 5 次就停**：静默无限重试会让一个坏任务把页面拖成「一直在请求」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  subscribeWs: vi.fn(),
  handlers: new Map<string, (raw: unknown) => void>(),
}))

vi.mock('@/api/client', () => ({ default: { get: mocks.get } }))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

vi.mock('@/composables/useWebSocket', () => ({
  subscribeWs: (type: string, handler: (raw: unknown) => void) => {
    mocks.handlers.set(type, handler)
    return () => mocks.handlers.delete(type)
  },
}))

import { useTaskPolling } from '../useTaskPolling'

function status(overrides: Record<string, unknown> = {}) {
  return {
    id: 5,
    type: 'image_gen',
    status: 'running',
    progress: 10,
    done: 1,
    total: 4,
    error: null,
    result: null,
    ...overrides,
  }
}

async function flush() {
  for (let i = 0; i < 8; i += 1) await Promise.resolve()
}

describe('useTaskPolling', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    mocks.handlers.clear()
  })

  it('运行中持续轮询；成功终态先拉 /tasks/{id}/result，再以完整结果调用 onDone', async () => {
    let polls = 0
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') {
        polls += 1
        return Promise.resolve({
          data:
            polls === 1
              ? status({ progress: 25 })
              : status({ status: 'success', progress: 100, result: { files: 1 } }),
        })
      }
      if (url === '/tasks/5/result') {
        return Promise.resolve({ data: { id: 5, result: { files: 4, full: true } } })
      }
      return Promise.reject(new Error(`unexpected url ${url}`))
    })
    const onDone = vi.fn()
    const { task, pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()
    expect(task.value?.progress).toBe(25)
    expect(onDone).not.toHaveBeenCalled()
    expect(mocks.get).not.toHaveBeenCalledWith('/tasks/5/result')

    await vi.advanceTimersByTimeAsync(1000) // 下一次轮询
    await flush()
    expect(mocks.get).toHaveBeenCalledWith('/tasks/5/result')
    expect(onDone).toHaveBeenCalledWith({ files: 4, full: true })
    expect(task.value?.status).toBe('success')
    expect(task.value?.result).toEqual({ files: 4, full: true })
  })

  it('成功终态补拉 /result 失败时降级到详情接口的 result_summary', async () => {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') {
        return Promise.resolve({
          data: status({ status: 'success', progress: 100, result: { files: 1 } }),
        })
      }
      if (url === '/tasks/5/result') return Promise.reject(new Error('500'))
      return Promise.resolve({ data: {} })
    })
    const onDone = vi.fn()
    const { pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()

    expect(onDone).toHaveBeenCalledWith({ files: 1 })
  })

  it('补拉结果 id 与当前任务不一致时不能把别的任务结果套上来，降级摘要', async () => {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') {
        return Promise.resolve({
          data: status({ status: 'success', progress: 100, result: { files: 1 } }),
        })
      }
      if (url === '/tasks/5/result') {
        return Promise.resolve({ data: { id: 6, result: { files: 99 } } })
      }
      return Promise.resolve({ data: {} })
    })
    const onDone = vi.fn()
    const { pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()

    expect(onDone).toHaveBeenCalledWith({ files: 1 })
    expect(onDone).not.toHaveBeenCalledWith({ files: 99 })
  })

  it('终态副作用只执行一次（WS 推送与轮询同时到达）', async () => {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') {
        return Promise.resolve({
          data: status({ status: 'success', progress: 100, result: { files: 1 } }),
        })
      }
      if (url === '/tasks/5/result') {
        return Promise.resolve({ data: { id: 5, result: { files: 1 } } })
      }
      return Promise.resolve({ data: {} })
    })
    const onDone = vi.fn()
    const { pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()

    // 再模拟一次 WS 推送同样的终态（不带 result）
    const handler = mocks.handlers.get('task_event')!
    handler({ task_id: 5, status: 'success', progress: 100 })

    expect(onDone).toHaveBeenCalledTimes(1)
    expect(mocks.get.mock.calls.filter((call) => call[0] === '/tasks/5/result')).toHaveLength(1)
  })

  it('失败任务提示后端给的错误原因，不调用 onDone 也不补拉结果', async () => {
    mocks.get.mockResolvedValue({
      data: status({ status: 'failed', error: '显存不足' }),
    })
    const onDone = vi.fn()
    const { pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()

    expect(mocks.message.error).toHaveBeenCalledWith('任务失败：显存不足')
    expect(onDone).not.toHaveBeenCalled()
    expect(mocks.get).not.toHaveBeenCalledWith('/tasks/5/result')
  })

  it('取消的任务给 info 提示（不是错误色）', async () => {
    mocks.get.mockResolvedValue({ data: status({ status: 'cancelled' }) })
    const { pollTask } = useTaskPolling()

    pollTask(5, vi.fn())
    await flush()

    expect(mocks.message.info).toHaveBeenCalledWith('任务已取消')
    expect(mocks.message.error).not.toHaveBeenCalled()
  })

  it('连续失败 5 次后停止轮询并提示（不无限重试）', async () => {
    mocks.get.mockRejectedValue(new Error('502'))
    const { pollTask } = useTaskPolling()

    pollTask(5, vi.fn())
    await vi.advanceTimersByTimeAsync(0) // 第 1 次失败
    for (let i = 0; i < 4; i++) {
      await vi.advanceTimersByTimeAsync(3000) // 失败重试间隔 3s
    }

    expect(mocks.get).toHaveBeenCalledTimes(5)
    expect(mocks.message.error).toHaveBeenCalledWith(
      expect.stringContaining('获取任务状态多次失败'),
    )

    mocks.get.mockClear()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(mocks.get).not.toHaveBeenCalled() // 已停，不再打接口
  })

  it('连续失败 5 次停止时调用可选 onError 回调（供调用方复位 loading / 允许刷新接管）', async () => {
    mocks.get.mockRejectedValue(new Error('502'))
    const onError = vi.fn()
    const { pollTask } = useTaskPolling({ onError })

    pollTask(5, vi.fn())
    await vi.advanceTimersByTimeAsync(0) // 第 1 次失败
    for (let i = 0; i < 4; i++) {
      await vi.advanceTimersByTimeAsync(3000) // 失败重试间隔 3s
    }

    expect(mocks.get).toHaveBeenCalledTimes(5)
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError.mock.calls[0]?.[0]).toBeInstanceOf(Error)
  })

  it('任务被删除（404）视为不可恢复：立即停止轮询并回调 onError（不重试 5 次）', async () => {
    const notFound = { response: { status: 404, data: { detail: '任务不存在' } } }
    mocks.get.mockRejectedValue(notFound)
    const onError = vi.fn()
    const { pollTask } = useTaskPolling({ onError })

    pollTask(5, vi.fn())
    await vi.advanceTimersByTimeAsync(0)
    await flush()

    expect(mocks.get).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledWith(notFound)
    expect(mocks.message.info).toHaveBeenCalledWith('任务不存在或已被删除，已停止轮询')
    expect(mocks.message.error).not.toHaveBeenCalled()
    // 已停止：后续不再打接口
    mocks.get.mockClear()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(mocks.get).not.toHaveBeenCalled()
  })

  it('正常终态（失败/取消）不触发 onError（只回调 onDone 或统一提示）', async () => {
    mocks.get.mockResolvedValue({ data: status({ status: 'failed', error: '显存不足' }) })
    const onError = vi.fn()
    const { pollTask } = useTaskPolling({ onError })

    pollTask(5, vi.fn())
    await flush()

    expect(onError).not.toHaveBeenCalled()
  })

  it('stopPolling 后在途响应不再续排（页面关了不该继续请求）', async () => {
    mocks.get.mockResolvedValue({ data: status({ progress: 30 }) })
    const { pollTask, stopPolling } = useTaskPolling()

    pollTask(5, vi.fn())
    stopPolling()
    await vi.advanceTimersByTimeAsync(0)
    mocks.get.mockClear()

    await vi.advanceTimersByTimeAsync(5000)
    expect(mocks.get).not.toHaveBeenCalled()
  })

  it('终端轮询保持 1s（不因 WS 连接状态降频）', async () => {
    mocks.get.mockResolvedValue({ data: status({ progress: 40 }) })
    const { pollTask } = useTaskPolling()

    pollTask(5, vi.fn())
    await vi.advanceTimersByTimeAsync(0)
    expect(mocks.get).toHaveBeenCalledTimes(1)
    mocks.get.mockClear()

    await vi.advanceTimersByTimeAsync(1000)
    expect(mocks.get).toHaveBeenCalledTimes(1)
    expect(mocks.get).toHaveBeenCalledWith('/tasks/5')
  })

  it('WS 推送只合并「当前跟踪任务」的事件（别的任务事件忽略）', async () => {
    mocks.get.mockResolvedValue({ data: status({ progress: 10 }) })
    const { task, pollTask } = useTaskPolling()

    pollTask(5, vi.fn())
    await vi.advanceTimersByTimeAsync(0)
    await flush()
    const handler = mocks.handlers.get('task_event')!

    handler({ task_id: 999, status: 'success', progress: 100 })
    expect(task.value?.status).toBe('running') // 别的任务：不合并

    handler({ task_id: 5, progress: 60 })
    expect(task.value?.progress).toBe(60) // 本任务：合并进度
  })

  it('WS 终态事件不带 result：先补拉 /tasks/{id}/result 再走 onDone', async () => {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') return Promise.resolve({ data: status({ progress: 10 }) })
      if (url === '/tasks/5/result') {
        return Promise.resolve({ data: { id: 5, result: { files: 3, fromResult: true } } })
      }
      return Promise.resolve({ data: {} })
    })
    const onDone = vi.fn()
    const { pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()
    mocks.handlers.get('task_event')!({ task_id: 5, status: 'success' })
    await flush()

    expect(mocks.get).toHaveBeenCalledWith('/tasks/5/result')
    expect(onDone).toHaveBeenCalledWith({ files: 3, fromResult: true })
    // WS 终态不依赖再拉一次 /tasks/{id} 取快照
    expect(mocks.get.mock.calls.filter((call) => call[0] === '/tasks/5')).toHaveLength(1)
  })

  it('WS 终态补拉失败时降级到当前快照里的 result（current.result）', async () => {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') {
        return Promise.resolve({ data: status({ progress: 10, result: { files: 1 } }) })
      }
      if (url === '/tasks/5/result') return Promise.reject(new Error('502'))
      return Promise.resolve({ data: {} })
    })
    const onDone = vi.fn()
    const { pollTask } = useTaskPolling()

    pollTask(5, onDone)
    await flush()
    mocks.handlers.get('task_event')!({ task_id: 5, status: 'success' })
    await flush()

    expect(onDone).toHaveBeenCalledWith({ files: 1 })
  })

  it('异步补拉期间启动新任务：旧任务结果不能回调/覆盖新任务', async () => {
    let resolveOldResult!: (value: unknown) => void
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') return Promise.resolve({ data: status({ progress: 10 }) })
      if (url === '/tasks/5/result') {
        return new Promise((resolve) => {
          resolveOldResult = resolve
        })
      }
      if (url === '/tasks/6') return Promise.resolve({ data: status({ id: 6, progress: 5 }) })
      return Promise.resolve({ data: {} })
    })
    const onDone5 = vi.fn()
    const onDone6 = vi.fn()
    const { task, pollTask } = useTaskPolling()

    pollTask(5, onDone5)
    await flush()
    // WS 终态触发 /tasks/5/result 补拉（挂起）
    mocks.handlers.get('task_event')!({ task_id: 5, status: 'success' })
    await flush()

    // 旧任务结果还没回来就启动新任务
    pollTask(6, onDone6)
    await flush()
    expect(task.value?.id).toBe(6)

    resolveOldResult({ data: { id: 5, result: { files: 5 } } })
    await flush()

    expect(onDone5).not.toHaveBeenCalled()
    expect(task.value?.id).toBe(6)
    expect(task.value?.status).toBe('running')
  })

  it('终态补拉在途时 stopPolling：不再回调 onDone', async () => {
    let resolveResult!: (value: unknown) => void
    mocks.get.mockImplementation((url: string) => {
      if (url === '/tasks/5') {
        return Promise.resolve({ data: status({ status: 'success', result: { files: 1 } }) })
      }
      if (url === '/tasks/5/result') {
        return new Promise((resolve) => {
          resolveResult = resolve
        })
      }
      return Promise.resolve({ data: {} })
    })
    const onDone = vi.fn()
    const { pollTask, stopPolling } = useTaskPolling()

    pollTask(5, onDone)
    await flush()
    stopPolling()
    resolveResult({ data: { id: 5, result: { files: 9 } } })
    await flush()

    expect(onDone).not.toHaveBeenCalled()
  })

  it('未开始轮询时收到 WS 事件不崩（task 为空）', async () => {
    const { task } = useTaskPolling()
    const handler = mocks.handlers.get('task_event')!

    expect(() => handler({ task_id: 5, status: 'success' })).not.toThrow()
    expect(task.value).toBeNull()
  })
})
