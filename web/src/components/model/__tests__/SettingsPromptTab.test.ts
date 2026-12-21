/**
 * 分析 Prompt 子页（SettingsPromptTab）测试：
 * - 全局提示词库列表、当前绑定标识与自动打开当前模板；
 * - 新建 / 编辑（隐藏快照由后端处理）/ 复制 / 删除 / 设为当前 / 恢复系统默认；
 * - dirty 上报、未保存修改确认与错误提示。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ArcoVue, { Modal } from '@arco-design/web-vue'
import type { PromptData, PromptLibraryItem } from '@/composables/useAiSettingsApi'

const mocks = vi.hoisted(() => ({
  api: {
    fetchPrompts: vi.fn(),
    createPrompt: vi.fn(),
    updatePrompt: vi.fn(),
    copyPrompt: vi.fn(),
    deletePrompt: vi.fn(),
    bindPrompt: vi.fn(),
    resetPrompt: vi.fn(),
  },
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/composables/useAiSettingsApi', () => ({
  useAiSettingsApi: () => mocks.api,
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import SettingsPromptTab from '../SettingsPromptTab.vue'

const MODEL = 'qwen3-vl:8b'
const TEMPLATE_A: PromptLibraryItem = {
  id: 1,
  name: '模板一',
  note: '日常使用',
  content: '模板一正文',
  content_hash: 'aaaaaaaa',
  created_at: '2026-12-21T00:00:00Z',
  updated_at: '2026-12-21T00:00:00Z',
  used_by_models: [MODEL],
}
const TEMPLATE_B: PromptLibraryItem = {
  id: 2,
  name: '模板二',
  note: '',
  content: '模板二正文',
  content_hash: 'bbbbbbbb',
  created_at: '2026-12-21T00:00:00Z',
  updated_at: '2026-12-21T01:00:00Z',
  used_by_models: [],
}

function makePrompt(over: Partial<PromptData> = {}): PromptData {
  return {
    prompt: TEMPLATE_A.content,
    default_prompt: '系统默认正文',
    length: TEMPLATE_A.content.length,
    model: MODEL,
    is_custom: true,
    prompt_version: TEMPLATE_A.content_hash,
    default_prompt_version: 'deadbeef',
    prompt_id: TEMPLATE_A.id,
    prompt_name: TEMPLATE_A.name,
    ...over,
  }
}

interface ConfirmOptions {
  content?: string
  onOk?: () => unknown
}

function captureConfirm() {
  let captured: ConfirmOptions | null = null
  vi.spyOn(Modal, 'confirm').mockImplementation(((options: ConfirmOptions) => {
    captured = options
    return {} as never
  }) as never)
  return () => captured
}

function mountTab(prompt: PromptData | null = makePrompt()) {
  return mount(SettingsPromptTab, {
    props: { model: MODEL, prompt },
    global: { plugins: [ArcoVue] },
  })
}

function buttonIn(wrapper: VueWrapper, text: string): ReturnType<VueWrapper['find']> {
  const hit = wrapper.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

function rowOf(wrapper: VueWrapper, name: string) {
  const row = wrapper.findAll('.prompt-item').find((item) => item.text().includes(name))
  if (!row) throw new Error(`找不到提示词行「${name}」`)
  return row
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.api.fetchPrompts.mockResolvedValue({ items: [TEMPLATE_A, TEMPLATE_B], total: 2 })
  mocks.api.bindPrompt.mockResolvedValue({
    ...makePrompt(),
    message: '已设置当前提示词',
  })
  mocks.api.resetPrompt.mockResolvedValue({
    ...makePrompt({
      prompt: '系统默认正文',
      is_custom: false,
      prompt_id: null,
      prompt_name: '系统默认提示词',
    }),
    message: '已恢复系统默认提示词',
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SettingsPromptTab · 列表与当前绑定', () => {
  it('加载全局提示词库，标记当前模型绑定并自动打开当前模板', async () => {
    const wrapper = mountTab()
    await flushPromises()

    expect(mocks.api.fetchPrompts).toHaveBeenCalledTimes(1)
    const text = wrapper.text()
    expect(text).toContain('模板一')
    expect(text).toContain('模板二')
    expect(text).toContain('当前模型绑定')
    expect(text).toContain('当前绑定：模板一')
    const textarea = wrapper.find('textarea').element as HTMLTextAreaElement
    expect(textarea.value).toBe('模板一正文')
  })

  it('未绑定时显示继承系统默认 Prompt，且不自动打开编辑器', async () => {
    const wrapper = mountTab(
      makePrompt({
        prompt: '系统默认正文',
        is_custom: false,
        prompt_id: null,
        prompt_name: '系统默认提示词',
      }),
    )
    await flushPromises()
    expect(wrapper.text()).toContain('继承系统默认 Prompt')
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(buttonIn(wrapper, '恢复系统默认提示词').attributes('disabled')).toBeDefined()
  })

  it('prompt 晚于词库加载到达时补自动打开当前绑定模板', async () => {
    const wrapper = mountTab(null)
    await flushPromises()
    expect(wrapper.find('textarea').exists()).toBe(false)

    await wrapper.setProps({ prompt: makePrompt() })
    await flushPromises()

    expect(wrapper.find('textarea').exists()).toBe(true)
    expect((wrapper.find('textarea').element as HTMLTextAreaElement).value).toBe('模板一正文')
  })

  it('加载失败显示错误并可重试', async () => {
    mocks.api.fetchPrompts.mockRejectedValueOnce({ response: { data: { detail: '列表加载失败' } } })
    const wrapper = mountTab()
    await flushPromises()
    expect(wrapper.text()).toContain('列表加载失败')

    mocks.api.fetchPrompts.mockResolvedValueOnce({ items: [TEMPLATE_A], total: 1 })
    await buttonIn(wrapper, '刷新').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('模板一')
  })
})

describe('SettingsPromptTab · 新建与编辑', () => {
  it('新建提示词：调用 createPrompt，保存后进入编辑并清零 dirty', async () => {
    const created: PromptLibraryItem = {
      ...TEMPLATE_B,
      id: 3,
      name: '新模板',
      note: '新备注',
      content: '新正文',
      content_hash: 'cccccccc',
    }
    mocks.api.createPrompt.mockResolvedValue(created)
    const wrapper = mountTab(
      makePrompt({ is_custom: false, prompt_id: null, prompt_name: '系统默认提示词' }),
    )
    await flushPromises()

    await buttonIn(wrapper, '新建提示词').trigger('click')
    const inputs = wrapper.findAll('.prompt-editor input')
    await inputs[0]!.setValue('新模板')
    await inputs[1]!.setValue('新备注')
    await wrapper.find('textarea').setValue('新正文')
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])

    await buttonIn(wrapper, '保存').trigger('click')
    await flushPromises()

    expect(mocks.api.createPrompt).toHaveBeenCalledWith({
      name: '新模板',
      note: '新备注',
      content: '新正文',
    })
    expect(wrapper.text()).toContain('新模板')
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
  })

  it('编辑已有提示词：保存调用 updatePrompt，正文变化后仍保持编辑态', async () => {
    const updated = { ...TEMPLATE_A, content: '修改后的正文', content_hash: 'dddddddd' }
    mocks.api.updatePrompt.mockResolvedValue(updated)
    const wrapper = mountTab()
    await flushPromises()

    await wrapper.find('textarea').setValue('修改后的正文')
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])

    await buttonIn(wrapper, '保存').trigger('click')
    await flushPromises()
    expect(mocks.api.updatePrompt).toHaveBeenCalledWith(1, {
      name: '模板一',
      note: '日常使用',
      content: '修改后的正文',
    })
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
  })

  it('填入系统默认正文可用于新建模板', async () => {
    const wrapper = mountTab(
      makePrompt({ is_custom: false, prompt_id: null, prompt_name: '系统默认提示词' }),
    )
    await flushPromises()
    await buttonIn(wrapper, '新建提示词').trigger('click')
    await buttonIn(wrapper, '填入系统默认正文').trigger('click')
    expect((wrapper.find('textarea').element as HTMLTextAreaElement).value).toBe('系统默认正文')
  })

  it('复制提示词：调用 copyPrompt 并把副本加入列表', async () => {
    mocks.api.copyPrompt.mockResolvedValue({ ...TEMPLATE_B, id: 4, name: '模板一 副本' })
    const wrapper = mountTab()
    await flushPromises()
    const row = rowOf(wrapper, '模板一')
    await row
      .findAll('button')
      .find((b) => b.text().trim() === '复制')!
      .trigger('click')
    await flushPromises()
    expect(mocks.api.copyPrompt).toHaveBeenCalledWith(1)
    expect(wrapper.text()).toContain('模板一 副本')
  })
})

describe('SettingsPromptTab · 绑定、删除与恢复默认', () => {
  it('设为当前：调用 bindPrompt 并通知父级刷新', async () => {
    const wrapper = mountTab()
    await flushPromises()
    const row = rowOf(wrapper, '模板二')
    await row
      .findAll('button')
      .find((b) => b.text().trim() === '设为当前')!
      .trigger('click')
    await flushPromises()
    expect(mocks.api.bindPrompt).toHaveBeenCalledWith(MODEL, 2)
    expect(wrapper.emitted('saved')).toHaveLength(1)
  })

  it('被模型绑定的提示词禁止删除；未绑定提示词确认后调用 deletePrompt', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountTab()
    await flushPromises()

    const boundRow = rowOf(wrapper, '模板一')
    const boundDelete = boundRow.findAll('button').find((b) => b.text().trim() === '删除')!
    expect(boundDelete.attributes('disabled')).toBeDefined()

    mocks.api.deletePrompt.mockResolvedValue({ message: '已删除', prompt_id: 2 })
    const otherRow = rowOf(wrapper, '模板二')
    await otherRow
      .findAll('button')
      .find((b) => b.text().trim() === '删除')!
      .trigger('click')
    const confirm = getConfirm()
    expect(confirm?.content).toContain('模板二')
    await confirm?.onOk?.()
    await flushPromises()
    expect(mocks.api.deletePrompt).toHaveBeenCalledWith(2)
    expect(wrapper.text()).not.toContain('模板二')
  })

  it('恢复系统默认：确认后调用 resetPrompt 并通知父级刷新', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountTab()
    await flushPromises()
    await buttonIn(wrapper, '恢复系统默认提示词').trigger('click')
    const confirm = getConfirm()
    expect(confirm?.content).toContain('解除模型')
    await confirm?.onOk?.()
    await flushPromises()
    expect(mocks.api.resetPrompt).toHaveBeenCalledWith(MODEL)
    expect(wrapper.emitted('saved')).toHaveLength(1)
  })

  it('设为当前后重新拉取词库，同步 used_by_models 与删除禁用状态', async () => {
    mocks.api.fetchPrompts
      .mockResolvedValueOnce({ items: [TEMPLATE_A, TEMPLATE_B], total: 2 })
      .mockResolvedValueOnce({
        items: [
          { ...TEMPLATE_A, used_by_models: [] },
          { ...TEMPLATE_B, used_by_models: [MODEL] },
        ],
        total: 2,
      })
    const wrapper = mountTab()
    await flushPromises()

    const rowB = rowOf(wrapper, '模板二')
    await rowB
      .findAll('button')
      .find((b) => b.text().trim() === '设为当前')!
      .trigger('click')
    await flushPromises()

    expect(mocks.api.fetchPrompts).toHaveBeenCalledTimes(2)
    const deleteOf = (name: string) =>
      rowOf(wrapper, name)
        .findAll('button')
        .find((b) => b.text().trim() === '删除')!
    expect(deleteOf('模板二').attributes('disabled')).toBeDefined()
    expect(deleteOf('模板一').attributes('disabled')).toBeUndefined()
    expect(rowOf(wrapper, '模板二').text()).toContain('使用模型：qwen3-vl:8b')
  })

  it('恢复系统默认后重新拉取词库，原绑定模板可删除', async () => {
    const getConfirm = captureConfirm()
    mocks.api.fetchPrompts
      .mockResolvedValueOnce({ items: [TEMPLATE_A, TEMPLATE_B], total: 2 })
      .mockResolvedValueOnce({
        items: [
          { ...TEMPLATE_A, used_by_models: [] },
          { ...TEMPLATE_B, used_by_models: [] },
        ],
        total: 2,
      })
    const wrapper = mountTab()
    await flushPromises()
    await buttonIn(wrapper, '恢复系统默认提示词').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.fetchPrompts).toHaveBeenCalledTimes(2)
    const deleteA = rowOf(wrapper, '模板一')
      .findAll('button')
      .find((b) => b.text().trim() === '删除')!
    expect(deleteA.attributes('disabled')).toBeUndefined()
  })
})
