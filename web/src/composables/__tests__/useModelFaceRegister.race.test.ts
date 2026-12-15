/**
 * 模特人脸注册（`useModelFaceRegister`）**竞态补缺用例**。
 *
 * 12-11 为 `loadModelFaceStatus` 加了 statusSeq + personId 双重校验：模特详情页切换
 * 模特时，旧模特的状态响应（成功或失败）都不能写进新模特的状态。本文件锁住这些分支：
 *
 * - 切换模特后，旧状态成功响应迟到不覆盖新状态；
 * - 切换模特后，旧状态失败不清空新状态；
 * - 新请求仍在途时旧响应迟到，状态保持 null 直到新响应返回；
 * - 同一模特手动并发刷新：旧响应后到不覆盖新响应。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, nextTick, ref } from 'vue'

const mocks = vi.hoisted(() => ({
  fetchFaceStatus: vi.fn(),
  registerFace: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/api/persons', () => ({
  modelsApi: {
    fetchFaceStatus: mocks.fetchFaceStatus,
    registerFace: mocks.registerFace,
  },
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { useModelFaceRegister } from '../useModelFaceRegister'

type FaceApi = Parameters<typeof useModelFaceRegister>[0]['api']

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function flush() {
  for (let i = 0; i < 8; i += 1) await Promise.resolve()
}

function setup(initialId = 1) {
  const personId = ref(initialId)
  const api = computed(() => ({
    fetchFaceStatus: mocks.fetchFaceStatus,
    registerFace: mocks.registerFace,
  })) as unknown as FaceApi
  const reg = useModelFaceRegister({ personId, api })
  return { reg, personId }
}

describe('useModelFaceRegister 竞态补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchFaceStatus.mockResolvedValue({
      registered: true,
      model_id: 1,
      updated_at: '2026-11-01T10:00:00+00:00',
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('切换模特：旧模特成功响应迟到不覆盖新模特状态', async () => {
    const oldReq = deferred<{ registered: boolean; model_id: number }>()
    mocks.fetchFaceStatus
      .mockReturnValueOnce(oldReq.promise)
      .mockResolvedValueOnce({ registered: false, model_id: 2 })
    const { reg, personId } = setup(1)

    personId.value = 2
    await nextTick()
    await flush()
    expect(mocks.fetchFaceStatus).toHaveBeenLastCalledWith(2)
    expect(reg.modelFaceStatus.value).toEqual({ registered: false, model_id: 2 })

    oldReq.resolve({ registered: true, model_id: 1 })
    await flush()

    expect(reg.modelFaceStatus.value).toEqual({ registered: false, model_id: 2 })
  })

  it('切换模特：旧模特失败响应不把新模特状态清空', async () => {
    const oldReq = deferred<{ registered: boolean; model_id: number }>()
    mocks.fetchFaceStatus
      .mockReturnValueOnce(oldReq.promise)
      .mockResolvedValueOnce({ registered: true, model_id: 2 })
    const { reg, personId } = setup(1)

    personId.value = 2
    await nextTick()
    await flush()
    expect(reg.modelFaceStatus.value?.model_id).toBe(2)

    oldReq.reject(new Error('old fail'))
    await flush()

    expect(reg.modelFaceStatus.value).toEqual({ registered: true, model_id: 2 })
    expect(mocks.message.error).not.toHaveBeenCalled()
  })

  it('切换模特后新状态仍在途：旧响应迟到不提前写入（状态保持 null）', async () => {
    const oldReq = deferred<{ registered: boolean; model_id: number }>()
    const newReq = deferred<{ registered: boolean; model_id: number }>()
    mocks.fetchFaceStatus.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise)
    const { reg, personId } = setup(1)

    personId.value = 2
    await nextTick()
    expect(reg.modelFaceStatus.value).toBeNull()

    oldReq.resolve({ registered: true, model_id: 1 })
    await flush()
    expect(reg.modelFaceStatus.value).toBeNull()

    newReq.resolve({ registered: false, model_id: 2 })
    await flush()
    expect(reg.modelFaceStatus.value).toEqual({ registered: false, model_id: 2 })
  })

  it('同一模特手动并发刷新：旧响应后到不覆盖新响应', async () => {
    const oldReq = deferred<{ registered: boolean; model_id: number }>()
    const newReq = deferred<{ registered: boolean; model_id: number }>()
    mocks.fetchFaceStatus
      .mockResolvedValueOnce({ registered: false, model_id: 7 }) // 初始化那一次
      .mockReturnValueOnce(oldReq.promise)
      .mockReturnValueOnce(newReq.promise)
    const { reg } = setup(7)
    await flush()

    const p1 = reg.loadModelFaceStatus()
    const p2 = reg.loadModelFaceStatus()

    newReq.resolve({ registered: false, model_id: 7 })
    await p2
    expect(reg.modelFaceStatus.value).toEqual({ registered: false, model_id: 7 })

    oldReq.resolve({ registered: true, model_id: 7 })
    await p1

    expect(reg.modelFaceStatus.value).toEqual({ registered: false, model_id: 7 })
  })

  it('切换模特：新状态请求失败时置空（不残留上一个模特状态）', async () => {
    mocks.fetchFaceStatus
      .mockResolvedValueOnce({ registered: true, model_id: 1 })
      .mockRejectedValueOnce(new Error('face service down'))
    const { reg, personId } = setup(1)
    await flush()
    expect(reg.modelFaceStatus.value?.model_id).toBe(1)

    personId.value = 2
    await nextTick()
    await flush()

    expect(reg.modelFaceStatus.value).toBeNull()
    expect(mocks.message.error).not.toHaveBeenCalled()
  })
})
