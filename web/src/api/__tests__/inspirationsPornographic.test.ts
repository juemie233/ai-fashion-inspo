/**
 * 色情标记 API（`updatePornographic`）单测。
 *
 * 12-11 新增：详情页「标记为色情图片 / 取消标记」走 PATCH `/inspirations/:id`
 * 只传 `is_pornographic`（不删除素材）。这里锁住请求路径、请求体与返回值透传，
 * 以及失败时异常向上抛出（调用方据此提示且不更新本地缓存）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  patch: vi.fn(),
}))

vi.mock('@/api/client', () => ({
  default: { patch: mocks.patch },
}))

import { updatePornographic } from '@/api/inspirations'

describe('updatePornographic', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('标记色情：PATCH /inspirations/:id，body 只带 is_pornographic=true', async () => {
    mocks.patch.mockResolvedValue({
      data: { id: 'insp-1', is_pornographic: true },
    })

    const out = await updatePornographic('insp-1', true)

    expect(mocks.patch).toHaveBeenCalledWith('/inspirations/insp-1', { is_pornographic: true })
    expect(out).toEqual({ id: 'insp-1', is_pornographic: true })
  })

  it('取消标记：body 为 is_pornographic=false', async () => {
    mocks.patch.mockResolvedValue({
      data: { id: 'insp-2', is_pornographic: false },
    })

    const out = await updatePornographic('insp-2', false)

    expect(mocks.patch).toHaveBeenCalledWith('/inspirations/insp-2', { is_pornographic: false })
    expect(out.is_pornographic).toBe(false)
  })

  it('接口失败：异常向上抛出（调用方不能把失败当成功去改缓存）', async () => {
    mocks.patch.mockRejectedValue({ response: { data: { detail: '素材不存在' } } })

    await expect(updatePornographic('missing', true)).rejects.toEqual({
      response: { data: { detail: '素材不存在' } },
    })
  })
})
