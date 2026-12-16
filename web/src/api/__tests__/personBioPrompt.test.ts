/**
 * 人物简介模板 API 封装测试：GET / PUT / DELETE `/ai/person-bio-prompt`。
 *
 * 路径 / 请求体写错会直接 404/400；人物管理页头「AI 简介模板」弹窗依赖这三条契约，
 * 因此在这里锁死方法、URL、body 与响应解包；错误原样抛出，由弹窗转中文提示。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.get, put: mocks.put, delete: mocks.delete },
}))

import {
  fetchPersonBioPrompt,
  resetPersonBioPrompt,
  updatePersonBioPrompt,
} from '@/api/personBioPrompt'

beforeEach(() => {
  vi.clearAllMocks()
  mocks.get.mockResolvedValue({ data: {} })
  mocks.put.mockResolvedValue({ data: {} })
  mocks.delete.mockResolvedValue({ data: {} })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('人物简介模板 API', () => {
  it('读取：GET /ai/person-bio-prompt，解包当前模板、默认模板与 is_default', async () => {
    const data = { prompt: '自定义 {name}', default: '默认 {name}', length: 7, is_default: false }
    mocks.get.mockResolvedValueOnce({ data })

    await expect(fetchPersonBioPrompt()).resolves.toEqual(data)
    expect(mocks.get).toHaveBeenCalledWith('/ai/person-bio-prompt')
  })

  it('保存：PUT /ai/person-bio-prompt，body 为 {prompt}', async () => {
    const result = { message: '人物简介 Prompt 已更新（10 字符）', length: 10 }
    mocks.put.mockResolvedValueOnce({ data: result })

    await expect(updatePersonBioPrompt('新模板 {name}')).resolves.toEqual(result)
    expect(mocks.put).toHaveBeenCalledWith('/ai/person-bio-prompt', { prompt: '新模板 {name}' })
  })

  it('恢复默认：DELETE /ai/person-bio-prompt，返回默认模板', async () => {
    const result = { message: '已恢复默认人物简介 Prompt', prompt: '默认模板', length: 4 }
    mocks.delete.mockResolvedValueOnce({ data: result })

    await expect(resetPersonBioPrompt()).resolves.toEqual(result)
    expect(mocks.delete).toHaveBeenCalledWith('/ai/person-bio-prompt')
  })

  it('请求失败原样抛出（由弹窗经 getApiErrorMessage 转中文提示）', async () => {
    mocks.get.mockRejectedValueOnce(new Error('person-bio-prompt 500'))

    await expect(fetchPersonBioPrompt()).rejects.toThrow('person-bio-prompt 500')
  })
})
