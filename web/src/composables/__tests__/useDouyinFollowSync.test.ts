/** 抖音关注同步 composable：提交任务、轮询完成、失败提示。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  syncDouyinFollows: vi.fn(),
  pollTask: vi.fn(),
  stopPolling: vi.fn(),
  task: {
    value: null as null | { id: number; status: string; total: number; done: number },
  },
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: { syncDouyinFollows: mocks.syncDouyinFollows },
}))

vi.mock('@/composables/useTaskPolling', () => ({
  useTaskPolling: () => ({
    task: mocks.task,
    pollTask: mocks.pollTask,
    stopPolling: mocks.stopPolling,
  }),
}))

import { useDouyinFollowSync } from '../useDouyinFollowSync'

describe('useDouyinFollowSync', () => {
  beforeEach(() => {
    Object.values(mocks).forEach((item) => {
      if (typeof item === 'function') (item as ReturnType<typeof vi.fn>).mockReset()
    })
    mocks.task.value = null
    vi.restoreAllMocks()
  })

  it('提交成功后轮询，完成时汇报统计并刷新列表', async () => {
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const onFinished = vi.fn()
    mocks.syncDouyinFollows.mockResolvedValue({
      task_id: 9,
      message: '已提交抖音关注同步任务',
    })
    mocks.pollTask.mockImplementation((_id: number, onDone: (r: unknown) => void) => {
      onDone({
        following_total: 120,
        followed: 8,
        not_followed: 110,
        unknown: 2,
      })
    })
    const sync = useDouyinFollowSync(onFinished)

    await sync.sync()

    expect(mocks.syncDouyinFollows).toHaveBeenCalledTimes(1)
    expect(mocks.pollTask).toHaveBeenCalledWith(9, expect.any(Function))
    expect(success).toHaveBeenCalledWith('已提交抖音关注同步任务')
    expect(success.mock.calls.some((call) => String(call[0]).includes('已关注 8'))).toBe(true)
    expect(onFinished).toHaveBeenCalledTimes(1)
  })

  it('提交失败显示后端原因，不启动轮询', async () => {
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    mocks.syncDouyinFollows.mockRejectedValue({
      response: { data: { detail: '请先填写我的主页链接' } },
    })
    const sync = useDouyinFollowSync(vi.fn())

    await sync.sync()

    expect(error).toHaveBeenCalledWith('请先填写我的主页链接')
    expect(mocks.pollTask).not.toHaveBeenCalled()
  })

  it('终止轮询透传到 stop', () => {
    const sync = useDouyinFollowSync(vi.fn())
    sync.stop()
    expect(mocks.stopPolling).toHaveBeenCalled()
  })
})
