/**
 * 任务中心 composable（useTaskCenter）**补齐用例**：
 *
 * - 改用 GET /tasks/unified 服务端分页/筛选（params page/size/status/type）；
 * - 筛选变化重置 page=1 并加载；分页器改页码触发加载；当前页越界自动夹取并重拉；
 * - 删除后按当前页重载并夹取页码；
 * - 轮询节奏固定为「有活动 5s / 空闲 15s」，空闲不停止轮询（其它页面新建任务能出现）；
 * - WS 事件：就地更新行、终态/未知任务去抖刷新当前页、断线重连立即刷新；
 * - retryFailedScraper 的 404「没有失败任务」分支。
 *
 * 轮询与 WS 用替身（不建立真实定时器/连接），只验证 useTaskCenter 自己接线是否正确。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'
import { nextTick } from 'vue'
import { flushPromises } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  delete: vi.fn(),
  pollStart: vi.fn(),
  pollStop: vi.fn(),
  pollRunning: { value: false },
  pollOptions: null as unknown,
  wsHandlers: [] as Array<{ type: string; handler: (payload: unknown) => void }>,
  wsReconnectHandlers: [] as Array<() => void>,
  actionOptions: null as unknown,
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.get, post: mocks.post, delete: mocks.delete },
}))

vi.mock('@/composables/usePolling', () => ({
  usePolling: (options: unknown) => {
    mocks.pollOptions = options
    return { start: mocks.pollStart, stop: mocks.pollStop, running: mocks.pollRunning }
  },
}))

vi.mock('@/composables/useWebSocket', () => ({
  subscribeWs: (type: string, handler: (payload: unknown) => void) => {
    mocks.wsHandlers.push({ type, handler })
    return vi.fn()
  },
  onWsReconnected: (handler: () => void) => {
    mocks.wsReconnectHandlers.push(handler)
    return vi.fn()
  },
}))

vi.mock('@/composables/useTaskActions', () => ({
  useTaskActions: (options: unknown) => {
    mocks.actionOptions = options
    return {
      cancelTask: vi.fn(),
      deleteTask: vi.fn(),
      pauseTask: vi.fn(),
      resumeTask: vi.fn(),
    }
  },
}))

import { useTaskCenter } from '../useTaskCenter'
import type { UnifiedTasksResponse } from '@/types/task'

const msgMock = () => ({ close: () => {} })

/** 统一接口返回的队列任务原始行 */
function queueRaw(id: number, status = 'pending', created_at = '2026-01-01T00:00:00Z') {
  return {
    source: 'queue',
    id,
    type: 'batch_analyze',
    status,
    progress: 0,
    total: 10,
    done: 0,
    result: null,
    error: null,
    created_at,
    updated_at: created_at,
    claimed_by: null,
  }
}

/** 统一接口返回的采集任务原始行 */
function scraperRaw(id: number, status = 'pending') {
  return {
    source: 'scraper',
    id,
    platform: 'xiaohongshu',
    status,
    config: null,
    items_found: 0,
    items_added: 0,
    error: null,
    started_at: null,
    finished_at: null,
    created_at: '2026-01-01T00:00:00Z',
  }
}

interface UnifiedMeta {
  total?: number
  page?: number
  has_active?: boolean
  has_failed_scraper?: boolean
}

/** 让 /tasks/unified 返回指定列表（默认 total=items.length） */
function mockUnified(items: unknown[] = [], meta: UnifiedMeta = {}) {
  mocks.get.mockImplementation((url: string) => {
    if (url === '/tasks/unified') {
      const data: UnifiedTasksResponse = {
        items: items as UnifiedTasksResponse['items'],
        total: meta.total ?? items.length,
        page: meta.page ?? 1,
        size: 20,
        has_active: meta.has_active ?? false,
        has_failed_scraper: meta.has_failed_scraper ?? false,
      }
      return Promise.resolve({ data })
    }
    return Promise.resolve({ data: {} })
  })
}

/** 取用例注入的轮询配置（start 时解析的 intervalMs/callback） */
function pollConfig(): { intervalMs: () => number; callback: () => void } {
  return mocks.pollOptions as { intervalMs: () => number; callback: () => void }
}

/** 当前轮询间隔（intervalMs 是 getter，需要在变更后重新求值） */
function currentPollInterval(): number {
  return pollConfig().intervalMs()
}

/** 统计 /tasks/unified 调用次数 */
function unifiedCalls(): number {
  return mocks.get.mock.calls.filter((call) => call[0] === '/tasks/unified').length
}

function taskEvent(over: Record<string, unknown> = {}) {
  return {
    event: 'progress',
    task_id: 5,
    task_type: 'batch_analyze',
    status: 'running',
    progress: 50,
    done: 5,
    total: 10,
    error: null,
    ...over,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.wsHandlers.length = 0
  mocks.wsReconnectHandlers.length = 0
  mocks.pollRunning.value = false
  mockUnified()
  vi.spyOn(Message, 'success').mockImplementation(msgMock)
  vi.spyOn(Message, 'error').mockImplementation(msgMock)
  vi.spyOn(Message, 'info').mockImplementation(msgMock)
  vi.spyOn(Message, 'warning').mockImplementation(msgMock)
})

afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('loadTasks 加载与错误（/tasks/unified 服务端分页）', () => {
  it('请求 /tasks/unified?page&size，归一化两类来源并采用服务端 total/标志位', async () => {
    mockUnified([queueRaw(1, 'success'), scraperRaw(2, 'pending')], {
      total: 37,
      has_active: true,
      has_failed_scraper: true,
    })
    const tc = useTaskCenter()

    await tc.loadTasks()

    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
    expect(tc.tasks.value).toHaveLength(2)
    expect(tc.tasks.value.some((t) => t.source === 'queue' && t.type === 'batch_analyze')).toBe(
      true,
    )
    expect(tc.tasks.value.some((t) => t.source === 'scraper' && t.type === 'scraper')).toBe(true)
    expect(tc.total.value).toBe(37)
    expect(tc.pageCount.value).toBe(2)
    expect(tc.hasActive.value).toBe(true)
    expect(tc.hasFailedScraper.value).toBe(true)
    expect(tc.loading.value).toBe(false)
  })

  it('状态/类型筛选作为服务端参数传给统一接口', async () => {
    const tc = useTaskCenter()
    tc.statusFilter.value = 'failed'
    tc.typeFilter.value = 'scraper'

    await tc.loadTasks()

    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20, status: 'failed', type: 'scraper' },
    })
  })

  it('加载失败：提示「加载任务失败」，loading 复位且不抛错', async () => {
    mocks.get.mockRejectedValue(new Error('network'))
    const tc = useTaskCenter()

    await expect(tc.loadTasks()).resolves.toBeUndefined()

    expect(Message.error).toHaveBeenCalledWith('加载任务失败')
    expect(tc.loading.value).toBe(false)
    expect(tc.tasks.value).toEqual([])
  })

  it('响应缺 items 字段时按空数组处理（不崩），标志位按 false 兜底', async () => {
    mocks.get.mockResolvedValue({ data: {} })
    const tc = useTaskCenter()

    await tc.loadTasks()

    expect(tc.tasks.value).toEqual([])
    expect(tc.total.value).toBe(0)
    expect(tc.hasActive.value).toBe(false)
    expect(tc.hasFailedScraper.value).toBe(false)
  })
})

describe('筛选与分页（全部走服务端）', () => {
  it('onFilterChange 把页码重置为 1 并只加载一次（不因 watch 重复请求）', async () => {
    mockUnified([queueRaw(1, 'success')], { total: 45 })
    const tc = useTaskCenter()
    await tc.loadTasks()
    expect(tc.pageCount.value).toBe(3)

    // 先切到第 3 页（watch 触发加载）
    mockUnified([], { total: 45, page: 3 })
    tc.page.value = 3
    await nextTick()
    await flushPromises()
    expect(tc.page.value).toBe(3)
    expect(mocks.get).toHaveBeenLastCalledWith('/tasks/unified', {
      params: { page: 3, size: 20 },
    })

    mocks.get.mockClear()
    mockUnified([queueRaw(1, 'failed')], { total: 1 })
    tc.statusFilter.value = 'failed'
    await tc.onFilterChange()
    await nextTick()
    await flushPromises()

    expect(tc.page.value).toBe(1)
    expect(mocks.get).toHaveBeenCalledTimes(1)
    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20, status: 'failed' },
    })
  })

  it('分页器改页码：watch(page) 触发服务端加载下一页', async () => {
    mockUnified([queueRaw(1, 'success')], { total: 45 })
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()

    tc.page.value = 2
    await nextTick()
    await flushPromises()

    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 2, size: 20 },
    })
  })

  it('当前页越界（总数缩减）时夹取到最后一页并重拉', async () => {
    let shrunk = false
    mocks.get.mockImplementation((url: string, opts?: { params?: { page?: number } }) => {
      if (url !== '/tasks/unified') return Promise.resolve({ data: {} })
      const page = opts?.params?.page ?? 1
      const total = shrunk ? 21 : 45
      const items = shrunk
        ? page === 2
          ? [queueRaw(21)]
          : []
        : Array.from({ length: 20 }, (_, index) => queueRaw(page * 20 - 19 + index))
      return Promise.resolve({
        data: {
          items,
          total,
          page,
          size: 20,
          has_active: false,
          has_failed_scraper: false,
        },
      })
    })
    const tc = useTaskCenter()
    await tc.loadTasks()
    expect(tc.pageCount.value).toBe(3)

    shrunk = true
    tc.page.value = 3
    await nextTick()
    await flushPromises()

    expect(tc.page.value).toBe(2)
    expect(tc.total.value).toBe(21)
    expect(tc.tasks.value.map((t) => t.id)).toEqual([21])
    expect(mocks.get).toHaveBeenLastCalledWith('/tasks/unified', {
      params: { page: 2, size: 20 },
    })
  })

  it('onFilterChange 页码本来就是 1 时也重新加载当前页', async () => {
    mockUnified([], { total: 0 })
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()

    await tc.onFilterChange()

    expect(mocks.get).toHaveBeenCalledTimes(1)
    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
  })
})

describe('轮询间隔与生命周期（有活动 5s / 空闲 15s，空闲不停）', () => {
  it('空闲 15s、有活动 5s；WS 连接状态不再影响间隔', async () => {
    mockUnified([], { has_active: false })
    const tc = useTaskCenter()
    await tc.loadTasks()
    expect(currentPollInterval()).toBe(15000)

    mockUnified([queueRaw(1, 'running')], { has_active: true })
    await tc.loadTasks()
    expect(currentPollInterval()).toBe(5000)
    void tc
  })

  it('服务端 has_active 决定间隔（即使当前页没有活动行也按 5s）', async () => {
    mockUnified([queueRaw(1, 'success')], { has_active: true })
    const tc = useTaskCenter()
    await tc.loadTasks()
    expect(currentPollInterval()).toBe(5000)
    void tc
  })

  it('轮询间隔变化且轮询正在跑时：stop + start 重建定时器', async () => {
    mockUnified([], { has_active: false })
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.pollRunning.value = true
    await nextTick()

    mockUnified([], { has_active: true })
    await tc.loadTasks()
    await nextTick()

    expect(mocks.pollStop).toHaveBeenCalled()
    expect(mocks.pollStart).toHaveBeenCalled()
  })

  it('轮询回调：空闲也继续加载（不 stopPoll），保证其它页面新建任务能出现', async () => {
    mockUnified([], { has_active: false })
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()
    mocks.pollStop.mockClear()

    await pollConfig().callback()
    await flushPromises()

    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
    expect(mocks.pollStop).not.toHaveBeenCalled()
  })

  it('有活动任务时轮询回调刷新当前页', async () => {
    mockUnified([queueRaw(1, 'running')], { has_active: true })
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()

    await pollConfig().callback()
    await flushPromises()

    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
  })

  it('尚未启动轮询时出现活动任务：watch(hasActive) 自动启动轮询', async () => {
    mockUnified([], { has_active: false })
    const tc = useTaskCenter()
    await tc.loadTasks()
    expect(mocks.pollStart).not.toHaveBeenCalled()

    mockUnified([queueRaw(1, 'running')], { has_active: true })
    await tc.loadTasks()
    await nextTick()

    expect(mocks.pollStart).toHaveBeenCalled()
  })
})

describe('retryFailedScraper 重试失败采集任务', () => {
  it('成功：提示后端 message（缺省「已重试」）并刷新当前页', async () => {
    mocks.post.mockResolvedValueOnce({ data: { message: '已重试 2 个采集任务' } })
    mockUnified([], { has_failed_scraper: true })
    const tc = useTaskCenter()

    await tc.retryFailedScraper()

    expect(mocks.post).toHaveBeenCalledWith('/scraper/tasks/retry-failed')
    expect(Message.success).toHaveBeenCalledWith('已重试 2 个采集任务')
    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
    expect(tc.retrying.value).toBe(false)
  })

  it('响应无 message 时提示「已重试」', async () => {
    mocks.post.mockResolvedValueOnce({ data: {} })
    const tc = useTaskCenter()

    await tc.retryFailedScraper()

    expect(Message.success).toHaveBeenCalledWith('已重试')
  })

  it('404（没有失败任务）：用 info 提示，不当作错误', async () => {
    mocks.post.mockRejectedValueOnce({ response: { status: 404 } })
    const tc = useTaskCenter()

    await tc.retryFailedScraper()

    expect(Message.info).toHaveBeenCalledWith('没有失败任务')
    expect(Message.error).not.toHaveBeenCalled()
    expect(tc.retrying.value).toBe(false)
  })

  it('其它失败：info 展示后端 detail', async () => {
    mocks.post.mockRejectedValueOnce({
      response: { status: 500, data: { detail: '采集进程未启动' } },
    })
    const tc = useTaskCenter()

    await tc.retryFailedScraper()

    expect(Message.info).toHaveBeenCalledWith('采集进程未启动')
    expect(tc.retrying.value).toBe(false)
  })
})

describe('删除后按当前页重新加载并夹取页码', () => {
  it('第 2 页唯一任务被删除后：页码夹到 1，reload 重新加载第 1 页', async () => {
    let serverItems: unknown[] = [queueRaw(21, 'pending')]
    let serverTotal = 21
    mocks.get.mockImplementation((url: string, opts?: { params?: { page?: number } }) => {
      if (url !== '/tasks/unified') return Promise.resolve({ data: {} })
      const page = opts?.params?.page ?? 1
      return Promise.resolve({
        data: {
          items: page === 2 ? serverItems : Array.from({ length: 20 }, (_, i) => queueRaw(i + 1)),
          total: serverTotal,
          page,
          size: 20,
          has_active: false,
          has_failed_scraper: false,
        },
      })
    })
    const tc = useTaskCenter()
    await tc.loadTasks()
    expect(tc.pageCount.value).toBe(2)

    tc.page.value = 2
    await nextTick()
    await flushPromises()
    expect(tc.tasks.value.map((t) => t.id)).toEqual([21])

    const options = mocks.actionOptions as {
      onQueueTaskDeleted?: (task: { id: number; source: string }) => void
      reload?: () => Promise<void>
    }
    // 模拟后端已物理删除
    serverItems = []
    serverTotal = 20
    options.onQueueTaskDeleted?.({ id: 21, source: 'queue' })
    await nextTick()

    expect(tc.tasks.value.find((t) => t.id === 21)).toBeUndefined()
    expect(tc.page.value).toBe(1)

    mocks.get.mockClear()
    await options.reload?.()
    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
    expect(tc.total.value).toBe(20)
  })
})

describe('WebSocket task_event 推送', () => {
  it('订阅类型是 task_event', () => {
    useTaskCenter()
    expect(mocks.wsHandlers[0]?.type).toBe('task_event')
  })

  it('匹配到队列行：就地更新 progress/done/total/status，不触发全量刷新', async () => {
    mockUnified([queueRaw(5, 'pending')])
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()

    mocks.wsHandlers[0]!.handler(taskEvent())

    const row = tc.tasks.value.find((t) => t.id === 5)
    expect(row?.progress).toBe(50)
    expect(row?.done).toBe(5)
    expect(row?.status).toBe('running')
    expect(mocks.get).not.toHaveBeenCalled()
  })

  it('事件缺字段时只更新提供的字段，不把已有进度重置', async () => {
    mockUnified([queueRaw(5, 'running')])
    const tc = useTaskCenter()
    await tc.loadTasks()
    const before = tc.tasks.value.find((t) => t.id === 5)!
    mocks.get.mockClear()
    vi.useFakeTimers()

    // 只带 status 的终态事件：progress/done/total 不出现时保持原值
    mocks.wsHandlers[0]!.handler({
      event: 'success',
      task_id: 5,
      task_type: 'batch_analyze',
      status: 'success',
    })

    const row = tc.tasks.value.find((t) => t.id === 5)!
    expect(row.status).toBe('success')
    expect(row.progress).toBe(before.progress)
    expect(row.done).toBe(before.done)
    expect(row.total).toBe(before.total)

    // 终态触发的去抖刷新也要消费掉，避免残留真实定时器
    await vi.advanceTimersByTimeAsync(300)
  })

  it('failed 事件把后端错误写入行内 error，并去抖刷新当前页', async () => {
    mockUnified([queueRaw(5, 'running')])
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()
    vi.useFakeTimers()

    mocks.wsHandlers[0]!.handler(
      taskEvent({ event: 'failed', status: 'failed', error: 'GPU 显存不足' }),
    )

    // 先去抖窗口内断言就地写入的错误（全量刷新会用服务端原始行覆盖本地行）
    const row = tc.tasks.value.find((t) => t.id === 5)
    expect(row?.error).toBe('GPU 显存不足')

    // 终态 → 去抖后刷新当前页一次
    await vi.advanceTimersByTimeAsync(300)
    expect(unifiedCalls()).toBe(1)
  })

  it('无效载荷（null / task_id 非数字）直接忽略', async () => {
    mockUnified([queueRaw(5, 'pending')])
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()
    vi.useFakeTimers()

    mocks.wsHandlers[0]!.handler(null)
    mocks.wsHandlers[0]!.handler({ task_id: 'bad' })
    await vi.advanceTimersByTimeAsync(300)

    expect(mocks.get).not.toHaveBeenCalled()
    expect(tc.tasks.value).toHaveLength(1)
  })

  it('列表里没有的任务：去抖 300ms 后刷新一次（多个事件合并）', async () => {
    mockUnified([queueRaw(1, 'running')])
    const tc = useTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()
    vi.useFakeTimers()

    mocks.wsHandlers[0]!.handler(taskEvent({ task_id: 99 }))
    mocks.wsHandlers[0]!.handler(taskEvent({ task_id: 98 }))
    await vi.advanceTimersByTimeAsync(299)
    expect(mocks.get).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1)
    // 两个事件只触发一次当前页刷新
    expect(unifiedCalls()).toBe(1)
    expect(mocks.get).toHaveBeenLastCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
    expect(tc.tasks.value).toHaveLength(1)
  })

  it('断线重连成功：立即（0ms）刷新当前页补齐漏掉的事件', async () => {
    mockUnified([queueRaw(1, 'running')])
    useTaskCenter()
    await nextTick()
    mocks.get.mockClear()
    vi.useFakeTimers()

    mocks.wsReconnectHandlers[0]!()
    await vi.advanceTimersByTimeAsync(0)

    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
  })
})
