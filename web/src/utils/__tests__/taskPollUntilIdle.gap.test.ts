/**
 * 任务轮询骨架（pollTaskUntilIdle）**补缺用例**：错误重试与提前停止。
 *
 * 既有测试只锁了「正常轮询到终态」与「换任务/取不到快照收尾」；本文件补的是
 * 事故高发的两条边界：
 *
 * 1. **刷新失败要有限次重试而非立刻退出**：一次网络抖动就把轮询终止，界面会停在
 *    「运行中」永不收尾；但失败不能无限重试，连续 3 次必须回调 onError 并停止。
 * 2. **shouldStop 在等待前后都要检查**：组件卸载/切换任务后，既不能再发一轮请求，
 *    也不能把旧任务的 onIdle 结果写回已经切走的页面。
 *
 * 全部用 fake timers 驱动，不依赖真实时间。
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import { pollTaskUntilIdle } from '../taskPollUntilIdle'

type Snapshot = { id: number; status: string } | null

/** 依次返回给定快照（用完停在最后一个） */
function sequenceOf(states: Snapshot[]) {
  let i = 0
  return vi.fn(async () => {
    const value = states[Math.min(i, states.length - 1)]
    i += 1
    return value
  })
}

describe('pollTaskUntilIdle 补缺：错误重试与提前停止', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('shouldStop 在首次等待前为真：直接返回，不刷新也不收尾', async () => {
    vi.useFakeTimers()
    const refresh = vi.fn(async () => ({ id: 7, status: 'success' }))
    const onIdle = vi.fn()

    const done = pollTaskUntilIdle({
      taskId: 7,
      intervalMs: 1000,
      refresh,
      onIdle,
      shouldStop: () => true,
    })
    await vi.advanceTimersByTimeAsync(5000)
    await done

    expect(refresh).not.toHaveBeenCalled()
    expect(onIdle).not.toHaveBeenCalled()
  })

  it('等待期间才置 shouldStop：到点后不再刷新、不收尾', async () => {
    vi.useFakeTimers()
    const refresh = vi.fn(async () => ({ id: 7, status: 'success' }))
    const onIdle = vi.fn()
    let stopped = false

    const done = pollTaskUntilIdle({
      taskId: 7,
      intervalMs: 1000,
      refresh,
      onIdle,
      shouldStop: () => stopped,
    })
    // 等待期间组件卸载：定时器到点后应先看到 shouldStop 再决定是否刷新
    stopped = true
    await vi.advanceTimersByTimeAsync(1000)
    await done

    expect(refresh).not.toHaveBeenCalled()
    expect(onIdle).not.toHaveBeenCalled()
  })

  it('连续两次刷新失败后恢复：不触发 onError，继续轮询到终态', async () => {
    vi.useFakeTimers()
    const outcomes: Array<Snapshot | Error> = [
      new Error('e1'),
      new Error('e2'),
      { id: 7, status: 'running' },
      { id: 7, status: 'success' },
    ]
    let i = 0
    const refresh = vi.fn(async () => {
      const value = outcomes[Math.min(i, outcomes.length - 1)]
      i += 1
      if (value instanceof Error) throw value
      return value
    })
    const onIdle = vi.fn()
    const onError = vi.fn()

    const done = pollTaskUntilIdle({ taskId: 7, intervalMs: 1000, refresh, onIdle, onError })
    // 两次失败（各 1s）+ running（1s）；此时还不能收尾也不能报错
    await vi.advanceTimersByTimeAsync(3000)
    expect(onError).not.toHaveBeenCalled()
    expect(onIdle).not.toHaveBeenCalled()
    expect(refresh).toHaveBeenCalledTimes(3)

    // running 后再等 1s 拿到终态，正常收尾
    await vi.advanceTimersByTimeAsync(1000)
    await done

    expect(onError).not.toHaveBeenCalled()
    expect(onIdle).toHaveBeenCalledTimes(1)
  })

  it('成功一次会清零失败计数：不连续的三次失败不触发 onError', async () => {
    vi.useFakeTimers()
    const outcomes: Array<Snapshot | Error> = [
      new Error('e1'),
      new Error('e2'),
      { id: 7, status: 'running' },
      new Error('e3'),
      new Error('e4'),
      { id: 7, status: 'success' },
    ]
    let i = 0
    const refresh = vi.fn(async () => {
      const value = outcomes[Math.min(i, outcomes.length - 1)]
      i += 1
      if (value instanceof Error) throw value
      return value
    })
    const onIdle = vi.fn()
    const onError = vi.fn()

    const done = pollTaskUntilIdle({ taskId: 7, intervalMs: 1000, refresh, onIdle, onError })
    await vi.advanceTimersByTimeAsync(6000)
    await done

    expect(onError).not.toHaveBeenCalled()
    expect(onIdle).toHaveBeenCalledTimes(1)
  })

  it('连续三次刷新失败：回调 onError 一次并停止轮询（不再收尾）', async () => {
    vi.useFakeTimers()
    const errors = [new Error('e1'), new Error('e2'), new Error('e3')]
    let i = 0
    const refresh = vi.fn(async () => {
      throw errors[Math.min(i++, errors.length - 1)]
    })
    const onIdle = vi.fn()
    const onError = vi.fn()

    const done = pollTaskUntilIdle({ taskId: 7, intervalMs: 1000, refresh, onIdle, onError })
    await vi.advanceTimersByTimeAsync(3000)
    await done

    expect(refresh).toHaveBeenCalledTimes(3)
    expect(onError).toHaveBeenCalledTimes(1)
    expect(onError).toHaveBeenCalledWith(errors[2])
    // 失败收尾不能走「任务已完成」分支，否则页面会误以为任务结束
    expect(onIdle).not.toHaveBeenCalled()

    // 停止后不再有后续刷新
    await vi.advanceTimersByTimeAsync(10000)
    expect(refresh).toHaveBeenCalledTimes(3)
  })

  it('连续三次失败且未提供 onError：静默返回，不产生未处理 rejection', async () => {
    vi.useFakeTimers()
    const refresh = vi.fn(async () => {
      throw new Error('offline')
    })
    const onIdle = vi.fn()

    const done = pollTaskUntilIdle({ taskId: 7, intervalMs: 1000, refresh, onIdle })
    await vi.advanceTimersByTimeAsync(3000)
    await expect(done).resolves.toBeUndefined()

    expect(refresh).toHaveBeenCalledTimes(3)
    expect(onIdle).not.toHaveBeenCalled()
  })

  it('onIdle 返回 Promise 时会等它完成再结束（刷新结果区后才算收尾）', async () => {
    vi.useFakeTimers()
    const refresh = sequenceOf([{ id: 7, status: 'failed' }])
    let finished = false
    const onIdle = vi.fn(async () => {
      await new Promise((resolve) => setTimeout(resolve, 500))
      finished = true
    })

    const done = pollTaskUntilIdle({ taskId: 7, intervalMs: 1000, refresh, onIdle })
    await vi.advanceTimersByTimeAsync(1000)
    // 轮询循环在 await onIdle，此时 done 还不应结束
    expect(finished).toBe(false)
    await vi.advanceTimersByTimeAsync(500)
    await done
    expect(finished).toBe(true)
  })

  it('failed/cancelled/未知状态都视为终态，各只收尾一次', async () => {
    vi.useFakeTimers()
    for (const status of ['failed', 'cancelled', 'error', 'done']) {
      const refresh = sequenceOf([{ id: 7, status }])
      const onIdle = vi.fn()
      const done = pollTaskUntilIdle({ taskId: 7, intervalMs: 1000, refresh, onIdle })
      await vi.advanceTimersByTimeAsync(1000)
      await done
      expect(onIdle, `状态 ${status} 应触发收尾`).toHaveBeenCalledTimes(1)
      expect(refresh, `状态 ${status} 不应继续轮询`).toHaveBeenCalledTimes(1)
    }
  })
})
