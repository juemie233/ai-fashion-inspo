/** 原生 fetch 封装（apiFetch）测试：baseURL 拼接与 X-API-Key 透传。 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/client', () => ({
  default: { defaults: { baseURL: '/api' } },
}))

import { apiFetch } from '../fetch'

const fetchMock = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  fetchMock.mockResolvedValue({ ok: true })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('apiFetch', () => {
  it('相对路径补 /api 前缀，并透传 X-API-Key 与请求参数', async () => {
    localStorage.setItem('apiKey', 'secret-key')

    await apiFetch('/ai/models/pull?model_name=qwen', {
      method: 'POST',
      headers: { 'X-Test': '1' },
    })

    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/ai/models/pull?model_name=qwen')
    expect(init.method).toBe('POST')
    expect(init.headers.get('X-Test')).toBe('1')
    expect(init.headers.get('X-API-Key')).toBe('secret-key')
  })

  it('已带 /api 前缀或绝对地址不重复拼接；不覆盖已有 X-API-Key', async () => {
    localStorage.setItem('apiKey', 'secret-key')

    await apiFetch('/api/ai/test-analyze', { headers: { 'X-API-Key': 'explicit' } })
    await apiFetch('https://example.com/a')

    expect(fetchMock.mock.calls[0][0]).toBe('/api/ai/test-analyze')
    expect(fetchMock.mock.calls[0][1].headers.get('X-API-Key')).toBe('explicit')
    expect(fetchMock.mock.calls[1][0]).toBe('https://example.com/a')
  })
})
