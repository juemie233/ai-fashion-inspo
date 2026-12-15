/* eslint-disable vue/one-component-per-file -- 每个用例内聚一个最小挂载组件，便于验证卸载清理 */

/**
 * 轮询 seam（`usePolling`）**补缺用例**：重叠 tick 跳过、默认 immediate、
 * 错误静默、组件卸载自动停止与「卸载后晚到的 start 不得起定时器」。
 *
 * 既有测试覆盖了 start 幂等、stop、running 与 onError 主路径；本文件补的是
 * 12-11 后新增的 `unmounted` 保护、inFlight 并发保护，以及组件级清理路径。
 * 全部使用 fake timers，不依赖真实时间。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'
import { usePolling } from '../usePolling'

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

async function flush() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve()
}

describe('usePolling 补缺', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('上一次 tick 尚未结束：下一次定时触发被跳过，结束后恢复', async () => {
    const pending = deferred<void>()
    const cb = vi.fn().mockReturnValueOnce(pending.promise).mockResolvedValue(undefined)
    const { start, stop } = usePolling({ intervalMs: 1000, callback: cb, immediate: false })

    start()
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)

    // 慢请求还没回来：这一拍不能再打一次，避免并发风暴
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)

    pending.resolve()
    await flush()
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(2)
    stop()
  })

  it('缺省 immediate=true：start 立即执行一次', () => {
    const cb = vi.fn()
    const { start, stop } = usePolling({ intervalMs: 1000, callback: cb })
    start()
    expect(cb).toHaveBeenCalledTimes(1)
    stop()
  })

  it('未提供 onError：回调失败被静默吞掉，后续轮询继续且无未处理 rejection', async () => {
    const cb = vi.fn().mockRejectedValue(new Error('boom'))
    const { start, stop } = usePolling({ intervalMs: 1000, callback: cb, immediate: false })

    start()
    await vi.advanceTimersByTimeAsync(1000)
    await vi.advanceTimersByTimeAsync(1000)

    expect(cb).toHaveBeenCalledTimes(2)
    stop()
  })

  it('回调同步抛错同样交给 onError，不中断轮询', async () => {
    const error = new Error('sync boom')
    const onError = vi.fn()
    const cb = vi.fn().mockImplementationOnce(() => {
      throw error
    })
    const { start, stop } = usePolling({
      intervalMs: 1000,
      callback: cb,
      onError,
      immediate: false,
    })

    start()
    await vi.advanceTimersByTimeAsync(1000)
    expect(onError).toHaveBeenCalledWith(error)

    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(2)
    stop()
  })

  it('stop 后可以重新 start（重建定时器）', async () => {
    const cb = vi.fn()
    const { start, stop, running } = usePolling({
      intervalMs: 1000,
      callback: cb,
      immediate: false,
    })

    start()
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)

    stop()
    await vi.advanceTimersByTimeAsync(2000)
    expect(cb).toHaveBeenCalledTimes(1)
    expect(running.value).toBe(false)

    start()
    expect(running.value).toBe(true)
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(2)
    stop()
  })

  it('组件内使用：卸载自动停止，卸载后晚到的 start 不再创建定时器', async () => {
    const cb = vi.fn()
    let api!: ReturnType<typeof usePolling>
    const Comp = defineComponent({
      setup() {
        api = usePolling({ intervalMs: 1000, callback: cb, immediate: false })
        api.start()
        return () => h('div', 'polling')
      },
    })

    const wrapper = mount(Comp)
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)
    expect(api.running.value).toBe(true)

    wrapper.unmount()
    expect(api.running.value).toBe(false)
    await vi.advanceTimersByTimeAsync(2000)
    expect(cb).toHaveBeenCalledTimes(1)

    // 卸载后异步回调里再 start：不得创建无人清理的定时器
    api.start()
    expect(api.running.value).toBe(false)
    await vi.advanceTimersByTimeAsync(3000)
    expect(cb).toHaveBeenCalledTimes(1)
  })

  it('autoCleanup=false：组件卸载不自动停止轮询（需调用方自己 stop）', async () => {
    const cb = vi.fn()
    let api!: ReturnType<typeof usePolling>
    const Comp = defineComponent({
      setup() {
        api = usePolling({
          intervalMs: 1000,
          callback: cb,
          immediate: false,
          autoCleanup: false,
        })
        api.start()
        return () => h('div', 'polling')
      },
    })

    const wrapper = mount(Comp)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(1000)
    expect(cb).toHaveBeenCalledTimes(1)

    api.stop()
    await vi.advanceTimersByTimeAsync(2000)
    expect(cb).toHaveBeenCalledTimes(1)
  })
})
