/**
 * 未匹配人脸指派（`useFaceUnmatchedAssign`）**补缺用例**：
 * 请求序号竞态、末页越界回退、人物候选空页守卫与错误分支。
 *
 * 既有测试覆盖了主流程；本文件补 12-11 后新增的分页/竞态保护与空值边界：
 *
 * - 并发加载时旧响应不能覆盖新列表，旧请求失败也不能清掉新数据；
 * - 末页处理完/删除后 total 下降导致页码越界：回退最后一页重拉（不能停在空页）；
 * - 后端 total 虚高但返回空页时必须停止翻页（否则无限循环）；
 * - 最新请求失败要清空半截数据并提示，loading 要复位；
 * - 人物候选加载失败要提示并清空候选；成功时清空旧指派目标。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  fetchFaceScanResults: vi.fn(),
  confirmFaceScan: vi.fn(),
  bloggerFetchList: vi.fn(),
  modelFetchList: vi.fn(),
  success: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
}))

vi.mock('@/api/faceScan', () => ({
  fetchFaceScanResults: mocks.fetchFaceScanResults,
  confirmFaceScan: mocks.confirmFaceScan,
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: { fetchList: mocks.bloggerFetchList },
  modelsApi: { fetchList: mocks.modelFetchList },
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return {
    ...actual,
    Message: { success: mocks.success, warning: mocks.warning, error: mocks.error },
  }
})

import { useFaceUnmatchedAssign } from '../useFaceUnmatchedAssign'

const API_DETAIL = { response: { data: { detail: '后端说明' } } }

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function makeApi() {
  const refreshAll = vi.fn(async () => {})
  const api = useFaceUnmatchedAssign({ refreshAll })
  return { api, refreshAll }
}

async function flush() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve()
}

describe('useFaceUnmatchedAssign 补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchFaceScanResults.mockResolvedValue({ items: [], total: 0 })
    mocks.confirmFaceScan.mockResolvedValue({ confirmed: 2, skipped: 0 })
    mocks.bloggerFetchList.mockResolvedValue({ items: [], total: 0 })
    mocks.modelFetchList.mockResolvedValue({ items: [], total: 0 })
  })

  describe('加载未匹配人脸的竞态与越界回退', () => {
    it('并发加载：旧响应丢弃，新数据保留，loading 由最新请求收尾', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      const newReq = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceScanResults
        .mockReturnValueOnce(oldReq.promise)
        .mockReturnValueOnce(newReq.promise)
      const { api } = makeApi()

      const p1 = api.loadUnmatched()
      const p2 = api.loadUnmatched()

      newReq.resolve({ items: [{ detection_id: 2 }], total: 1 })
      await p2
      expect(api.unmatchedItems.value).toEqual([{ detection_id: 2 }])
      expect(api.unmatchedLoading.value).toBe(false)

      oldReq.resolve({ items: [{ detection_id: 1 }], total: 9 })
      await p1
      expect(api.unmatchedItems.value).toEqual([{ detection_id: 2 }])
      expect(api.unmatchedTotal.value).toBe(1)
      expect(api.unmatchedLoading.value).toBe(false)
    })

    it('过期请求失败被忽略：不提示、不清空新数据，loading 不复位', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      const newReq = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceScanResults
        .mockReturnValueOnce(oldReq.promise)
        .mockReturnValueOnce(newReq.promise)
      const { api } = makeApi()

      const p1 = api.loadUnmatched()
      const p2 = api.loadUnmatched()
      oldReq.reject(API_DETAIL)
      await flush()

      expect(mocks.error).not.toHaveBeenCalled()
      // 新请求还在途，loading 不能被旧请求的 finally 复位
      expect(api.unmatchedLoading.value).toBe(true)

      newReq.resolve({ items: [{ detection_id: 3 }], total: 1 })
      await p2
      await p1
      expect(api.unmatchedItems.value).toEqual([{ detection_id: 3 }])
      expect(api.unmatchedLoading.value).toBe(false)
    })

    it('最新请求失败：清空半截数据、提示后端文案并复位 loading', async () => {
      const { api } = makeApi()
      api.unmatchedItems.value = [{ detection_id: 99 }] as never
      api.unmatchedTotal.value = 9
      mocks.fetchFaceScanResults.mockRejectedValue(API_DETAIL)

      await api.loadUnmatched()

      expect(api.unmatchedItems.value).toEqual([])
      expect(api.unmatchedTotal.value).toBe(0)
      expect(mocks.error).toHaveBeenCalledWith('后端说明')
      expect(api.unmatchedLoading.value).toBe(false)
    })

    it('末页越界（items 为空且 total 变小）：回退最后一页重拉', async () => {
      mocks.fetchFaceScanResults
        .mockResolvedValueOnce({ items: [], total: 80 }) // 第 3 页已空
        .mockResolvedValueOnce({ items: [{ detection_id: 51 }], total: 80 })
      const { api } = makeApi()
      api.unmatchedPage.value = 3

      await api.loadUnmatched()

      expect(mocks.fetchFaceScanResults).toHaveBeenNthCalledWith(1, {
        status: 'pending',
        unmatched: true,
        page: 3,
        size: 50,
      })
      // ceil(80 / 50) = 2 → 回退第 2 页
      expect(mocks.fetchFaceScanResults).toHaveBeenNthCalledWith(2, {
        status: 'pending',
        unmatched: true,
        page: 2,
        size: 50,
      })
      expect(api.unmatchedPage.value).toBe(2)
      expect(api.unmatchedItems.value).toEqual([{ detection_id: 51 }])
      expect(api.unmatchedTotal.value).toBe(80)
      expect(api.unmatchedLoading.value).toBe(false)
    })

    it('total=0 的空页不回退（避免空库时反复请求）', async () => {
      mocks.fetchFaceScanResults.mockResolvedValue({ items: [], total: 0 })
      const { api } = makeApi()
      api.unmatchedPage.value = 3

      await api.loadUnmatched()

      expect(mocks.fetchFaceScanResults).toHaveBeenCalledTimes(1)
      expect(api.unmatchedPage.value).toBe(3)
    })

    it('算出的最后一页不小于当前页：不回退（防止请求抖动时反复重拉）', async () => {
      // page=2、total=120 → ceil(120/50)=3，并非「越界」，保持当前页
      mocks.fetchFaceScanResults.mockResolvedValue({ items: [], total: 120 })
      const { api } = makeApi()
      api.unmatchedPage.value = 2

      await api.loadUnmatched()

      expect(mocks.fetchFaceScanResults).toHaveBeenCalledTimes(1)
      expect(api.unmatchedPage.value).toBe(2)
      expect(api.unmatchedItems.value).toEqual([])
      expect(api.unmatchedLoading.value).toBe(false)
    })
  })

  describe('人物候选', () => {
    it('后端 total 虚高但下一页为空时停止翻页，不会死循环', async () => {
      mocks.bloggerFetchList
        .mockResolvedValueOnce({ items: [{ id: 1, name: '博主甲' }], total: 999 })
        .mockResolvedValueOnce({ items: [], total: 999 })
      const { api } = makeApi()
      api.assignPersonId.value = 88

      await api.loadAssignOptions()

      expect(mocks.bloggerFetchList).toHaveBeenCalledTimes(2)
      expect(api.assignOptions.value).toEqual([{ label: '博主甲', value: 1 }])
      // 换候选后旧目标清空
      expect(api.assignPersonId.value).toBeUndefined()
      expect(api.assignLoading.value).toBe(false)
    })

    it('候选加载失败：清空候选、提示后端文案并复位 loading', async () => {
      mocks.bloggerFetchList.mockRejectedValue(API_DETAIL)
      const { api } = makeApi()
      api.assignOptions.value = [{ label: '旧候选', value: 1 }]

      await api.loadAssignOptions()

      expect(api.assignOptions.value).toEqual([])
      expect(mocks.error).toHaveBeenCalledWith('后端说明')
      expect(api.assignLoading.value).toBe(false)
    })

    it('空候选：直接结束（一次请求），不残留 loading', async () => {
      mocks.bloggerFetchList.mockResolvedValue({ items: [], total: 0 })
      const { api } = makeApi()

      await api.loadAssignOptions()

      expect(mocks.bloggerFetchList).toHaveBeenCalledTimes(1)
      expect(api.assignOptions.value).toEqual([])
      expect(api.assignLoading.value).toBe(false)
    })
  })

  describe('批量指派的进行中状态与提示', () => {
    it('指派进行中 assigning=true；成功提示不含跳过段（skipped=0）', async () => {
      const pending = deferred<{ confirmed: number; skipped: number }>()
      mocks.confirmFaceScan.mockReturnValueOnce(pending.promise)
      const { api, refreshAll } = makeApi()
      api.unmatchedChecked.value = new Set([11, 12])
      api.assignPersonId.value = 33

      const promise = api.assignUnmatched()
      expect(api.assigning.value).toBe(true)

      pending.resolve({ confirmed: 2, skipped: 0 })
      await promise

      expect(api.assigning.value).toBe(false)
      expect(mocks.success).toHaveBeenCalledWith('已指派 2 条')
      expect(api.unmatchedChecked.value.size).toBe(0)
      expect(refreshAll).toHaveBeenCalledTimes(1)
    })

    it('指派失败透出后端文案，勾选保留且 busy 复位', async () => {
      mocks.confirmFaceScan.mockRejectedValue(API_DETAIL)
      const { api, refreshAll } = makeApi()
      api.unmatchedChecked.value = new Set([11])
      api.assignPersonId.value = 33

      await api.assignUnmatched()

      expect(mocks.error).toHaveBeenCalledWith('后端说明')
      expect(api.unmatchedChecked.value.size).toBe(1)
      expect(refreshAll).not.toHaveBeenCalled()
      expect(api.assigning.value).toBe(false)
    })
  })
})
