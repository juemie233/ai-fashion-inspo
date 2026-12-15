/**
 * 人脸聚合分组域（`useFaceClusterGroups`）**补缺用例**：
 * 人物候选分页、并发/越界回退、展开明细竞态、卸载后停止轮询与整组指派的空值边界。
 *
 * 既有测试覆盖了主流程（加载分组、展开明细、整组/勾选指派）；本文件补的是
 * 12-11 之后新加的分页与请求序号保护，以及只会在「网络慢 / 切页 / 卸载」时
 * 出现的竞态分支：
 *
 * - 聚类人物候选按 200/页拉全；后端 total 虚高但某页返回空时必须停（否则死循环）；
 * - 快速切换人物类型（博主 ↔ 模特）时旧候选响应（成功/失败）必须丢弃，不能覆盖新类型
 *   的候选、清掉已选人物或弹旧错误，loading 只由最新请求复位；
 * - 切换类型触发新候选加载时，旧类型下已选人物立即失效（新候选返回前或加载失败时
 *   都不能用旧 personId 配新 person_type 指派），新候选返回后恢复可选/可指派；
 * - 分组/明细响应过期时不能覆盖新数据，过期错误也不能清掉新列表；
 * - 末页清空后页码越界（items 为空且 total 变小）要回退到最后一页重拉；
 * - 组件卸载后 shouldStop 为真（轮询不再打请求）；
 * - `detection_ids` 缺失按空组处理（不能把 undefined 传给 map）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'

const mocks = vi.hoisted(() => ({
  confirmFaceScan: vi.fn(),
  fetchFaceClusterDetections: vi.fn(),
  fetchFaceClusterGroups: vi.fn(),
  fetchFaceClusterTask: vi.fn(),
  runFaceCluster: vi.fn(),
  pollTaskUntilIdle: vi.fn(
    async (_opts: {
      taskId: number
      intervalMs: number
      refresh: () => Promise<unknown>
      onIdle: () => unknown
      shouldStop?: () => boolean
      onError?: (error: unknown) => void
    }) => {},
  ),
  bloggerFetchList: vi.fn(),
  modelFetchList: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
  loadUnmatched: vi.fn(),
}))

vi.mock('@/api/faceScan', () => ({
  confirmFaceScan: mocks.confirmFaceScan,
  fetchFaceClusterDetections: mocks.fetchFaceClusterDetections,
  fetchFaceClusterGroups: mocks.fetchFaceClusterGroups,
  fetchFaceClusterTask: mocks.fetchFaceClusterTask,
  runFaceCluster: mocks.runFaceCluster,
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: { fetchList: mocks.bloggerFetchList },
  modelsApi: { fetchList: mocks.modelFetchList },
}))

vi.mock('@/utils/taskPollUntilIdle', () => ({
  pollTaskUntilIdle: mocks.pollTaskUntilIdle,
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { useFaceClusterGroups } from '../useFaceClusterGroups'

type Group = Parameters<ReturnType<typeof useFaceClusterGroups>['assignGroup']>[0]

function group(overrides: Record<string, unknown> = {}): Group {
  return {
    group_id: 1,
    detection_ids: [11, 12],
    size: 2,
    ...overrides,
  } as unknown as Group
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function setup() {
  return useFaceClusterGroups({ loadUnmatched: mocks.loadUnmatched })
}

const API_DETAIL = { response: { data: { detail: '后端说明' } } }

describe('useFaceClusterGroups 补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.confirmFaceScan.mockResolvedValue({ confirmed: 2, skipped: 0 })
    mocks.fetchFaceClusterDetections.mockResolvedValue({ items: [{ id: 11 }], total: 1 })
    mocks.fetchFaceClusterGroups.mockResolvedValue({
      items: [group()],
      total: 1,
      summary: { groups: 1 },
    })
    mocks.fetchFaceClusterTask.mockResolvedValue({ cluster_task: { id: 9, status: 'running' } })
    mocks.runFaceCluster.mockResolvedValue({ task_id: 9, message: '已开始聚类' })
  })

  describe('聚类人物候选', () => {
    it('博主候选分页拉全（每页 200），写入 label/value 并清空已选人物', async () => {
      mocks.bloggerFetchList
        .mockResolvedValueOnce({ items: [{ id: 1, name: '博主甲' }], total: 2 })
        .mockResolvedValueOnce({ items: [{ id: 2, name: '博主乙' }], total: 2 })
      const c = setup()
      c.clusterAssignPersonId.value = 99

      await c.loadClusterAssignOptions()

      expect(mocks.bloggerFetchList).toHaveBeenNthCalledWith(1, {
        page: 1,
        size: 200,
        sort: 'name',
      })
      expect(mocks.bloggerFetchList).toHaveBeenNthCalledWith(2, {
        page: 2,
        size: 200,
        sort: 'name',
      })
      expect(mocks.modelFetchList).not.toHaveBeenCalled()
      expect(c.clusterAssignOptions.value).toEqual([
        { label: '博主甲', value: 1 },
        { label: '博主乙', value: 2 },
      ])
      // 换候选后旧的指派目标必须清空，否则可能把整组派给了错误的人
      expect(c.clusterAssignPersonId.value).toBeUndefined()
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('模特档位使用 modelsApi；后端 total 虚高但下一页为空时停止循环', async () => {
      mocks.modelFetchList
        .mockResolvedValueOnce({ items: [{ id: 7, name: '模特甲' }], total: 999 })
        .mockResolvedValueOnce({ items: [], total: 999 })
      const c = setup()
      c.clusterAssignKind.value = 'model'

      await c.loadClusterAssignOptions()

      // 第二次拿到空页即停，不会因 total 未满足而无限翻页
      expect(mocks.modelFetchList).toHaveBeenCalledTimes(2)
      expect(c.clusterAssignOptions.value).toEqual([{ label: '模特甲', value: 7 }])
    })

    it('候选加载失败：清空候选、提示后端文案、复位 loading', async () => {
      mocks.bloggerFetchList.mockRejectedValue(API_DETAIL)
      const c = setup()
      c.clusterAssignOptions.value = [{ label: '旧候选', value: 1 }]

      await c.loadClusterAssignOptions()

      expect(c.clusterAssignOptions.value).toEqual([])
      expect(mocks.message.error).toHaveBeenCalledWith('后端说明')
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('快速切换人物类型：旧博主候选迟到不覆盖模特候选，也不清掉已选人物、不再继续翻页', async () => {
      const bloggerReq = deferred<{ items: unknown[]; total: number }>()
      const modelReq = deferred<{ items: unknown[]; total: number }>()
      mocks.bloggerFetchList.mockReturnValueOnce(bloggerReq.promise)
      mocks.modelFetchList.mockReturnValueOnce(modelReq.promise)
      const c = setup()

      const bloggerPending = c.loadClusterAssignOptions()
      expect(c.clusterAssignLoading.value).toBe(true)
      c.clusterAssignKind.value = 'model'
      const modelPending = c.loadClusterAssignOptions()
      expect(c.clusterAssignLoading.value).toBe(true)

      modelReq.resolve({ items: [{ id: 7, name: '模特甲' }], total: 1 })
      await modelPending
      expect(c.clusterAssignOptions.value).toEqual([{ label: '模特甲', value: 7 }])
      expect(c.clusterAssignLoading.value).toBe(false)

      // 用户已在「职业模特」下选好人物；随后旧博主候选才返回（total 虚高，若未丢弃还会继续翻页）
      c.clusterAssignPersonId.value = 7
      bloggerReq.resolve({ items: [{ id: 1, name: '博主甲' }], total: 400 })
      await bloggerPending

      expect(c.clusterAssignOptions.value).toEqual([{ label: '模特甲', value: 7 }])
      // 旧响应不能清掉新类型下已选好的人物，否则会出现 person_type=model + 博主 id 的误指派
      expect(c.clusterAssignPersonId.value).toBe(7)
      expect(mocks.bloggerFetchList).toHaveBeenCalledTimes(1)
      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('过期候选失败被丢弃：不弹旧错误、不清空新候选，loading 等最新请求收尾', async () => {
      const bloggerReq = deferred<{ items: unknown[]; total: number }>()
      const modelReq = deferred<{ items: unknown[]; total: number }>()
      mocks.bloggerFetchList.mockReturnValueOnce(bloggerReq.promise)
      mocks.modelFetchList.mockReturnValueOnce(modelReq.promise)
      const c = setup()

      const bloggerPending = c.loadClusterAssignOptions()
      c.clusterAssignKind.value = 'model'
      const modelPending = c.loadClusterAssignOptions()
      expect(c.clusterAssignLoading.value).toBe(true)

      bloggerReq.reject(API_DETAIL)
      await bloggerPending
      await Promise.resolve()

      // 新请求仍在途：旧请求的 finally 不能提前复位 loading，也不能弹旧错误
      expect(c.clusterAssignLoading.value).toBe(true)
      expect(mocks.message.error).not.toHaveBeenCalled()

      modelReq.resolve({ items: [{ id: 7, name: '模特甲' }], total: 1 })
      await modelPending
      expect(c.clusterAssignOptions.value).toEqual([{ label: '模特甲', value: 7 }])
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('kind 已切换但未发起新加载：旧成功响应按 kind 不匹配丢弃并复位 loading', async () => {
      const pending = deferred<{ items: unknown[]; total: number }>()
      mocks.bloggerFetchList.mockReturnValueOnce(pending.promise)
      const c = setup()

      const load = c.loadClusterAssignOptions()
      c.clusterAssignKind.value = 'model'
      pending.resolve({ items: [{ id: 1, name: '博主甲' }], total: 1 })
      await load

      expect(c.clusterAssignOptions.value).toEqual([])
      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('kind 已切换但未发起新加载：旧失败响应也不弹错误并复位 loading', async () => {
      const pending = deferred<{ items: unknown[]; total: number }>()
      mocks.bloggerFetchList.mockReturnValueOnce(pending.promise)
      const c = setup()

      const load = c.loadClusterAssignOptions()
      c.clusterAssignKind.value = 'model'
      pending.reject(API_DETAIL)
      await load

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(c.clusterAssignOptions.value).toEqual([])
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('同类型并发重新加载：旧响应迟到不覆盖新候选、不清已选人物，loading 由最新请求收尾', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      const newReq = deferred<{ items: unknown[]; total: number }>()
      mocks.bloggerFetchList.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise)
      const c = setup()

      const oldPending = c.loadClusterAssignOptions()
      const newPending = c.loadClusterAssignOptions()

      newReq.resolve({ items: [{ id: 2, name: '博主乙' }], total: 1 })
      await newPending
      expect(c.clusterAssignOptions.value).toEqual([{ label: '博主乙', value: 2 }])
      expect(c.clusterAssignLoading.value).toBe(false)

      c.clusterAssignPersonId.value = 2
      oldReq.resolve({ items: [{ id: 1, name: '博主甲' }], total: 1 })
      await oldPending

      expect(c.clusterAssignOptions.value).toEqual([{ label: '博主乙', value: 2 }])
      expect(c.clusterAssignPersonId.value).toBe(2)
      expect(c.clusterAssignLoading.value).toBe(false)
    })

    it('切换类型发起新候选加载：旧选择立即清空且无法指派，新候选返回后可正常选择并指派', async () => {
      mocks.bloggerFetchList.mockResolvedValueOnce({
        items: [{ id: 1, name: '博主甲' }],
        total: 1,
      })
      const c = setup()
      await c.loadClusterAssignOptions()
      c.clusterAssignPersonId.value = 1
      expect(c.clusterAssignPersonId.value).toBe(1)

      // 切到职业模特，新候选请求挂起
      const modelReq = deferred<{ items: unknown[]; total: number }>()
      mocks.modelFetchList.mockReturnValueOnce(modelReq.promise)
      c.clusterAssignKind.value = 'model'
      const modelPending = c.loadClusterAssignOptions()

      // 旧类型下的选择立即失效；挂起期间不能拿旧 personId 配新 person_type 指派
      expect(c.clusterAssignPersonId.value).toBeUndefined()
      expect(c.clusterAssignLoading.value).toBe(true)
      await c.assignGroup(group())
      expect(mocks.message.warning).toHaveBeenCalledWith('请选择要指派的人物')
      expect(mocks.confirmFaceScan).not.toHaveBeenCalled()

      // 新候选返回后恢复可选/可指派
      modelReq.resolve({ items: [{ id: 7, name: '模特甲' }], total: 1 })
      await modelPending
      expect(c.clusterAssignOptions.value).toEqual([{ label: '模特甲', value: 7 }])
      expect(c.clusterAssignLoading.value).toBe(false)
      c.clusterAssignPersonId.value = 7
      await c.assignGroup(group())
      expect(mocks.confirmFaceScan).toHaveBeenCalledWith('confirm', [
        { detection_id: 11, person_type: 'model', person_id: 7 },
        { detection_id: 12, person_type: 'model', person_id: 7 },
      ])
      expect(mocks.message.success).toHaveBeenCalledWith('已整组指派 2 条')
    })

    it('切换类型后新候选加载失败：旧选择保持失效，仍无法用旧 personId 指派', async () => {
      mocks.bloggerFetchList.mockResolvedValueOnce({
        items: [{ id: 1, name: '博主甲' }],
        total: 1,
      })
      const c = setup()
      await c.loadClusterAssignOptions()
      c.clusterAssignPersonId.value = 1

      const modelReq = deferred<{ items: unknown[]; total: number }>()
      mocks.modelFetchList.mockReturnValueOnce(modelReq.promise)
      c.clusterAssignKind.value = 'model'
      const modelPending = c.loadClusterAssignOptions()
      expect(c.clusterAssignPersonId.value).toBeUndefined()

      modelReq.reject(API_DETAIL)
      await modelPending

      expect(c.clusterAssignOptions.value).toEqual([])
      expect(mocks.message.error).toHaveBeenCalledWith('后端说明')
      expect(c.clusterAssignPersonId.value).toBeUndefined()
      await c.assignGroup(group())
      expect(mocks.message.warning).toHaveBeenCalledWith('请选择要指派的人物')
      expect(mocks.confirmFaceScan).not.toHaveBeenCalled()
    })
  })

  describe('聚类任务与轮询', () => {
    it('startCluster 进行中 clustering=true；任务状态接口失败时把旧 running 清空', async () => {
      const pending = deferred<{ task_id: number; message: string }>()
      mocks.runFaceCluster.mockReturnValueOnce(pending.promise)
      mocks.fetchFaceClusterTask.mockRejectedValueOnce(new Error('status 500'))
      const c = setup()
      c.clusterTask.value = { id: 9, status: 'running' } as never

      const promise = c.startCluster()
      expect(c.clustering.value).toBe(true)

      pending.resolve({ task_id: 10, message: '已开始聚类' })
      await promise

      expect(c.clustering.value).toBe(false)
      // 状态接口失败不能把旧 running 永远留在页面上（否则 busy 永久为 true）
      expect(c.clusterTask.value).toBeNull()
      // 仍然按新 task_id 开始轮询
      expect(mocks.pollTaskUntilIdle).toHaveBeenCalledWith(
        expect.objectContaining({ taskId: 10, intervalMs: 2000 }),
      )
      expect(mocks.message.error).not.toHaveBeenCalled()
    })

    it('轮询 refresh 返回最新任务；onError 透出后端文案；onIdle 刷新分组', async () => {
      const c = setup()
      await c.startCluster()
      const opts = mocks.pollTaskUntilIdle.mock.calls.at(-1)![0]

      const task = await opts.refresh()
      expect(task).toEqual({ id: 9, status: 'running' })

      opts.onError?.({ response: { data: { detail: '轮询超时' } } })
      expect(mocks.message.error).toHaveBeenCalledWith('轮询超时')

      await (opts.onIdle as () => Promise<void>)()
      expect(mocks.fetchFaceClusterGroups).toHaveBeenCalled()
    })

    it('组件作用域销毁后 shouldStop 为真（停止继续轮询）', async () => {
      const scope = effectScope()
      let c!: ReturnType<typeof useFaceClusterGroups>
      scope.run(() => {
        c = setup()
      })
      await c.startCluster()
      const opts = mocks.pollTaskUntilIdle.mock.calls.at(-1)![0]

      expect(opts.shouldStop?.()).toBe(false)
      scope.stop()
      expect(opts.shouldStop?.()).toBe(true)
    })

    it('不在组件作用域内调用也不抛错，shouldStop 恒为 false', async () => {
      const c = setup()
      await c.startCluster()
      const opts = mocks.pollTaskUntilIdle.mock.calls.at(-1)![0]

      expect(opts.shouldStop?.()).toBe(false)
    })
  })

  describe('分组列表竞态与分页回退', () => {
    it('并发加载：旧响应不能覆盖新列表，loading 由最新请求收尾', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number; summary: unknown }>()
      const newReq = deferred<{ items: unknown[]; total: number; summary: unknown }>()
      mocks.fetchFaceClusterGroups
        .mockReturnValueOnce(oldReq.promise)
        .mockReturnValueOnce(newReq.promise)
      const c = setup()

      const p1 = c.loadClusterGroups()
      const p2 = c.loadClusterGroups()

      newReq.resolve({ items: [group({ group_id: 2 })], total: 1, summary: { groups: 1 } })
      await p2
      expect(c.clusterGroups.value[0].group_id).toBe(2)

      oldReq.resolve({ items: [group({ group_id: 1 })], total: 9, summary: { groups: 9 } })
      await p1

      expect(c.clusterGroups.value[0].group_id).toBe(2)
      expect(c.clusterTotal.value).toBe(1)
      expect(c.clusterLoading.value).toBe(false)
    })

    it('过期请求失败被忽略：不提示、不清空新数据', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number; summary: unknown }>()
      mocks.fetchFaceClusterGroups
        .mockReturnValueOnce(oldReq.promise)
        .mockResolvedValueOnce({ items: [group({ group_id: 2 })], total: 1, summary: null })
      const c = setup()

      const p1 = c.loadClusterGroups()
      await c.loadClusterGroups()
      oldReq.reject(new Error('旧请求失败'))
      await p1

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(c.clusterGroups.value[0].group_id).toBe(2)
      expect(c.clusterLoading.value).toBe(false)
    })

    it('页码越界（items 为空但 total 变小）：回退到最后一页重拉', async () => {
      mocks.fetchFaceClusterGroups
        .mockResolvedValueOnce({ items: [], total: 25, summary: null }) // page=3 已空
        .mockResolvedValueOnce({ items: [group({ group_id: 8 })], total: 25, summary: null })
      const c = setup()
      c.clusterPage.value = 3

      await c.loadClusterGroups()

      expect(mocks.fetchFaceClusterGroups).toHaveBeenNthCalledWith(1, { page: 3, size: 20 })
      // ceil(25 / 20) = 2 → 回退第 2 页
      expect(mocks.fetchFaceClusterGroups).toHaveBeenNthCalledWith(2, { page: 2, size: 20 })
      expect(c.clusterPage.value).toBe(2)
      expect(c.clusterGroups.value[0].group_id).toBe(8)
      expect(c.clusterLoading.value).toBe(false)
    })

    it('total=0 的空页不回退（避免空列表时反复请求）', async () => {
      mocks.fetchFaceClusterGroups.mockResolvedValue({ items: [], total: 0, summary: null })
      const c = setup()
      c.clusterPage.value = 3

      await c.loadClusterGroups()

      expect(mocks.fetchFaceClusterGroups).toHaveBeenCalledTimes(1)
      expect(c.clusterPage.value).toBe(3)
      expect(c.clusterGroups.value).toEqual([])
      expect(c.clusterTotal.value).toBe(0)
    })
  })

  describe('组内明细竞态与越界回退', () => {
    it('收起后旧明细响应到达：不写回已清空的状态', async () => {
      const pending = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceClusterDetections.mockReturnValueOnce(pending.promise)
      const c = setup()

      const expand = c.toggleGroupDetail(group({ group_id: 5 }))
      await Promise.resolve()
      await c.toggleGroupDetail(group({ group_id: 5 })) // 收起
      pending.resolve({ items: [{ id: 99 }], total: 1 })
      await expand

      expect(c.expandedGroupId.value).toBeNull()
      expect(c.groupDetailItems.value).toEqual([])
      expect(c.groupDetailTotal.value).toBe(0)
      expect(c.groupDetailLoading.value).toBe(false)
    })

    it('展开 A 后立刻改展 B：A 的迟到响应不写入 B 的明细', async () => {
      const reqA = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceClusterDetections
        .mockReturnValueOnce(reqA.promise)
        .mockResolvedValueOnce({ items: [{ id: 22 }], total: 1 })
      const c = setup()

      const expandA = c.toggleGroupDetail(group({ group_id: 5 }))
      await Promise.resolve()
      await c.toggleGroupDetail(group({ group_id: 6 }))
      expect(c.groupDetailItems.value).toEqual([{ id: 22 }])

      reqA.resolve({ items: [{ id: 11 }], total: 9 })
      await expandA

      expect(c.expandedGroupId.value).toBe(6)
      expect(c.groupDetailItems.value).toEqual([{ id: 22 }])
      expect(c.groupDetailTotal.value).toBe(1)
      expect(c.groupDetailLoading.value).toBe(false)
    })

    it('明细页码越界时回退最后一页（size=50）', async () => {
      mocks.fetchFaceClusterDetections
        .mockResolvedValueOnce({ items: [], total: 60, summary: null })
        .mockResolvedValueOnce({ items: [{ id: 31 }], total: 60, summary: null })
      const c = setup()
      c.expandedGroupId.value = 5
      c.groupDetailPage.value = 3

      await c.loadGroupDetail()

      expect(mocks.fetchFaceClusterDetections).toHaveBeenNthCalledWith(1, 5, { page: 3, size: 50 })
      // ceil(60 / 50) = 2 → 回退第 2 页
      expect(mocks.fetchFaceClusterDetections).toHaveBeenNthCalledWith(2, 5, { page: 2, size: 50 })
      expect(c.groupDetailPage.value).toBe(2)
      expect(c.groupDetailItems.value).toEqual([{ id: 31 }])
    })

    it('明细失败（最新请求）：清空明细并提示后端文案', async () => {
      mocks.fetchFaceClusterDetections.mockRejectedValue(API_DETAIL)
      const c = setup()
      await c.toggleGroupDetail(group({ group_id: 5 }))

      expect(c.groupDetailItems.value).toEqual([])
      expect(c.groupDetailTotal.value).toBe(0)
      expect(mocks.message.error).toHaveBeenCalledWith('后端说明')
      expect(c.groupDetailLoading.value).toBe(false)
    })
  })

  describe('指派与全选的空值边界', () => {
    it('整组指派：detection_ids 缺失按空组处理（只警告不发请求）', async () => {
      const c = setup()
      c.clusterAssignPersonId.value = 3
      const noIds = { group_id: 2 } as unknown as Group

      await c.assignGroup(noIds)

      expect(mocks.message.warning).toHaveBeenCalledWith('该组没有可指派的人脸')
      expect(mocks.confirmFaceScan).not.toHaveBeenCalled()
    })

    it('全选：detection_ids 缺失按空组处理', async () => {
      const c = setup()
      await c.selectAllGroup({ group_id: 2 } as unknown as Group)

      expect(mocks.message.warning).toHaveBeenCalledWith('该组没有可勾选的人脸')
      expect(c.groupChecked.value.size).toBe(0)
    })

    it('勾选指派提示跳过条数；成功刷新两处且清空勾选', async () => {
      mocks.confirmFaceScan.mockResolvedValueOnce({ confirmed: 2, skipped: 1 })
      const c = setup()
      c.groupChecked.value = new Set([11, 13])
      c.clusterAssignPersonId.value = 8

      await c.assignCheckedGroup()

      expect(mocks.message.success).toHaveBeenCalledWith('已指派勾选 2 条（跳过 1 条）')
      expect(c.groupChecked.value.size).toBe(0)
      expect(mocks.fetchFaceClusterGroups).toHaveBeenCalled()
      expect(mocks.loadUnmatched).toHaveBeenCalled()
      expect(c.groupActionBusy.value).toBe(false)
    })

    it('整组指派进行中 busy=true；刷新分组失败不影响「已指派」反馈', async () => {
      const pending = deferred<{ confirmed: number; skipped: number }>()
      mocks.confirmFaceScan.mockReturnValueOnce(pending.promise)
      mocks.fetchFaceClusterGroups.mockRejectedValueOnce(new Error('刷新失败'))
      const c = setup()
      c.clusterAssignPersonId.value = 3

      const promise = c.assignGroup(group())
      expect(c.groupActionBusy.value).toBe(true)

      pending.resolve({ confirmed: 2, skipped: 0 })
      await promise

      expect(c.groupActionBusy.value).toBe(false)
      // 指派本身成功；刷新失败是独立错误，不能提示「整组指派失败」
      expect(mocks.message.error).not.toHaveBeenCalledWith('整组指派失败')
      expect(mocks.message.success).toHaveBeenCalledWith('已整组指派 2 条')
      expect(mocks.loadUnmatched).toHaveBeenCalled()
    })
  })
})
