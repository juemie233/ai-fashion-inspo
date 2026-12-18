/** 小红书博主自动采集 composable：接口路径、载荷、关注同步轮询与错误提示。 */

import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'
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

import { useXhsAuthorSchedules } from '../useXhsAuthorSchedules'

const SCHEDULE = {
  id: 3,
  blogger_id: 7,
  blogger_name: '小红书博主',
  platform_user_id: 'uid7',
  profile_url: 'https://www.xiaohongshu.com/user/profile/uid7',
  enabled: true,
  interval_minutes: 1440,
  max_notes: 30,
  next_run_at: null,
  last_run_at: null,
  last_task_id: null,
  run_count: 0,
  last_error: null,
  created_at: '2026-12-18T00:00:00Z',
  updated_at: '2026-12-18T00:00:00Z',
}

function useComposable() {
  let api!: ReturnType<typeof useXhsAuthorSchedules>
  const Comp = defineComponent({
    setup() {
      api = useXhsAuthorSchedules()
      return () => h('div')
    },
  })
  const wrapper = mount(Comp)
  return { api, wrapper }
}

describe('useXhsAuthorSchedules', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.get.mockImplementation(async (url: string) => {
      if (url === '/scraper/xhs-author-schedules') return { data: [SCHEDULE] }
      if (url === '/scraper/xhs-author-schedules/eligible-bloggers') {
        return {
          data: [
            {
              id: 7,
              name: '小红书博主',
              platform_user_id: 'uid7',
              profile_url: SCHEDULE.profile_url,
              has_schedule: true,
              can_schedule: true,
            },
          ],
        }
      }
      if (url === '/tasks/9') {
        return { data: { id: 9, status: 'success', progress: 100, error: null } }
      }
      if (url === '/tasks/9/result') {
        return { data: { id: 9, result: { message: '关注列表 2 人：新增 1 位' } } }
      }
      return { data: null }
    })
    mocks.post.mockResolvedValue({ data: { message: '已提交', task_id: 9 } })
    mocks.patch.mockResolvedValue({ data: SCHEDULE })
    mocks.delete.mockResolvedValue({ data: { deleted: 1 } })
  })

  it('加载排期与可配置博主', async () => {
    const { api } = useComposable()
    await api.loadSchedules()
    await api.loadEligibleBloggers()

    expect(mocks.get).toHaveBeenCalledWith('/scraper/xhs-author-schedules')
    expect(mocks.get).toHaveBeenCalledWith('/scraper/xhs-author-schedules/eligible-bloggers')
    expect(api.schedules.value).toEqual([SCHEDULE])
    expect(api.eligibleBloggers.value[0].has_schedule).toBe(true)
  })

  it('创建/更新/删除/立即执行走对应接口', async () => {
    const { api } = useComposable()
    await api.createSchedule({
      blogger_id: 7,
      interval_minutes: 1440,
      max_notes: 30,
      enabled: true,
    })
    expect(mocks.post).toHaveBeenCalledWith('/scraper/xhs-author-schedules', {
      blogger_id: 7,
      interval_minutes: 1440,
      max_notes: 30,
      enabled: true,
    })

    await api.updateSchedule(3, { enabled: false })
    expect(mocks.patch).toHaveBeenCalledWith('/scraper/xhs-author-schedules/3', {
      enabled: false,
    })

    await api.runNow(3)
    expect(mocks.post).toHaveBeenCalledWith('/scraper/xhs-author-schedules/3/run')

    await api.deleteSchedule(3)
    expect(mocks.delete).toHaveBeenCalledWith('/scraper/xhs-author-schedules/3')
  })

  it('批量开启与关注同步的载荷/轮询结果正确', async () => {
    const { api } = useComposable()
    await api.bulkEnable(60, 15)
    expect(mocks.post).toHaveBeenCalledWith('/scraper/xhs-author-schedules/bulk', {
      interval_minutes: 60,
      max_notes: 15,
      enable_existing: true,
    })

    const ok = await api.syncFollowing()
    expect(ok).toBe(true)
    expect(mocks.post).toHaveBeenCalledWith('/scraper/xhs-follow-sync')
    expect(mocks.get).toHaveBeenCalledWith('/tasks/9')
    expect(mocks.get).toHaveBeenCalledWith('/tasks/9/result')
    expect(api.syncMessage.value).toBe('关注列表 2 人：新增 1 位')
  })

  it('关注同步接口失败时展示后端中文错误', async () => {
    mocks.post.mockRejectedValueOnce({
      response: { data: { detail: '未找到小红书 Cookie' } },
    })
    const { api } = useComposable()
    expect(await api.syncFollowing()).toBe(false)
    expect(mocks.message.error).toHaveBeenCalledWith('未找到小红书 Cookie')
  })

  it('获取全部历史作品提交全量采集接口', async () => {
    mocks.post.mockResolvedValueOnce({
      data: { task_id: 88, blogger_count: 3, message: '已提交 3 位博主全量历史任务' },
    })
    const { api } = useComposable()
    expect(await api.fetchAllHistory()).toBe(true)
    expect(mocks.post).toHaveBeenCalledWith('/scraper/xhs-author-schedules/fetch-all-history')
    expect(mocks.message.success).toHaveBeenCalledWith(
      '已提交 3 位博主全量历史任务；请在「采集任务」页签查看进度',
    )
  })

  it('关注同步轮询超时后提示后台继续，而不是误报失败', async () => {
    vi.useFakeTimers()
    try {
      mocks.post.mockResolvedValueOnce({
        data: { task_id: 99, message: '已提交关注同步' },
      })
      mocks.get.mockImplementation(async (url: string) => {
        if (url === '/tasks/99') {
          return { data: { id: 99, status: 'running', progress: 10, error: null } }
        }
        return { data: null }
      })
      const { api } = useComposable()
      const pending = api.syncFollowing()
      await vi.runAllTimersAsync()
      expect(await pending).toBe(true)
      expect(api.syncMessage.value).toContain('仍在后台执行')
      expect(mocks.message.warning).toHaveBeenCalledWith(
        '关注同步仍在后台执行，请稍后在任务中心查看结果',
      )
      expect(mocks.message.error).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })
})
