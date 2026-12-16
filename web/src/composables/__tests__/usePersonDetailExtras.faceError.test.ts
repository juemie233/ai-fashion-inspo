/**
 * 人物详情增强区：人脸候选弹窗的错误态（`faceCandidatesError`）。
 *
 * 12-11 新增：人脸候选加载失败时除了 toast，还要把错误文案保留在弹窗内
 * （用户关掉 toast 后仍能看到失败原因并可重试）；重新打开弹窗要先清旧错误。
 * 既有测试只断言了 toast 与候选置空，本文件补错误态字段与重试清理。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  fetchFaceCandidates: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: {
    fetchInsights: vi.fn(),
    fetchSimilar: vi.fn(),
    enrichProfile: vi.fn(),
    fetchFaceCandidates: mocks.fetchFaceCandidates,
    registerFace: vi.fn(),
  },
  modelsApi: {
    fetchInsights: vi.fn(),
    fetchSimilar: vi.fn(),
    fetchFaceCandidates: mocks.fetchFaceCandidates,
    registerFace: vi.fn(),
  },
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { usePersonDetailExtras } from '../usePersonDetailExtras'

function makeExtras() {
  return usePersonDetailExtras(
    () => 7,
    () => 'blogger',
    vi.fn(),
  )
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

describe('usePersonDetailExtras 人脸候选错误态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // mockClear 不清 once 队列：必须 reset，避免上一用例的 once 泄漏到下一个用例
    mocks.fetchFaceCandidates.mockReset()
  })

  it('加载失败：错误文案同时写入 faceCandidatesError 与 toast', async () => {
    mocks.fetchFaceCandidates.mockRejectedValue({
      response: { data: { detail: '人脸服务未启动' } },
    })
    const api = makeExtras()

    await api.openFaceCandidates()

    expect(api.faceCandidatesError.value).toBe('人脸服务未启动')
    expect(mocks.message.error).toHaveBeenCalledWith('人脸服务未启动')
    expect(api.faceCandidatesVisible.value).toBe(true)
    expect(api.faceCandidatesLoading.value).toBe(false)
  })

  it('失败且无后端文案：错误态回退「加载人脸候选失败」', async () => {
    mocks.fetchFaceCandidates.mockRejectedValue(null)
    const api = makeExtras()

    await api.openFaceCandidates()

    expect(api.faceCandidatesError.value).toBe('加载人脸候选失败')
    expect(mocks.message.error).toHaveBeenCalledWith('加载人脸候选失败')
  })

  it('失败后重试成功：清空旧错误并写入候选', async () => {
    mocks.fetchFaceCandidates
      .mockRejectedValueOnce({})
      .mockResolvedValueOnce({ clusters: [{ cluster_id: 1, inspiration_ids: ['a'] }] })
    const api = makeExtras()

    await api.openFaceCandidates()
    expect(api.faceCandidatesError.value).toBe('加载人脸候选失败')

    await api.openFaceCandidates()

    expect(api.faceCandidatesError.value).toBe('')
    expect(api.faceCandidates.value?.clusters).toHaveLength(1)
    expect(api.hasFaceCandidates.value).toBe(true)
    expect(mocks.fetchFaceCandidates).toHaveBeenCalledTimes(2)
  })

  it('重新打开弹窗先清旧错误（请求进行中即可看到 loading 与空错误）', async () => {
    const pending = deferred<{ clusters: unknown[] }>()
    mocks.fetchFaceCandidates
      .mockRejectedValueOnce(new Error('第一次失败'))
      .mockReturnValueOnce(pending.promise)
    const api = makeExtras()

    await api.openFaceCandidates()
    expect(api.faceCandidatesError.value).toBe('第一次失败')

    const reopening = api.openFaceCandidates()
    expect(api.faceCandidatesError.value).toBe('')
    expect(api.faceCandidatesLoading.value).toBe(true)

    pending.resolve({ clusters: [] })
    await reopening
    expect(api.faceCandidatesLoading.value).toBe(false)
    expect(api.faceCandidatesError.value).toBe('')
    expect(api.hasFaceCandidates.value).toBe(false)
  })

  it('已有候选时再次打开：不重复请求，也不清空已有候选', async () => {
    mocks.fetchFaceCandidates.mockResolvedValue({
      clusters: [{ cluster_id: 1, inspiration_ids: ['a'] }],
    })
    const api = makeExtras()
    await api.openFaceCandidates()
    const loaded = api.faceCandidates.value

    await api.openFaceCandidates()

    expect(mocks.fetchFaceCandidates).toHaveBeenCalledTimes(1)
    expect(api.faceCandidates.value).toBe(loaded)
    expect(api.faceCandidatesVisible.value).toBe(true)
  })
})
