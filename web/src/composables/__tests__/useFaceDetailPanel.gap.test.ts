/**
 * 人脸明细面板（`useFaceDetailPanel`）**补缺用例**：请求序号保护、收起清理与分页守卫。
 *
 * 既有测试覆盖了展开/加载/批量审核主流程；本文件补 12-11 后新增的竞态与越界保护：
 *
 * - 收起/切换人物时清空明细与总数（不能把上一个人物的脸留在面板里）；
 * - 切换人物后，旧人物的明细响应（成功或失败）都不得写入新目标；
 * - 明细页码越界要回退最后一页；total=0 的空页不回退；
 * - 批量审核分页循环遇到「total 未到但空页」必须停（否则无限循环）；
 * - 明细全空时「按人物一键审核」提示无候选而不发空请求；targetStatus 非 confirmed 一律 pending。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

const mocks = vi.hoisted(() => ({
  confirmFaceScan: vi.fn(),
  fetchFaceScanResults: vi.fn(),
  refreshAll: vi.fn(async () => {}),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/api/faceScan', () => ({
  confirmFaceScan: mocks.confirmFaceScan,
  fetchFaceScanResults: mocks.fetchFaceScanResults,
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { useFaceDetailPanel, type ResultTab } from '../useFaceDetailPanel'

type Person = Parameters<ReturnType<typeof useFaceDetailPanel>['toggleDetail']>[0]

function person(overrides: Record<string, unknown> = {}): Person {
  return { person_type: 'blogger', person_id: 12, ...overrides } as unknown as Person
}

function detection(id: number, confidence = 0.9) {
  return { detection_id: id, confidence } as never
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

function setup(tab: ResultTab = 'pending') {
  const resultTab = ref<ResultTab>(tab)
  const api = useFaceDetailPanel({ resultTab, refreshAll: mocks.refreshAll })
  return { api, resultTab }
}

async function flush() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve()
}

const API_DETAIL = { response: { data: { detail: '后端说明' } } }

describe('useFaceDetailPanel 补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchFaceScanResults.mockResolvedValue({ items: [detection(1)], total: 1 })
    mocks.confirmFaceScan.mockResolvedValue({ confirmed: 1, skipped: 0, rejected: 0 })
  })

  describe('收起与切换人物时的清理', () => {
    it('收起时清空明细/总数/loading，并丢弃在途响应', async () => {
      const pending = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceScanResults.mockReturnValueOnce(pending.promise)
      const { api } = setup()

      const expand = api.toggleDetail(person())
      await flush()
      expect(api.detailLoading.value).toBe(true)

      // 再次点击同一人物 = 收起：面板立即清空，不等在途请求
      await api.toggleDetail(person())
      expect(api.detailKey.value).toBe('')
      expect(api.detailItems.value).toEqual([])
      expect(api.detailTotal.value).toBe(0)
      expect(api.detailLoading.value).toBe(false)
      expect(api.detailChecked.value.size).toBe(0)

      pending.resolve({ items: [detection(99)], total: 1 })
      await expand
      // 迟到的响应不能把明细又填回来
      expect(api.detailItems.value).toEqual([])
      expect(api.detailTotal.value).toBe(0)
      expect(api.detailLoading.value).toBe(false)
    })

    it('切换人物：旧人物成功响应不覆盖新目标明细', async () => {
      const reqOld = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceScanResults
        .mockReturnValueOnce(reqOld.promise)
        .mockResolvedValueOnce({ items: [detection(2)], total: 1 })
      const { api } = setup()

      const expandOld = api.toggleDetail(person({ person_id: 1 }))
      await flush()
      await api.toggleDetail(person({ person_id: 2 }))
      expect(api.detailKey.value).toBe('blogger:2')
      expect(api.detailItems.value).toEqual([detection(2)])

      reqOld.resolve({ items: [detection(1)], total: 9 })
      await expandOld

      expect(api.detailKey.value).toBe('blogger:2')
      expect(api.detailItems.value).toEqual([detection(2)])
      expect(api.detailTotal.value).toBe(1)
      expect(api.detailLoading.value).toBe(false)
    })

    it('切换人物：旧人物失败响应不弹错误、不清空新明细', async () => {
      const reqOld = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceScanResults
        .mockReturnValueOnce(reqOld.promise)
        .mockResolvedValueOnce({ items: [detection(2)], total: 1 })
      const { api } = setup()

      const expandOld = api.toggleDetail(person({ person_id: 1 }))
      await flush()
      await api.toggleDetail(person({ person_id: 2 }))

      reqOld.reject(API_DETAIL)
      await expandOld

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(api.detailItems.value).toEqual([detection(2)])
      expect(api.detailLoading.value).toBe(false)
    })

    it('切换人物时先清空旧明细再加载（避免旧人物内容闪现）', async () => {
      const pending = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchFaceScanResults
        .mockResolvedValueOnce({ items: [detection(1)], total: 1 })
        .mockReturnValueOnce(pending.promise)
      const { api } = setup()

      await api.toggleDetail(person({ person_id: 1 }))
      expect(api.detailItems.value).toEqual([detection(1)])

      const switching = api.toggleDetail(person({ person_id: 2 }))
      expect(api.detailItems.value).toEqual([])
      expect(api.detailTotal.value).toBe(0)
      expect(api.detailLoading.value).toBe(true)

      pending.resolve({ items: [detection(2)], total: 1 })
      await switching
      expect(api.detailItems.value).toEqual([detection(2)])
    })
  })

  describe('明细加载失败与越界回退', () => {
    it('最新请求失败：清空旧明细与总数、提示后端文案、复位 loading', async () => {
      mocks.fetchFaceScanResults
        .mockResolvedValueOnce({ items: [detection(1)], total: 1 })
        .mockRejectedValueOnce(API_DETAIL)
      const { api } = setup()
      await api.toggleDetail(person())
      expect(api.detailItems.value).toHaveLength(1)

      // 手动翻页再拉（模拟分页加载失败）
      api.detailPage.value = 2
      await api.loadDetail()

      expect(api.detailItems.value).toEqual([])
      expect(api.detailTotal.value).toBe(0)
      expect(mocks.message.error).toHaveBeenCalledWith('后端说明')
      expect(api.detailLoading.value).toBe(false)
    })

    it('明细页码越界：回退最后一页重拉（size=50）', async () => {
      mocks.fetchFaceScanResults
        .mockResolvedValueOnce({ items: [], total: 60 })
        .mockResolvedValueOnce({ items: [detection(31)], total: 60 })
      const { api } = setup()
      api.detailKey.value = 'blogger:12'
      api.detailPage.value = 3

      await api.loadDetail()

      expect(mocks.fetchFaceScanResults).toHaveBeenNthCalledWith(1, {
        status: 'pending',
        person_type: 'blogger',
        person_id: 12,
        page: 3,
        size: 50,
      })
      // ceil(60 / 50) = 2 → 回退第 2 页
      expect(mocks.fetchFaceScanResults).toHaveBeenNthCalledWith(2, {
        status: 'pending',
        person_type: 'blogger',
        person_id: 12,
        page: 2,
        size: 50,
      })
      expect(api.detailPage.value).toBe(2)
      expect(api.detailItems.value).toEqual([detection(31)])
      expect(api.detailLoading.value).toBe(false)
    })

    it('total=0 的空页不回退；resultTab 非 confirmed 时目标状态为 pending', async () => {
      mocks.fetchFaceScanResults.mockResolvedValue({ items: [], total: 0 })
      const { api, resultTab } = setup('cluster')
      api.detailKey.value = 'blogger:12'
      api.detailPage.value = 3

      await api.loadDetail()

      expect(mocks.fetchFaceScanResults).toHaveBeenCalledTimes(1)
      expect(mocks.fetchFaceScanResults).toHaveBeenCalledWith(
        expect.objectContaining({ status: 'pending', page: 3 }),
      )
      expect(api.detailPage.value).toBe(3)
      expect(resultTab.value).toBe('cluster')
    })
  })

  describe('批量审核的分页守卫与空候选', () => {
    it('total 未到但下一页为空：停止翻页，不陷入死循环', async () => {
      mocks.fetchFaceScanResults
        .mockResolvedValueOnce({ items: [detection(1), detection(2)], total: 200 })
        .mockResolvedValueOnce({ items: [], total: 200 })
      const { api } = setup()

      await api.actOnPerson(person(), 'confirm')

      expect(mocks.fetchFaceScanResults).toHaveBeenCalledTimes(2)
      expect(mocks.fetchFaceScanResults).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 2, size: 200 }),
      )
      expect(mocks.confirmFaceScan).toHaveBeenCalledWith('confirm', [
        { detection_id: 1, person_type: 'blogger', person_id: 12 },
        { detection_id: 2, person_type: 'blogger', person_id: 12 },
      ])
    })

    it('明细全空（非高分过滤所致）：提示「没有符合条件的候选」且不发请求', async () => {
      mocks.fetchFaceScanResults.mockResolvedValue({ items: [], total: 0 })
      const { api } = setup()

      await api.actOnPerson(person(), 'confirm')

      expect(mocks.message.info).toHaveBeenCalledWith('没有符合条件的候选')
      expect(mocks.confirmFaceScan).not.toHaveBeenCalled()
      expect(mocks.refreshAll).not.toHaveBeenCalled()
      expect(api.detailActionBusy.value).toBe(false)
    })

    it('批量审核进行中 detailActionBusy=true；失败透出后端文案并复位', async () => {
      const pending = deferred<{ confirmed: number; skipped: number }>()
      mocks.fetchFaceScanResults.mockResolvedValue({ items: [detection(1)], total: 1 })
      mocks.confirmFaceScan.mockReturnValueOnce(pending.promise)
      const { api } = setup()

      const promise = api.actOnPerson(person(), 'confirm')
      await flush()
      expect(api.detailActionBusy.value).toBe(true)

      pending.resolve({ confirmed: 1, skipped: 0 })
      await promise
      expect(api.detailActionBusy.value).toBe(false)

      mocks.confirmFaceScan.mockRejectedValueOnce(API_DETAIL)
      await api.actOnPerson(person(), 'confirm')
      expect(mocks.message.error).toHaveBeenCalledWith('后端说明')
      expect(api.detailActionBusy.value).toBe(false)
    })

    it('勾选批量审核进行中 busy=true；确认回包带跳过时按当前格式提示', async () => {
      const pending = deferred<{ confirmed: number; skipped: number; rejected: number }>()
      mocks.confirmFaceScan.mockReturnValueOnce(pending.promise)
      const { api } = setup()
      await api.toggleDetail(person())
      api.detailChecked.value = new Set([21])

      const promise = api.actOnChecked('confirm')
      expect(api.detailActionBusy.value).toBe(true)

      pending.resolve({ confirmed: 1, skipped: 2, rejected: 0 })
      await promise

      expect(mocks.message.success).toHaveBeenCalledWith('已确认关联 1 条')
      expect(api.detailActionBusy.value).toBe(false)
      expect(api.detailChecked.value.size).toBe(0)
      expect(mocks.refreshAll).toHaveBeenCalled()
    })
  })
})
