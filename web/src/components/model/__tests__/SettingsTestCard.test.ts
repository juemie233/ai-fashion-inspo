/**
 * 试跑子页（SettingsTestCard）测试：
 * - 请求 /ai/test-analyze 带 model（素材 ID 与上传图片两条路径），无 model 时回退激活模型；
 * - hasUnsaved 时提示未保存修改不会用于试跑；
 * - 保留临时 Prompt 覆盖输入；SSE done 展示实际模型与耗时；
 * - 错误提示中文、卸载时中断在途请求（AbortError 不弹错误）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ArcoVue, { Message } from '@arco-design/web-vue'
import SettingsTestCard from '../SettingsTestCard.vue'

const fetchMock = vi.fn()

/** 构造一个可逐块读取的 SSE 响应替身（happy-dom 无需真实网络） */
function sseResponse(events: Record<string, unknown>[]): Response {
  const encoder = new TextEncoder()
  const chunks = events.map((event) => `data: ${JSON.stringify(event)}\n\n`)
  let index = 0
  return {
    ok: true,
    body: {
      getReader: () => ({
        read: async () =>
          index < chunks.length
            ? { done: false, value: encoder.encode(chunks[index++]) }
            : { done: true, value: undefined },
      }),
    },
  } as unknown as Response
}

function mountCard(props: { model?: string; hasUnsaved?: boolean } = {}) {
  return mount(SettingsTestCard, { props, global: { plugins: [ArcoVue] } })
}

function buttonByText(wrapper: VueWrapper, text: string) {
  const hit = wrapper.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

async function fillInspirationId(wrapper: VueWrapper, id = 'insp-123') {
  await wrapper.find('input[placeholder="输入素材 ID 或完整 UUID"]').setValue(id)
}

function requestUrl(callIndex = 0): URL {
  return new URL(String(fetchMock.mock.calls[callIndex][0]), 'http://localhost')
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('fetch', fetchMock)
  vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
  vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('SettingsTestCard · 请求参数', () => {
  it('按所选模型试跑：query 带 model 与临时 Prompt，并展示 done.model 与耗时', async () => {
    fetchMock.mockResolvedValue(
      sseResponse([
        {
          type: 'done',
          raw_response: '{"tags":["x"]}',
          parsed: { tags: ['x'] },
          model: 'qwen3-vl:8b',
          elapsed_ms: 1500,
        },
      ]),
    )
    const wrapper = mountCard({ model: 'qwen3-vl:8b' })
    await fillInspirationId(wrapper, 'uuid-1')
    await wrapper.find('textarea').setValue('临时 Prompt 覆盖')

    await buttonByText(wrapper, '开始测试').trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect(init.method).toBe('POST')
    expect(init.signal).toBeTruthy()
    const url = requestUrl()
    expect(url.pathname).toBe('/api/ai/test-analyze')
    expect(url.searchParams.get('model')).toBe('qwen3-vl:8b')
    expect(url.searchParams.get('inspiration_id')).toBe('uuid-1')
    expect(url.searchParams.get('custom_prompt')).toBeNull()
    expect(init.body).toBeInstanceOf(FormData)
    expect((init.body as FormData).get('custom_prompt')).toBe('临时 Prompt 覆盖')
    expect(Message.success).toHaveBeenCalledWith('测试完成 (1500ms)')
    expect(wrapper.text()).toContain('模型: qwen3-vl:8b')
    expect(wrapper.text()).toContain('耗时')
  })

  it('未指定 model 时不带 model 参数（由后端回退当前激活模型）', async () => {
    fetchMock.mockResolvedValue(
      sseResponse([
        {
          type: 'done',
          raw_response: '{}',
          parsed: {},
          model: 'active-model',
          elapsed_ms: 20,
        },
      ]),
    )
    const wrapper = mountCard()
    await fillInspirationId(wrapper, 'uuid-2')
    await buttonByText(wrapper, '开始测试').trigger('click')
    await flushPromises()

    const url = requestUrl()
    expect(url.searchParams.has('model')).toBe(false)
    expect(url.searchParams.get('inspiration_id')).toBe('uuid-2')
    expect(wrapper.text()).toContain('模型: active-model')
  })

  it('上传图片（multipart）同样带 model；done.model 缺省时回退所选模型', async () => {
    fetchMock.mockResolvedValue(
      sseResponse([{ type: 'done', raw_response: '{}', parsed: {}, elapsed_ms: 30 }]),
    )
    const wrapper = mountCard({ model: 'qwen3-vl:8b-thinking' })
    const file = new File(['fake-image'], 'test.jpg', { type: 'image/jpeg' })
    // 触发上传选择（a-upload 的 change 事件处理器在组件内；直接调用等价处理）
    ;(
      wrapper.vm as unknown as { onTestFileChange: (list: unknown, item: unknown) => void }
    ).onTestFileChange([], { file })
    await wrapper.vm.$nextTick()

    await buttonByText(wrapper, '开始测试').trigger('click')
    await flushPromises()

    const url = requestUrl()
    expect(url.searchParams.get('model')).toBe('qwen3-vl:8b-thinking')
    expect(url.searchParams.has('inspiration_id')).toBe(false)
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect(init.body).toBeInstanceOf(FormData)
    expect((init.body as FormData).get('file')).toBeTruthy()
    // done.model 缺失时回退到所选模型
    expect(wrapper.text()).toContain('模型: qwen3-vl:8b-thinking')
  })
})

describe('SettingsTestCard · 未保存提示与说明', () => {
  it('说明使用已保存的 Prompt 与参数；hasUnsaved 时提示未保存修改不会用于试跑', async () => {
    const clean = mountCard({ model: 'qwen3-vl:8b', hasUnsaved: false })
    expect(clean.text()).toContain('使用当前模型已保存的 Prompt 与参数')
    expect(clean.text()).not.toContain('不会用于试跑')

    const dirty = mountCard({ model: 'qwen3-vl:8b', hasUnsaved: true })
    const text = dirty.text()
    expect(text).toContain('当前有未保存的修改')
    expect(text).toContain('未保存的修改不会用于试跑')
    expect(text).toContain('草稿试跑')
    // 保留临时 Prompt 覆盖输入
    expect(dirty.find('textarea').attributes('placeholder')).toContain('临时覆盖 Prompt')
  })

  it('未传 model 时提示会使用当前生效模型', () => {
    const wrapper = mountCard()
    expect(wrapper.text()).toContain('未指定试跑模型')
    expect(wrapper.text()).toContain('当前生效模型')
  })
})

describe('SettingsTestCard · 错误与中断', () => {
  it('HTTP 错误读取 detail 并中文提示', async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      json: async () => ({ detail: '未知模型：不存在' }),
    })
    const wrapper = mountCard({ model: 'bad-model' })
    await fillInspirationId(wrapper, 'uuid-3')
    await buttonByText(wrapper, '开始测试').trigger('click')
    await flushPromises()

    expect(Message.error).toHaveBeenCalledWith('未知模型：不存在')
    expect(Message.success).not.toHaveBeenCalled()
  })

  it('SSE error 事件展示后端中文消息', async () => {
    fetchMock.mockResolvedValue(sseResponse([{ type: 'error', message: 'AI 响应超时' }]))
    const wrapper = mountCard({ model: 'qwen3-vl:8b' })
    await fillInspirationId(wrapper, 'uuid-4')
    await buttonByText(wrapper, '开始测试').trigger('click')
    await flushPromises()

    expect(Message.error).toHaveBeenCalledWith('AI 响应超时')
  })

  it('卸载时中断在途请求，且 AbortError 不弹出错误提示', async () => {
    fetchMock.mockImplementation(
      (_url: string, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            const err = new Error('请求已中断')
            err.name = 'AbortError'
            reject(err)
          })
        }),
    )
    const wrapper = mountCard({ model: 'qwen3-vl:8b' })
    await fillInspirationId(wrapper, 'uuid-5')
    await buttonByText(wrapper, '开始测试').trigger('click')
    await wrapper.vm.$nextTick()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    const signal = (fetchMock.mock.calls[0][1] as RequestInit).signal as AbortSignal
    wrapper.unmount()
    await flushPromises()

    expect(signal.aborted).toBe(true)
    expect(Message.error).not.toHaveBeenCalled()
  })
})
