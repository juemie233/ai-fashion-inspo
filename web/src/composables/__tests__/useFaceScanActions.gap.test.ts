/**
 * 人脸扫描任务控制（`useFaceScanActions`）**补缺用例**：
 * 轮询回调细节、自动匹配接续跟踪、取消的 pending/fallback 分支、scope 销毁与进行中状态。
 *
 * 既有测试覆盖了开始扫描/匹配/取消的主路径。本文件重点锁 12-11 后新增的
 * 「扫描勾选自动匹配 → 扫描结束后接续跟踪 match 任务」，以及只会在慢网络/卸载时
 * 出现的分支：
 *
 * - refresh 按 taskId 在当前 scan/match 中查找，找不到返回 null；
 * - onIdle 只在 `scan.result.match_task_id` 指向运行中的 match 时才续跟，且只续一次；
 * - 取消的 `data.message` 缺省回退「任务已取消」；仅聚类运行中给出「暂不支持取消」；
 * - 组件卸载后 shouldStop 置真；未提供 clusterTask 时取消逻辑也不崩。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, ref, type Ref } from 'vue'

const mocks = vi.hoisted(() => ({
  startFaceScan: vi.fn(),
  fetchFaceScanTask: vi.fn(),
  runFaceMatch: vi.fn(),
  clientPost: vi.fn(),
  pollTaskUntilIdle: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warning: vi.fn(),
}))

vi.mock('@/api/faceScan', () => ({
  startFaceScan: mocks.startFaceScan,
  fetchFaceScanTask: mocks.fetchFaceScanTask,
  runFaceMatch: mocks.runFaceMatch,
}))

vi.mock('@/api/client', () => ({
  default: { post: mocks.clientPost },
}))

vi.mock('@/utils/taskPollUntilIdle', () => ({
  pollTaskUntilIdle: mocks.pollTaskUntilIdle,
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return {
    ...actual,
    Message: {
      success: mocks.success,
      error: mocks.error,
      info: mocks.info,
      warning: mocks.warning,
    },
  }
})

import { useFaceScanActions } from '../useFaceScanActions'

const API_DETAIL = { response: { data: { detail: '后端说明' } } }

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

function makeActions(
  over: Partial<Record<string, unknown>> = {},
  opts: {
    omitCluster?: boolean
    refreshTasks?: () => Promise<void>
    refreshAll?: () => Promise<void>
  } = {},
) {
  const scanTask = ref(over.scanTask ?? null)
  const matchTask = ref(over.matchTask ?? null)
  const clusterTask = ref(over.clusterTask ?? null)
  const starting = ref(false)
  const cancelling = ref(false)
  const matching = ref(false)
  const refreshTasks = vi.fn<() => Promise<void>>(opts.refreshTasks ?? (async () => {}))
  const refreshAll = vi.fn<() => Promise<void>>(opts.refreshAll ?? (async () => {}))
  const detailChecked = ref(new Set<number>([1, 2]))
  const api = useFaceScanActions({
    scanTask: scanTask as never,
    matchTask: matchTask as never,
    ...(opts.omitCluster ? {} : { clusterTask: clusterTask as never }),
    scope: ref(over.scope ?? 'incremental') as Ref<'incremental' | 'semi' | 'all'>,
    autoMatch: ref(over.autoMatch ?? true) as Ref<boolean>,
    starting,
    cancelling,
    matching,
    detailChecked: detailChecked as never,
    refreshTasks,
    refreshAll,
  })
  return {
    api,
    scanTask,
    matchTask,
    clusterTask,
    starting,
    cancelling,
    matching,
    refreshTasks,
    refreshAll,
    detailChecked,
  }
}

/** 取最近一次轮询 options 并断言其形状 */
type PollOpts = {
  taskId: number
  intervalMs: number
  refresh: () => Promise<{ id: number; status: string } | null>
  shouldStop?: () => boolean
  onError?: (error: unknown) => void
  onIdle: () => Promise<void>
}

function lastPollOpts(): PollOpts {
  return mocks.pollTaskUntilIdle.mock.calls.at(-1)![0] as PollOpts
}

describe('useFaceScanActions 补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.startFaceScan.mockResolvedValue({ task_id: 7, total: 120 })
    mocks.runFaceMatch.mockResolvedValue({ task_id: 8 })
    mocks.fetchFaceScanTask.mockResolvedValue({ scan_task: null, match_task: null })
    mocks.clientPost.mockResolvedValue({ data: { message: '任务已取消' } })
    mocks.pollTaskUntilIdle.mockResolvedValue(undefined)
  })

  describe('轮询 refresh 与 onError', () => {
    it('refresh 写回 scan/match 状态，并按 taskId 返回对应任务', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'running' },
        match_task: { id: 8, status: 'pending' },
      })
      const { api, scanTask, matchTask } = makeActions()

      // taskId=8 → 命中 match 任务
      await api.pollUntilIdle(8)
      await expect(lastPollOpts().refresh()).resolves.toEqual({ id: 8, status: 'pending' })
      expect(scanTask.value).toEqual({ id: 7, status: 'running' })
      expect(matchTask.value).toEqual({ id: 8, status: 'pending' })

      // taskId=7 → 命中 scan 任务
      await api.pollUntilIdle(7)
      await expect(lastPollOpts().refresh()).resolves.toEqual({ id: 7, status: 'running' })

      // 目标任务不在本次返回的 scan/match 中：返回 null（轮询骨架据此收尾）
      await api.pollUntilIdle(99)
      await expect(lastPollOpts().refresh()).resolves.toBeNull()
    })

    it('任务 id 均不匹配时 refresh 返回 null（旧任务已被替换）', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 70, status: 'running' },
        match_task: { id: 80, status: 'running' },
      })
      const { api } = makeActions()

      await api.pollUntilIdle(7)
      await expect(lastPollOpts().refresh()).resolves.toBeNull()
    })

    it('onError 使用 getApiErrorMessage 转换（优先后端 detail）', async () => {
      const { api } = makeActions()
      await api.pollUntilIdle(7)

      lastPollOpts().onError?.(API_DETAIL)

      expect(mocks.error).toHaveBeenCalledWith('后端说明')
    })

    it('组件作用域销毁后 shouldStop 为真；无作用域时为假', async () => {
      const scope = effectScope()
      let inScope!: ReturnType<typeof useFaceScanActions>
      scope.run(() => {
        inScope = makeActions().api
      })
      await inScope.pollUntilIdle(7)
      const scopedOpts = lastPollOpts()
      expect(scopedOpts.shouldStop?.()).toBe(false)
      scope.stop()
      expect(scopedOpts.shouldStop?.()).toBe(true)

      const { api } = makeActions()
      await api.pollUntilIdle(7)
      expect(lastPollOpts().shouldStop?.()).toBe(false)
    })

    it('onIdle 固定刷新结果区（不带 followAutoMatch 时即使有运行中 match 也不续跟）', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'success', result: { match_task_id: 9 } },
        match_task: { id: 9, status: 'running' },
      })
      const { api, refreshAll } = makeActions()

      await api.pollUntilIdle(7)
      const opts = lastPollOpts()
      await opts.refresh() // 把 scan/match 状态写进 refs
      await opts.onIdle()

      expect(refreshAll).toHaveBeenCalledTimes(1)
      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(1)
    })
  })

  describe('扫描后接续跟踪自动匹配', () => {
    it('scan.result.match_task_id 指向运行中的 match：续跟该 match，且不再递归', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'success', result: { match_task_id: 9 } },
        match_task: { id: 9, status: 'running' },
      })
      const { api, refreshAll } = makeActions()

      await api.pollUntilIdle(7, { followAutoMatch: true })
      const first = lastPollOpts()
      await first.refresh()
      await first.onIdle()

      // 第二次轮询跟踪 match 任务，且不带 followAutoMatch（避免无限接龙）
      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(2)
      const second = lastPollOpts()
      expect(second.taskId).toBe(9)
      expect(second.intervalMs).toBe(3000)
      expect(refreshAll).toHaveBeenCalledTimes(1)

      // 第二轮收尾：即使 scan 仍指向该 match，也不应再发起第三次轮询
      await second.onIdle()
      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(2)
      expect(refreshAll).toHaveBeenCalledTimes(2)
    })

    it('match 仍为 pending 也视为运行中（续跟）', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'success', result: { match_task_id: 9 } },
        match_task: { id: 9, status: 'pending' },
      })
      const { api } = makeActions()

      await api.pollUntilIdle(7, { followAutoMatch: true })
      const first = lastPollOpts()
      await first.refresh()
      await first.onIdle()

      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(2)
      expect(lastPollOpts().taskId).toBe(9)
    })

    it('match 已终态：不续跟', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'success', result: { match_task_id: 9 } },
        match_task: { id: 9, status: 'success' },
      })
      const { api } = makeActions()

      await api.pollUntilIdle(7, { followAutoMatch: true })
      const opts = lastPollOpts()
      await opts.refresh()
      await opts.onIdle()

      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(1)
    })

    it('scan.result 没有 match_task_id：不续跟', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'success' },
        match_task: { id: 9, status: 'running' },
      })
      const { api } = makeActions()

      await api.pollUntilIdle(7, { followAutoMatch: true })
      const opts = lastPollOpts()
      await opts.refresh()
      await opts.onIdle()

      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(1)
    })

    it('match_task_id 与实际 match.id 不一致：不误跟其他任务', async () => {
      mocks.fetchFaceScanTask.mockResolvedValue({
        scan_task: { id: 7, status: 'success', result: { match_task_id: 9 } },
        match_task: { id: 10, status: 'running' },
      })
      const { api } = makeActions()

      await api.pollUntilIdle(7, { followAutoMatch: true })
      const opts = lastPollOpts()
      await opts.refresh()
      await opts.onIdle()

      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(1)
    })
  })

  describe('开始扫描的进行中状态与参数', () => {
    it('按当前口径/自动匹配开关创建任务；refreshTasks 未完成前不开始轮询、starting 保持 true', async () => {
      const refreshPending = deferred<void>()
      const { api, starting, refreshTasks, detailChecked } = makeActions(
        { scope: 'all', autoMatch: false },
        { omitCluster: true, refreshTasks: () => refreshPending.promise },
      )

      const promise = api.startScan()
      // 创建任务请求返回前：starting=true，未清空勾选、未刷新、未轮询
      expect(starting.value).toBe(true)
      await Promise.resolve()
      await Promise.resolve()

      expect(mocks.startFaceScan).toHaveBeenCalledWith('all', false)
      // 任务已创建：上一轮勾选已清空，但 refreshTasks 未完成前不开始轮询
      expect(detailChecked.value.size).toBe(0)
      expect(mocks.pollTaskUntilIdle).not.toHaveBeenCalled()
      expect(mocks.success).toHaveBeenCalledWith('扫描任务已创建（待扫 120 个素材）')

      refreshPending.resolve(undefined)
      await promise

      expect(refreshTasks).toHaveBeenCalled()
      expect(detailChecked.value.size).toBe(0)
      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledTimes(1)
      expect(starting.value).toBe(false)
    })

    it('创建扫描任务失败：保留勾选、不复位成「已清空」、starting 复位', async () => {
      mocks.startFaceScan.mockRejectedValue(API_DETAIL)
      const { api, starting, detailChecked, refreshTasks } = makeActions()

      await api.startScan()

      expect(mocks.error).toHaveBeenCalledWith('后端说明')
      expect(detailChecked.value.size).toBe(2)
      expect(refreshTasks).not.toHaveBeenCalled()
      expect(mocks.pollTaskUntilIdle).not.toHaveBeenCalled()
      expect(starting.value).toBe(false)
    })

    it('全库重匹配进行中 matching=true；失败时透出后端文案', async () => {
      const pending = deferred<{ task_id: number }>()
      mocks.runFaceMatch.mockReturnValueOnce(pending.promise)
      const { api, matching } = makeActions()

      const promise = api.startMatch()
      expect(matching.value).toBe(true)
      pending.resolve({ task_id: 8 })
      await promise
      expect(matching.value).toBe(false)
      expect(mocks.success).toHaveBeenCalledWith('全库重匹配任务已创建')

      mocks.runFaceMatch.mockRejectedValueOnce(API_DETAIL)
      await api.startMatch()
      expect(mocks.error).toHaveBeenCalledWith('后端说明')
      expect(matching.value).toBe(false)
    })
  })

  describe('取消任务的分支', () => {
    it('pending 状态的扫描任务也可取消', async () => {
      const { api } = makeActions({ scanTask: { id: 21, status: 'pending' } })

      await api.cancelTask()

      expect(mocks.clientPost).toHaveBeenCalledWith('/tasks/21/cancel')
    })

    it('仅 match 为 pending：取消 match', async () => {
      const { api } = makeActions({
        scanTask: { id: 11, status: 'success' },
        matchTask: { id: 22, status: 'pending' },
      })

      await api.cancelTask()

      expect(mocks.clientPost).toHaveBeenCalledWith('/tasks/22/cancel')
    })

    it('取消进行中 cancelling=true；回包无 message 时回退「任务已取消」', async () => {
      const pending = deferred<{ data: Record<string, unknown> }>()
      mocks.clientPost.mockReturnValueOnce(pending.promise)
      const { api, cancelling, refreshTasks } = makeActions({
        scanTask: { id: 11, status: 'running' },
      })

      const promise = api.cancelTask()
      expect(cancelling.value).toBe(true)

      pending.resolve({ data: {} })
      await promise

      expect(cancelling.value).toBe(false)
      expect(mocks.success).toHaveBeenCalledWith('任务已取消')
      expect(refreshTasks).toHaveBeenCalled()
    })

    it('取消回包带自定义 message 时原样使用', async () => {
      mocks.clientPost.mockResolvedValue({ data: { message: '已取消扫描任务 #11' } })
      const { api } = makeActions({ scanTask: { id: 11, status: 'running' } })

      await api.cancelTask()

      expect(mocks.success).toHaveBeenCalledWith('已取消扫描任务 #11')
    })

    it('仅聚类 pending 运行：提示暂不支持取消；未传 clusterTask 时静默返回', async () => {
      const { api } = makeActions({
        scanTask: { id: 11, status: 'success' },
        matchTask: null,
        clusterTask: { id: 31, status: 'pending' },
      })

      await api.cancelTask()

      expect(mocks.info).toHaveBeenCalledWith('聚合聚类任务通常很快完成，暂不支持取消')
      expect(mocks.clientPost).not.toHaveBeenCalled()

      // 未提供 clusterTask：旧调用方不传该字段也不能抛错
      const legacy = makeActions({ scanTask: null, matchTask: null }, { omitCluster: true })
      await legacy.api.cancelTask()
      expect(mocks.error).not.toHaveBeenCalled()
      expect(mocks.clientPost).not.toHaveBeenCalled()
    })

    it('取消失败透出后端文案且不复位成已取消', async () => {
      mocks.clientPost.mockRejectedValue(API_DETAIL)
      const { api, refreshTasks } = makeActions({ scanTask: { id: 11, status: 'running' } })

      await api.cancelTask()

      expect(mocks.error).toHaveBeenCalledWith('后端说明')
      expect(mocks.success).not.toHaveBeenCalled()
      expect(refreshTasks).not.toHaveBeenCalled()
    })
  })
})
