/** 服饰鞋履单品提取与独立素材库 API 封装测试（路径 / 参数 / 错误分支契约）。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.get, post: mocks.post, patch: mocks.patch, delete: mocks.delete },
}))

import {
  confirmGarmentCandidates,
  deleteGarment,
  discardGarmentExtractionJob,
  fetchGarment,
  fetchGarmentExtractionJob,
  fetchGarments,
  fetchLatestGarmentJob,
  garmentImageUrl,
  startGarmentExtraction,
  updateGarment,
} from '../garments'

describe('garments API', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('garmentImageUrl 拼接 /api/files 并逐段编码', () => {
    expect(garmentImageUrl('garments/12.png')).toBe('/api/files/garments/12.png')
    expect(garmentImageUrl('garments/中文 1.png')).toBe(
      '/api/files/garments/%E4%B8%AD%E6%96%87%201.png',
    )
    expect(garmentImageUrl(null)).toBe('')
  })

  it('startGarmentExtraction POST /garments/extract', async () => {
    const payload = { job_id: 7, task_id: 9, item_count: 2, message: 'ok' }
    mocks.post.mockResolvedValue({ data: payload })
    const body = { inspiration_id: 'insp-1', items: [{ name: '黑色短裙' }] }
    const data = await startGarmentExtraction(body)
    expect(mocks.post).toHaveBeenCalledWith('/garments/extract', body)
    expect(data).toBe(payload)
  })

  it('fetchGarmentExtractionJob 打 /garments/extraction-jobs/{id}', async () => {
    const payload = { id: 7, status: 'done', candidates: [] }
    mocks.get.mockResolvedValue({ data: payload })
    const data = await fetchGarmentExtractionJob(7)
    expect(mocks.get).toHaveBeenCalledWith('/garments/extraction-jobs/7')
    expect(data).toBe(payload)
  })

  it('fetchLatestGarmentJob 404 返回 null，其它错误继续抛出', async () => {
    mocks.get.mockRejectedValueOnce({ response: { status: 404 } })
    expect(await fetchLatestGarmentJob('insp-1')).toBeNull()
    expect(mocks.get).toHaveBeenCalledWith('/garments/extraction-jobs/latest', {
      params: { inspiration_id: 'insp-1' },
    })

    mocks.get.mockRejectedValueOnce({ response: { status: 500 } })
    await expect(fetchLatestGarmentJob('insp-1')).rejects.toMatchObject({
      response: { status: 500 },
    })
  })

  it('confirmGarmentCandidates / discardGarmentExtractionJob 路径与请求体', async () => {
    mocks.post.mockResolvedValue({ data: { garment_ids: [1], count: 1, message: 'ok' } })
    const candidates = [{ filename: '01_seed-1.png', name: '短裙', category: 'skirt' as const }]
    await confirmGarmentCandidates(7, candidates)
    expect(mocks.post).toHaveBeenCalledWith('/garments/extraction-jobs/7/confirm', { candidates })

    mocks.delete.mockResolvedValue({ data: {} })
    await discardGarmentExtractionJob(7)
    expect(mocks.delete).toHaveBeenCalledWith('/garments/extraction-jobs/7')
  })

  it('fetchGarments / fetchGarment / updateGarment / deleteGarment', async () => {
    mocks.get.mockResolvedValueOnce({ data: { items: [], total: 0, page: 1, size: 24 } })
    await fetchGarments({ page: 1, category: 'skirt', q: '百褶' })
    expect(mocks.get).toHaveBeenCalledWith('/garments', {
      params: { page: 1, category: 'skirt', q: '百褶' },
    })

    const item = { id: 3, name: '短裙' }
    mocks.get.mockResolvedValueOnce({ data: item })
    await fetchGarment(3)
    expect(mocks.get).toHaveBeenCalledWith('/garments/3')

    mocks.patch.mockResolvedValue({ data: { ...item, name: '新名' } })
    await updateGarment(3, { name: '新名', category: 'skirt' })
    expect(mocks.patch).toHaveBeenCalledWith('/garments/3', { name: '新名', category: 'skirt' })

    mocks.delete.mockResolvedValue({ data: {} })
    await deleteGarment(3)
    expect(mocks.delete).toHaveBeenCalledWith('/garments/3')
  })
})
