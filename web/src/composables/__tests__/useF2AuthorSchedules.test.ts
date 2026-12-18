/** f2 博主独立排期 composable：接口路径、载荷与错误提示接线。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/api/client', () => ({ default: mocks }))
vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { f2ScheduleIntervalLabel, useF2AuthorSchedules } from '../useF2AuthorSchedules'

const SCHEDULE = {
  id: 3,
  author_sec_user_id: 'sec-a',
  author_name: '里香',
  enabled: true,
  interval_minutes: 4320,
  since_days: 7,
  last_run_at: null,
  next_run_at: null,
  last_task_id: null,
  run_count: 0,
  last_error: null,
  created_at: '2026-12-18T00:00:00Z',
  updated_at: '2026-12-18T00:00:00Z',
}

describe('useF2AuthorSchedules', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.get.mockResolvedValue({ data: [SCHEDULE] })
    mocks.post.mockResolvedValue({ data: { message: '已提交任务', task_id: 9 } })
    mocks.patch.mockResolvedValue({ data: SCHEDULE })
    mocks.delete.mockResolvedValue({ data: { deleted: 1 } })
  })

  it('加载列表使用独立 f2-schedules 接口', async () => {
    const state = useF2AuthorSchedules()
    await state.loadSchedules()

    expect(mocks.get).toHaveBeenCalledWith('/scraper/f2-schedules')
    expect(state.schedules.value).toEqual([SCHEDULE])
  })

  it('创建排期下发日期窗口与启用状态，并刷新列表', async () => {
    const state = useF2AuthorSchedules()
    const ok = await state.createSchedule({
      author_sec_user_id: 'sec-a',
      interval_minutes: 4320,
      since_days: 7,
      enabled: true,
    })

    expect(ok).toBe(true)
    expect(mocks.post).toHaveBeenCalledWith('/scraper/f2-schedules', {
      author_sec_user_id: 'sec-a',
      interval_minutes: 4320,
      since_days: 7,
      enabled: true,
    })
    expect(mocks.get).toHaveBeenCalledWith('/scraper/f2-schedules')
    expect(mocks.message.success).toHaveBeenCalledWith('已创建 f2 博主独立排期')
  })

  it('启用状态走 PATCH，显式 null 日期窗口也会下发', async () => {
    const state = useF2AuthorSchedules()
    await state.updateSchedule(3, { enabled: false })
    expect(mocks.patch).toHaveBeenLastCalledWith('/scraper/f2-schedules/3', {
      enabled: false,
    })

    await state.updateSchedule(3, { since_days: null, interval_minutes: 1440 })
    expect(mocks.patch).toHaveBeenLastCalledWith('/scraper/f2-schedules/3', {
      since_days: null,
      interval_minutes: 1440,
    })
  })

  it('立即执行和删除使用对应子资源路径', async () => {
    const state = useF2AuthorSchedules()
    await state.runNow(3)
    expect(mocks.post).toHaveBeenCalledWith('/scraper/f2-schedules/3/run')

    await state.deleteSchedule(3)
    expect(mocks.delete).toHaveBeenCalledWith('/scraper/f2-schedules/3')
  })

  it('失败时提示接口返回的中文错误', async () => {
    mocks.post.mockRejectedValueOnce({ response: { data: { detail: '已有进行中任务' } } })
    const state = useF2AuthorSchedules()
    expect(await state.runNow(3)).toBe(false)
    expect(mocks.message.error).toHaveBeenCalledWith('已有进行中任务')
  })

  it('间隔标签覆盖预设值与自定义值', () => {
    expect(f2ScheduleIntervalLabel(1440)).toBe('每天')
    expect(f2ScheduleIntervalLabel(43200)).toBe('每 30 天')
    expect(f2ScheduleIntervalLabel(45)).toBe('45 分钟')
  })
})
