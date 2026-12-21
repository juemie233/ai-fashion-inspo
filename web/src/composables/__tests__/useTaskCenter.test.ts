/**
 * 任务中心 composable（useTaskCenter）回归测试。
 *
 * 任务中心已改为服务端统一接口 GET /tasks/unified（服务端分页/筛选 + 服务端
 * has_active / has_failed_scraper）。本文件覆盖：
 * - 任务操作（取消/删除/暂停/恢复）仍按来源走对接口，并触发当前页重新加载；
 * - 统一条目按 source 正确归一化为队列/采集任务（保留 claimed_by 等字段）；
 * - hasActive / hasFailedScraper 以服务端响应为准，不从当前页行数据猜测。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'
import { useTaskCenter } from '../useTaskCenter'
import type { UnifiedTasksResponse } from '@/types/task'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

const msgMock = () => ({ close: () => {} })

/** 统一接口返回的队列任务原始行（保留 source 与原始字段） */
function queueRaw(over: Record<string, unknown> = {}) {
  return {
    source: 'queue',
    id: 5,
    type: 'batch_analyze',
    status: 'pending',
    progress: 0,
    total: 10,
    done: 0,
    result: null,
    error: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    claimed_by: null,
    ...over,
  }
}

/** 统一接口返回的采集任务原始行 */
function scraperRaw(over: Record<string, unknown> = {}) {
  return {
    source: 'scraper',
    id: 3,
    platform: 'xiaohongshu',
    status: 'pending',
    config: null,
    items_found: 0,
    items_added: 0,
    error: '用户手动取消',
    started_at: null,
    finished_at: null,
    created_at: '2026-01-01T00:00:00Z',
    ...over,
  }
}

function unifiedResponse(
  items: unknown[],
  over: Partial<UnifiedTasksResponse> = {},
): { data: UnifiedTasksResponse } {
  return {
    data: {
      items: items as UnifiedTasksResponse['items'],
      total: items.length,
      page: 1,
      size: 20,
      has_active: false,
      has_failed_scraper: false,
      ...over,
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.get.mockResolvedValue(unifiedResponse([]))
})

/** 组件外调用时 usePolling 不注册卸载清理，测试里必须自己停掉轮询定时器：
 *  加载到 has_active 后 watch 会自动 startPoll，残留的 interval 会跨用例持续调用 mock。 */
const activeCenters: ReturnType<typeof useTaskCenter>[] = []
function makeTaskCenter() {
  const tc = useTaskCenter()
  activeCenters.push(tc)
  return tc
}

afterEach(() => {
  for (const tc of activeCenters.splice(0)) tc.stopPoll()
})

describe('useTaskCenter.cancelTask 取消任务', () => {
  it('队列 pending 任务取消 = 物理删除：调用 /tasks/{id}/cancel 并重新加载当前页', async () => {
    const successSpy = vi.spyOn(Message, 'success').mockImplementation(msgMock)
    let items: unknown[] = [queueRaw()]
    mocks.get.mockImplementation(() =>
      Promise.resolve(unifiedResponse(items, { total: items.length, page: 1 })),
    )
    mocks.post.mockResolvedValue({ data: { message: '任务已删除', task_id: 5, deleted: true } })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    expect(tc.tasks.value).toHaveLength(1)

    items = [] // 服务端已物理删除
    await tc.cancelTask(tc.tasks.value[0]!)

    expect(mocks.post).toHaveBeenCalledWith('/tasks/5/cancel')
    expect(successSpy).toHaveBeenCalledWith('任务已删除')
    expect(tc.tasks.value.find((x) => x.id === 5)).toBeUndefined()
    expect(tc.total.value).toBe(0)
  })

  it('采集任务取消：走 /scraper/tasks/{id}/cancel，记录保留、仅提示已取消', async () => {
    const successSpy = vi.spyOn(Message, 'success').mockImplementation(msgMock)
    mocks.get.mockImplementation(() =>
      Promise.resolve(unifiedResponse([scraperRaw({ status: 'cancelled' })])),
    )
    mocks.post.mockResolvedValue({ data: { message: '任务已取消' } })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    expect(tc.tasks.value).toHaveLength(1)

    await tc.cancelTask(tc.tasks.value[0]!)

    expect(mocks.post).toHaveBeenCalledWith('/scraper/tasks/3/cancel')
    expect(successSpy).toHaveBeenCalledWith('任务已取消')
    // 采集任务记录保留在列表中（不应用删除语义），source 保持 scraper
    expect(tc.tasks.value.some((x) => x.source === 'scraper' && x.id === 3)).toBe(true)
  })

  it('后端 400 拒绝时展示错误详情，不触发重新加载', async () => {
    const errorSpy = vi.spyOn(Message, 'error').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(unifiedResponse([queueRaw({ status: 'running' })]))
    mocks.post.mockRejectedValue({
      response: { data: { detail: '仅等待中的任务可以取消并删除（当前状态 running）' } },
    })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()

    await tc.cancelTask(tc.tasks.value[0]!)

    expect(mocks.post).toHaveBeenCalledWith('/tasks/5/cancel')
    expect(errorSpy).toHaveBeenCalledWith('仅等待中的任务可以取消并删除（当前状态 running）')
    expect(mocks.get).not.toHaveBeenCalled()
    expect(Message.success).not.toHaveBeenCalled()
  })
})

describe('useTaskCenter.deleteTask 删除任务', () => {
  it('队列任务走通用删除接口 /tasks/{id} 并重新加载', async () => {
    const successSpy = vi.spyOn(Message, 'success').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(unifiedResponse([queueRaw({ status: 'cancelled' })]))
    mocks.delete.mockResolvedValue({ data: { message: '任务已删除', task_id: 5, deleted: true } })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    mocks.get.mockClear()
    await tc.deleteTask(tc.tasks.value[0]!)

    expect(mocks.delete).toHaveBeenCalledWith('/tasks/5')
    expect(successSpy).toHaveBeenCalledWith('已删除')
    expect(mocks.get).toHaveBeenCalledWith('/tasks/unified', {
      params: { page: 1, size: 20 },
    })
  })

  it('采集任务走采集专用删除接口 /scraper/tasks/{id}，不误走通用接口', async () => {
    const successSpy = vi.spyOn(Message, 'success').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(unifiedResponse([scraperRaw({ status: 'cancelled' })]))
    mocks.delete.mockResolvedValue({ data: { message: '已删除' } })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    await tc.deleteTask(tc.tasks.value[0]!)

    expect(mocks.delete).toHaveBeenCalledWith('/scraper/tasks/3')
    expect(successSpy).toHaveBeenCalledWith('已删除')
  })

  it('删除失败时提示后端错误详情', async () => {
    const errorSpy = vi.spyOn(Message, 'error').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(unifiedResponse([queueRaw({ status: 'running' })]))
    mocks.delete.mockRejectedValue({
      response: { data: { detail: '任务状态为 running，不能删除' } },
    })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    await tc.deleteTask(tc.tasks.value[0]!)

    expect(mocks.delete).toHaveBeenCalledWith('/tasks/5')
    expect(errorSpy).toHaveBeenCalledWith('任务状态为 running，不能删除')
  })
})

describe('useTaskCenter.pauseTask / resumeTask 暂停恢复', () => {
  it('暂停：调用 /tasks/{id}/pause 并刷新当前页', async () => {
    const successSpy = vi.spyOn(Message, 'success').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(
      unifiedResponse([queueRaw({ id: 7, type: 'tag_network_analyze', status: 'running' })]),
    )
    mocks.post.mockResolvedValue({ data: { message: '任务已暂停', task_id: 7 } })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    await tc.pauseTask(tc.tasks.value[0]!)

    expect(mocks.post).toHaveBeenCalledWith('/tasks/7/pause')
    expect(successSpy).toHaveBeenCalledWith('任务已暂停')
  })

  it('恢复：调用 /tasks/{id}/resume 并刷新当前页', async () => {
    const successSpy = vi.spyOn(Message, 'success').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(
      unifiedResponse([queueRaw({ id: 7, type: 'tag_network_analyze', status: 'paused' })]),
    )
    mocks.post.mockResolvedValue({ data: { message: '任务已恢复', task_id: 7 } })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    await tc.resumeTask(tc.tasks.value[0]!)

    expect(mocks.post).toHaveBeenCalledWith('/tasks/7/resume')
    expect(successSpy).toHaveBeenCalledWith('任务已恢复')
  })

  it('后端 409 拒绝（如暂停收尾中）时展示后端 detail，不假装成功', async () => {
    const errorSpy = vi.spyOn(Message, 'error').mockImplementation(msgMock)
    mocks.get.mockResolvedValue(unifiedResponse([queueRaw({ id: 7, status: 'paused' })]))
    mocks.post.mockRejectedValue({
      response: { data: { detail: '任务正在暂停收尾，请稍后重试恢复' } },
    })

    const tc = makeTaskCenter()
    await tc.loadTasks()
    await tc.resumeTask(tc.tasks.value[0]!)

    expect(mocks.post).toHaveBeenCalledWith('/tasks/7/resume')
    expect(errorSpy).toHaveBeenCalledWith('任务正在暂停收尾，请稍后重试恢复')
    expect(Message.success).not.toHaveBeenCalled()
  })
})

describe('useTaskCenter 统一列表归一化与排序', () => {
  it('按 source 归一化队列/采集任务：保留 claimed_by 与采集字段，顺序遵循服务端', async () => {
    mocks.get.mockResolvedValue(
      unifiedResponse(
        [
          queueRaw({
            id: 7,
            status: 'paused',
            claimed_by: 'worker-1',
            created_at: '2026-09-20T08:00:00Z',
            updated_at: '2026-09-20T08:00:00Z',
          }),
          queueRaw({
            id: 9,
            status: 'success',
            created_at: '2026-09-21T10:00:00Z',
            updated_at: '2026-09-21T10:00:00Z',
          }),
          scraperRaw({ id: 3, status: 'completed' }),
        ],
        { total: 3 },
      ),
    )

    const tc = makeTaskCenter()
    await tc.loadTasks()

    expect(tc.tasks.value.map((t) => `${t.source}:${t.id}`)).toEqual([
      'queue:7',
      'queue:9',
      'scraper:3',
    ])
    const paused = tc.tasks.value[0]!
    expect(paused.status).toBe('paused')
    expect(paused.claimed_by).toBe('worker-1')
    // 采集任务 completed 归一化为 success，平台转中文
    const scraper = tc.tasks.value[2]!
    expect(scraper.type).toBe('scraper')
    expect(scraper.status).toBe('success')
    expect(scraper.title).toContain('小红书')
  })

  it('运行中优先、排队中按创建时间正序、暂停/终态倒序展示', async () => {
    mocks.get.mockResolvedValue(
      unifiedResponse(
        [
          queueRaw({
            id: 1,
            status: 'success',
            created_at: '2026-01-02T00:00:00Z',
          }),
          queueRaw({
            id: 2,
            status: 'pending',
            created_at: '2026-01-02T00:00:00Z',
          }),
          queueRaw({
            id: 3,
            status: 'running',
            created_at: '2026-01-01T00:00:00Z',
          }),
          queueRaw({
            id: 4,
            status: 'paused',
            created_at: '2026-01-03T00:00:00Z',
          }),
          queueRaw({
            id: 5,
            status: 'pending',
            created_at: '2026-01-01T00:00:00Z',
          }),
        ],
        { total: 5 },
      ),
    )

    const tc = makeTaskCenter()
    await tc.loadTasks()

    expect(tc.tasks.value.map((t) => t.id)).toEqual([3, 5, 2, 4, 1])
  })

  it('total 使用服务端 total（不按当前页长度计算）', async () => {
    mocks.get.mockResolvedValue(unifiedResponse([queueRaw()], { total: 123 }))
    const tc = makeTaskCenter()
    await tc.loadTasks()
    expect(tc.total.value).toBe(123)
    expect(tc.pageCount.value).toBe(7)
  })
})

describe('useTaskCenter.hasActive / hasFailedScraper 活动态判定（服务端字段）', () => {
  it('hasActive 以服务端 has_active 为准（当前页无运行中行也可能为 true）', async () => {
    mocks.get.mockResolvedValue(
      unifiedResponse([queueRaw({ status: 'success' })], { has_active: true }),
    )
    const tc = makeTaskCenter()
    await tc.loadTasks()
    expect(tc.hasActive.value).toBe(true)
  })

  it('当前页有运行中行但服务端 has_active=false 时，以服务端为准', async () => {
    mocks.get.mockResolvedValue(
      unifiedResponse([queueRaw({ status: 'running' })], { has_active: false }),
    )
    const tc = makeTaskCenter()
    await tc.loadTasks()
    expect(tc.hasActive.value).toBe(false)
  })

  it('hasFailedScraper 使用服务端 has_failed_scraper（与当前页行无关）', async () => {
    mocks.get.mockResolvedValue(
      unifiedResponse([queueRaw({ status: 'failed' })], { has_failed_scraper: true }),
    )
    const tc = makeTaskCenter()
    await tc.loadTasks()
    expect(tc.hasFailedScraper.value).toBe(true)
  })
})
