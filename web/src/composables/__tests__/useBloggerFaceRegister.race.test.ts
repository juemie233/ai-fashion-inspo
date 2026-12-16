/**
 * 博主人脸注册（`useBloggerFaceRegister`）**竞态补缺用例**。
 *
 * 12-11 修复了「快速切换博主 / 连续翻页时旧响应写进新博主」的问题（statusSeq / inspSeq
 * 与 personId 双重校验）。旧响应如果晚到，最坏会把上一个博主的注册状态、素材勾选
 * 显示到新博主页面上——注册人脸是覆盖式写操作，风险很高。本文件锁住：
 *
 * - 素材加载/状态加载并发时旧响应（成功或失败）不覆盖新数据；
 * - 切换博主后重置状态，且在途的旧博主响应失效；
 * - reset 后旧素材失败不弹错误、不干扰 loading；
 * - 最新请求失败才清空旧数据并提示。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computed, nextTick, ref } from 'vue'

const mocks = vi.hoisted(() => ({
  fetchFaceStatus: vi.fn(),
  registerFace: vi.fn(),
  unregisterFace: vi.fn(),
  fetchInspirations: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: {
    fetchFaceStatus: mocks.fetchFaceStatus,
    registerFace: mocks.registerFace,
    unregisterFace: mocks.unregisterFace,
    fetchInspirations: mocks.fetchInspirations,
  },
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { useBloggerFaceRegister } from '../useBloggerFaceRegister'

type BloggerFaceApi = Parameters<typeof useBloggerFaceRegister>[0]['api']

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

function inspiration(id: string) {
  return {
    inspiration_id: id,
    file_path: `images/${id}.webp`,
    thumbnail_path: `thumbnails/${id}.jpg`,
    media_type: 'image',
    confidence: 0.99,
    created_at: '2026-11-01T10:00:00+00:00',
  }
}

function setup(initialId = 1) {
  const personId = ref(initialId)
  const api = computed(() => ({
    fetchFaceStatus: mocks.fetchFaceStatus,
    registerFace: mocks.registerFace,
    unregisterFace: mocks.unregisterFace,
    fetchInspirations: mocks.fetchInspirations,
  })) as unknown as BloggerFaceApi
  const reg = useBloggerFaceRegister({ personId, api, onChanged: vi.fn() })
  return { reg, personId }
}

describe('useBloggerFaceRegister 竞态补缺', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchFaceStatus.mockResolvedValue({
      registered: true,
      updated_at: '2026-11-01T10:00:00+00:00',
    })
    mocks.fetchInspirations.mockResolvedValue({ items: [inspiration('a1')], total: 1 })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('素材加载竞态', () => {
    it('连续翻页：旧页响应晚到不覆盖新页数据，loading 由最新请求收尾', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchInspirations.mockReturnValueOnce(oldReq.promise)
      const { reg } = setup()
      await flush()

      reg.faceTab.value = 'inspiration'
      await nextTick()
      await flush()
      // 首次允许加载（挂起）
      expect(mocks.fetchInspirations).toHaveBeenLastCalledWith(1, 1, 30)

      mocks.fetchInspirations.mockResolvedValueOnce({ items: [inspiration('p2')], total: 40 })
      await reg.loadFaceInspirations(2)
      expect(reg.faceInspItems.value.map((i) => i.inspiration_id)).toEqual(['p2'])
      expect(reg.faceInspPage.value).toBe(2)

      oldReq.resolve({ items: [inspiration('p1-old')], total: 99 })
      await flush()

      expect(reg.faceInspItems.value.map((i) => i.inspiration_id)).toEqual(['p2'])
      expect(reg.faceInspTotal.value).toBe(40)
      expect(reg.faceInspPage.value).toBe(2)
      expect(reg.faceInspLoading.value).toBe(false)
    })

    it('切换博主后旧博主的素材响应（成功）不写入新页面', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchInspirations.mockReturnValueOnce(oldReq.promise)
      const { reg, personId } = setup(1)
      await flush()

      reg.faceTab.value = 'inspiration'
      await nextTick()
      await flush()
      expect(mocks.fetchInspirations).toHaveBeenLastCalledWith(1, 1, 30)

      personId.value = 2
      await nextTick()
      // reset 立即清空 loading 与列表，不等旧请求
      expect(reg.faceInspLoading.value).toBe(false)
      expect(reg.faceInspItems.value).toEqual([])
      expect(reg.faceTab.value).toBe('upload')

      oldReq.resolve({ items: [inspiration('old-person')], total: 5 })
      await flush()

      expect(reg.faceInspItems.value).toEqual([])
      expect(reg.faceInspTotal.value).toBe(0)
      expect(reg.faceInspLoading.value).toBe(false)
    })

    it('旧素材请求失败被忽略：不弹错误、不清空新列表', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchInspirations.mockReturnValueOnce(oldReq.promise)
      const { reg } = setup()
      await flush()
      reg.faceTab.value = 'inspiration'
      await nextTick()
      await flush()

      mocks.fetchInspirations.mockResolvedValueOnce({ items: [inspiration('new')], total: 1 })
      await reg.loadFaceInspirations(2)

      oldReq.reject(new Error('旧请求 500'))
      await flush()

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(reg.faceInspItems.value.map((i) => i.inspiration_id)).toEqual(['new'])
      expect(reg.faceInspLoading.value).toBe(false)
    })

    it('最新素材请求失败：清空旧列表与总数、提示「加载素材失败」、复位 loading', async () => {
      const { reg } = setup()
      await flush()
      mocks.fetchInspirations.mockResolvedValueOnce({ items: [inspiration('old')], total: 3 })
      await reg.loadFaceInspirations(1)

      mocks.fetchInspirations.mockRejectedValueOnce(new Error('503'))
      await reg.loadFaceInspirations(2)

      expect(reg.faceInspItems.value).toEqual([])
      expect(reg.faceInspTotal.value).toBe(0)
      expect(mocks.message.error).toHaveBeenCalledWith('加载素材失败')
      expect(reg.faceInspLoading.value).toBe(false)
    })

    it('reset 后在途素材失败不弹错误、不复位成旧 loading', async () => {
      const oldReq = deferred<{ items: unknown[]; total: number }>()
      mocks.fetchInspirations.mockReturnValueOnce(oldReq.promise)
      const { reg, personId } = setup(1)
      await flush()
      reg.faceTab.value = 'inspiration'
      await nextTick()
      await flush()

      personId.value = 2
      await nextTick()
      oldReq.reject(new Error('旧请求失败'))
      await flush()

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(reg.faceInspLoading.value).toBe(false)
      expect(reg.faceInspItems.value).toEqual([])
    })
  })

  describe('人脸状态加载竞态', () => {
    it('切换博主：旧状态迟到不覆盖新博主状态', async () => {
      const oldStatus = deferred<{ registered: boolean; updated_at: string | null }>()
      mocks.fetchFaceStatus.mockReturnValueOnce(oldStatus.promise).mockResolvedValueOnce({
        registered: false,
        updated_at: null,
      })
      const { reg, personId } = setup(1)

      personId.value = 2
      await nextTick()
      await flush()
      expect(mocks.fetchFaceStatus).toHaveBeenLastCalledWith(2)
      expect(reg.faceStatus.value).toEqual({ registered: false, updated_at: null })

      oldStatus.resolve({ registered: true, updated_at: '2026-11-01T10:00:00+00:00' })
      await flush()

      // 旧博主已注册，不能显示到新博主页面上
      expect(reg.faceStatus.value).toEqual({ registered: false, updated_at: null })
    })

    it('切换博主：旧状态失败不把新博主状态清空', async () => {
      const oldStatus = deferred<{ registered: boolean; updated_at: string | null }>()
      mocks.fetchFaceStatus.mockReturnValueOnce(oldStatus.promise).mockResolvedValueOnce({
        registered: true,
        updated_at: '2026-11-05T10:00:00+00:00',
      })
      const { reg, personId } = setup(1)

      personId.value = 2
      await nextTick()
      await flush()
      expect(reg.faceStatus.value?.registered).toBe(true)

      oldStatus.reject(new Error('旧博主状态 500'))
      await flush()

      expect(reg.faceStatus.value).toEqual({
        registered: true,
        updated_at: '2026-11-05T10:00:00+00:00',
      })
    })

    it('切换博主后新状态仍在途：旧状态迟到时保持 null（不提前写入旧博主数据）', async () => {
      const oldStatus = deferred<{ registered: boolean; updated_at: string | null }>()
      const newStatus = deferred<{ registered: boolean; updated_at: string | null }>()
      mocks.fetchFaceStatus
        .mockReturnValueOnce(oldStatus.promise)
        .mockReturnValueOnce(newStatus.promise)
      const { reg, personId } = setup(1)

      personId.value = 2
      await nextTick()
      // reset 后状态立即清空
      expect(reg.faceStatus.value).toBeNull()

      oldStatus.resolve({ registered: true, updated_at: '2026-11-01T10:00:00+00:00' })
      await flush()
      expect(reg.faceStatus.value).toBeNull()

      newStatus.resolve({ registered: false, updated_at: null })
      await flush()
      expect(reg.faceStatus.value).toEqual({ registered: false, updated_at: null })
    })

    it('当前博主状态加载失败：静默置空，不弹错误', async () => {
      mocks.fetchFaceStatus.mockRejectedValueOnce(new Error('face service down'))
      const { reg } = setup(1)
      await flush()

      expect(reg.faceStatus.value).toBeNull()
      expect(mocks.message.error).not.toHaveBeenCalled()
    })
  })

  describe('注册/注销请求竞态', () => {
    it('注册请求在途切人：旧结果不写回新人物、不弹旧提示', async () => {
      const pending = deferred<{ message: string; photos_used: number }>()
      mocks.registerFace.mockReturnValueOnce(pending.promise)
      const { reg, personId } = setup(1)
      await flush()
      reg.selectedFaceInspIds.value = new Set(['a1'])

      const request = reg.handleRegisterFace()
      personId.value = 2
      await nextTick()
      pending.resolve({ message: 'ok', photos_used: 1 })
      await request

      expect(mocks.message.success).not.toHaveBeenCalled()
      expect(reg.faceUploading.value).toBe(false)
      expect(reg.selectedFaceInspIds.value.size).toBe(0)
      expect(mocks.fetchFaceStatus).toHaveBeenLastCalledWith(2)
    })
  })
})
