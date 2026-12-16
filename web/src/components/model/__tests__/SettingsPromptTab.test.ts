/**
 * 分析 Prompt 子页（SettingsPromptTab）测试：
 * - 继承/自定义状态、prompt_version / default_prompt_version / 字符数展示；
 * - 编辑 dirty、撤销、保存（PUT /ai/prompt?model=）、恢复默认确认（仅自定义可用）；
 * - 版本历史按模型加载、保存版本（先保存 Prompt 再 save-version）、回滚确认；
 * - 错误中文提示与版本历史加载失败重试。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ArcoVue, { Modal } from '@arco-design/web-vue'
import type { PromptData } from '@/composables/useAiSettingsApi'

const mocks = vi.hoisted(() => ({
  api: {
    savePrompt: vi.fn(),
    resetPrompt: vi.fn(),
    fetchPromptVersions: vi.fn(),
    savePromptVersion: vi.fn(),
    rollbackPrompt: vi.fn(),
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
const CUSTOM_PROMPT = '当前自定义分析 Prompt 正文'
const DEFAULT_PROMPT = '全局默认分析 Prompt 正文'

function makePrompt(over: Partial<PromptData> = {}): PromptData {
  return {
    prompt: CUSTOM_PROMPT,
    length: CUSTOM_PROMPT.length,
    model: MODEL,
    is_custom: true,
    prompt_version: 'a1b2c3d4',
    default_prompt_version: 'deadbeef',
    ...over,
  }
}

const defaultPromptData = makePrompt({
  prompt: DEFAULT_PROMPT,
  length: DEFAULT_PROMPT.length,
  is_custom: false,
  prompt_version: 'deadbeef',
})

interface ConfirmOptions {
  title?: string
  content?: string
  okText?: string
  cancelText?: string
  onOk?: () => unknown
  onCancel?: () => void
}

function captureConfirm() {
  let captured: ConfirmOptions | null = null
  vi.spyOn(Modal, 'confirm').mockImplementation(((options: ConfirmOptions) => {
    captured = options
    return {} as never
  }) as never)
  return () => captured
}

function mountTab(prompt: PromptData | null = makePrompt(), extra: { saving?: boolean } = {}) {
  return mount(SettingsPromptTab, {
    props: { model: MODEL, prompt, ...extra },
    global: { plugins: [ArcoVue] },
  })
}

function buttonIn(wrapper: VueWrapper, text: string) {
  const hit = wrapper.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

function textareaValue(wrapper: VueWrapper): string {
  return (wrapper.find('textarea').element as HTMLTextAreaElement).value
}

function versionRows(wrapper: VueWrapper) {
  return wrapper.findAll('.version-row')
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.api.fetchPromptVersions.mockResolvedValue({
    versions: [],
    current: '',
    model: MODEL,
    current_prompt_version: 'a1b2c3d4',
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SettingsPromptTab · 状态与展示', () => {
  it('自定义 Prompt：展示状态、当前/默认 hash、字符数；保存与撤销初始禁用', () => {
    const wrapper = mountTab()
    const text = wrapper.text()
    expect(text).toContain('自定义 Prompt')
    expect(text).toContain('当前版本：a1b2c3d4')
    expect(text).toContain('默认版本：deadbeef')
    expect(text).toContain(`字符数：${CUSTOM_PROMPT.length}`)
    expect(textareaValue(wrapper)).toBe(CUSTOM_PROMPT)
    expect(buttonIn(wrapper, '保存 Prompt').attributes('disabled')).toBeDefined()
    expect(buttonIn(wrapper, '撤销修改').attributes('disabled')).toBeDefined()
    // 自定义时「恢复默认 Prompt」可用
    expect(buttonIn(wrapper, '恢复默认 Prompt').attributes('disabled')).toBeUndefined()
  })

  it('继承全局默认 Prompt：展示继承状态与默认 hash，恢复默认按钮不可用', async () => {
    const wrapper = mountTab(defaultPromptData)
    const text = wrapper.text()
    expect(text).toContain('继承全局默认 Prompt')
    expect(text).toContain('当前版本：deadbeef')
    expect(text).toContain('默认版本：deadbeef')
    expect(textareaValue(wrapper)).toBe(DEFAULT_PROMPT)
    expect(buttonIn(wrapper, '恢复默认 Prompt').attributes('disabled')).toBeDefined()
  })

  it('空态：prompt 为 null 时提示且不渲染编辑器', () => {
    const wrapper = mountTab(null)
    expect(wrapper.text()).toContain('暂无 Prompt 数据')
    expect(wrapper.find('textarea').exists()).toBe(false)
  })
})

describe('SettingsPromptTab · 编辑、撤销与保存', () => {
  it('编辑后上报 dirty，撤销修改回到基线并清零', async () => {
    const wrapper = mountTab()
    await wrapper.find('textarea').setValue('修改后的 Prompt')
    await wrapper.vm.$nextTick()

    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])
    expect(wrapper.text()).toContain('未保存 1 项')
    expect(buttonIn(wrapper, '保存 Prompt').attributes('disabled')).toBeUndefined()

    await buttonIn(wrapper, '撤销修改').trigger('click')
    await wrapper.vm.$nextTick()

    expect(textareaValue(wrapper)).toBe(CUSTOM_PROMPT)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
    expect(mocks.message.info).toHaveBeenCalledWith('已撤销未保存的修改')
  })

  it('保存 Prompt：PUT /ai/prompt?model=，成功后清 dirty 并 emit saved', async () => {
    mocks.api.savePrompt.mockResolvedValue({
      message: 'Prompt 已更新',
      model: MODEL,
      is_custom: true,
      prompt_version: 'newhash1',
    })
    const wrapper = mountTab()
    await wrapper.find('textarea').setValue('新的分析 Prompt')
    await wrapper.vm.$nextTick()

    await buttonIn(wrapper, '保存 Prompt').trigger('click')
    await flushPromises()

    expect(mocks.api.savePrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.savePrompt).toHaveBeenCalledWith(MODEL, '新的分析 Prompt')
    expect(mocks.api.resetPrompt).not.toHaveBeenCalled()
    expect(mocks.api.savePromptVersion).not.toHaveBeenCalled()
    expect(mocks.message.success).toHaveBeenCalledWith(
      expect.stringContaining(`Prompt 已保存（模型 ${MODEL}`),
    )
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
  })

  it('空 Prompt 不允许保存（按钮禁用）', async () => {
    const wrapper = mountTab()
    await wrapper.find('textarea').setValue('   ')
    await wrapper.vm.$nextTick()
    expect(buttonIn(wrapper, '保存 Prompt').attributes('disabled')).toBeDefined()
    expect(buttonIn(wrapper, '保存版本').attributes('disabled')).toBeDefined()
  })

  it('保存失败：中文错误提示、保留 dirty、不 emit saved', async () => {
    mocks.api.savePrompt.mockRejectedValue({
      response: { data: { detail: 'Prompt 不能为空' } },
    })
    const wrapper = mountTab()
    await wrapper.find('textarea').setValue('失败时保留的 Prompt')
    await wrapper.vm.$nextTick()

    await buttonIn(wrapper, '保存 Prompt').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('Prompt 不能为空')
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])
    expect(textareaValue(wrapper)).toBe('失败时保留的 Prompt')
  })
})

describe('SettingsPromptTab · 恢复默认 Prompt', () => {
  it('仅自定义时可用：确认后 DELETE /ai/prompt?model=，提示已继承默认', async () => {
    const getConfirm = captureConfirm()
    mocks.api.resetPrompt.mockResolvedValue({
      message: `已清除模型 '${MODEL}' 的自定义 Prompt，恢复默认 Prompt`,
      model: MODEL,
      prompt: DEFAULT_PROMPT,
      is_custom: false,
      prompt_version: 'deadbeef',
    })
    const wrapper = mountTab()
    // 先制造未保存修改：恢复默认会丢弃它并清零 dirty
    await wrapper.find('textarea').setValue('未保存的修改')
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])

    await buttonIn(wrapper, '恢复默认 Prompt').trigger('click')
    expect(getConfirm()?.title).toBe('恢复默认 Prompt')
    expect(getConfirm()?.content).toContain(MODEL)
    expect(getConfirm()?.content).toContain('全局默认 Prompt')
    // 取消不调用后端
    expect(mocks.api.resetPrompt).not.toHaveBeenCalled()

    await buttonIn(wrapper, '恢复默认 Prompt').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.resetPrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.resetPrompt).toHaveBeenCalledWith(MODEL)
    expect(textareaValue(wrapper)).toBe(DEFAULT_PROMPT)
    expect(mocks.message.success).toHaveBeenCalledWith(
      expect.stringContaining('当前继承全局默认 Prompt'),
    )
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
  })

  it('恢复默认失败：中文错误提示且不 emit saved', async () => {
    const getConfirm = captureConfirm()
    mocks.api.resetPrompt.mockRejectedValue({
      response: { data: { detail: '未知模型：qwen3-vl:8b' } },
    })
    const wrapper = mountTab()

    await buttonIn(wrapper, '恢复默认 Prompt').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('未知模型：qwen3-vl:8b')
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(textareaValue(wrapper)).toBe(CUSTOM_PROMPT)
  })
})

describe('SettingsPromptTab · 版本历史与回滚', () => {
  const versions = [
    { prompt: '较新的版本', saved_at: '2026-12-15T10:20:30.123456', length: 5 },
    { prompt: '较旧的版本', saved_at: '2026-12-14T09:05:00', length: 5 },
  ]

  it('版本历史按所选模型加载并展示序号/时间/长度；回滚需确认且按 model 调用', async () => {
    const getConfirm = captureConfirm()
    mocks.api.fetchPromptVersions.mockResolvedValue({
      versions,
      current: '当前...',
      model: MODEL,
      current_prompt_version: 'a1b2c3d4',
    })
    mocks.api.rollbackPrompt.mockResolvedValue({
      message: '已回滚到版本 #1',
      prompt: '回滚后的 Prompt',
      model: MODEL,
      current_prompt_version: 'rolled01',
    })
    const wrapper = mountTab()

    await buttonIn(wrapper, '版本历史').trigger('click')
    await flushPromises()

    expect(mocks.api.fetchPromptVersions).toHaveBeenCalledWith(MODEL)
    expect(versionRows(wrapper)).toHaveLength(2)
    const listText = wrapper.find('.prompt-versions').text()
    expect(listText).toContain('版本 #2')
    expect(listText).toContain('2026-12-15 10:20')
    expect(listText).toContain('版本 #1')
    expect(listText).toContain('2026-12-14 09:05')
    expect(listText).toContain('5 字符')

    // 点第一行回滚：先确认，不直接调用
    await versionRows(wrapper)[0].find('button').trigger('click')
    expect(getConfirm()?.title).toBe('回滚 Prompt 版本')
    expect(getConfirm()?.content).toContain('版本 #2')
    expect(getConfirm()?.content).toContain('未保存的修改都会被覆盖')
    expect(mocks.api.rollbackPrompt).not.toHaveBeenCalled()

    await versionRows(wrapper)[0].find('button').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.rollbackPrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.rollbackPrompt).toHaveBeenCalledWith(0, MODEL)
    expect(textareaValue(wrapper)).toBe('回滚后的 Prompt')
    expect(mocks.message.success).toHaveBeenCalledWith('已回滚到版本 #1')
    expect(wrapper.emitted('saved')).toHaveLength(1)
    // 回滚后重新拉取版本列表
    expect(mocks.api.fetchPromptVersions).toHaveBeenCalledTimes(2)
  })

  it('回滚失败：中文错误提示且不 emit saved', async () => {
    const getConfirm = captureConfirm()
    mocks.api.fetchPromptVersions.mockResolvedValue({
      versions,
      current: '当前...',
      model: MODEL,
      current_prompt_version: 'a1b2c3d4',
    })
    mocks.api.rollbackPrompt.mockRejectedValue({
      response: { data: { detail: '无效的版本索引' } },
    })
    const wrapper = mountTab()
    await buttonIn(wrapper, '版本历史').trigger('click')
    await flushPromises()

    await versionRows(wrapper)[0].find('button').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('无效的版本索引')
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(textareaValue(wrapper)).toBe(CUSTOM_PROMPT)
  })

  it('版本历史加载失败：展示错误与重试按钮，重试成功后恢复列表', async () => {
    mocks.api.fetchPromptVersions
      .mockRejectedValueOnce({ response: { data: { detail: '版本文件损坏' } } })
      .mockResolvedValueOnce({
        versions: [versions[0]],
        current: '当前...',
        model: MODEL,
        current_prompt_version: 'a1b2c3d4',
      })
    const wrapper = mountTab()
    await buttonIn(wrapper, '版本历史').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('版本文件损坏')
    expect(wrapper.text()).toContain('版本文件损坏')
    const retry = buttonIn(wrapper, '重试')
    await retry.trigger('click')
    await flushPromises()

    expect(mocks.api.fetchPromptVersions).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('版本 #1')
    expect(wrapper.text()).not.toContain('版本文件损坏')
  })
})

describe('SettingsPromptTab · 保存版本', () => {
  it('有未保存修改时：先保存 Prompt 再 save-version，随后展开并刷新版本历史', async () => {
    mocks.api.savePrompt.mockResolvedValue({
      message: 'Prompt 已更新',
      model: MODEL,
      is_custom: true,
      prompt_version: 'newhash1',
    })
    mocks.api.savePromptVersion.mockResolvedValue({
      message: '已保存版本 #1',
      total_versions: 1,
      model: MODEL,
    })
    mocks.api.fetchPromptVersions.mockResolvedValue({
      versions: [{ prompt: '新的分析 Prompt', saved_at: '2026-12-15T11:00:00', length: 7 }],
      current: '新的分析 Prompt...',
      model: MODEL,
      current_prompt_version: 'newhash1',
    })
    const wrapper = mountTab()
    await wrapper.find('textarea').setValue('新的分析 Prompt')
    await wrapper.vm.$nextTick()

    await buttonIn(wrapper, '保存版本').trigger('click')
    await flushPromises()

    expect(mocks.api.savePrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.savePrompt).toHaveBeenCalledWith(MODEL, '新的分析 Prompt')
    expect(mocks.api.savePromptVersion).toHaveBeenCalledTimes(1)
    expect(mocks.api.savePromptVersion).toHaveBeenCalledWith(MODEL)
    // 顺序：先保存 Prompt，再保存版本
    expect(mocks.api.savePrompt.mock.invocationCallOrder[0]).toBeLessThan(
      mocks.api.savePromptVersion.mock.invocationCallOrder[0],
    )
    expect(mocks.message.success).toHaveBeenCalledWith('当前 Prompt 已保存为版本')
    expect(mocks.api.fetchPromptVersions).toHaveBeenCalledWith(MODEL)
    expect(wrapper.find('.prompt-versions').exists()).toBe(true)
    expect(wrapper.text()).toContain('版本 #1')
    expect(wrapper.emitted('saved')).toHaveLength(1)
  })

  it('无未保存修改时：只 save-version，不重复保存 Prompt', async () => {
    mocks.api.savePromptVersion.mockResolvedValue({
      message: '已保存版本 #2',
      total_versions: 2,
      model: MODEL,
    })
    const wrapper = mountTab()

    await buttonIn(wrapper, '保存版本').trigger('click')
    await flushPromises()

    expect(mocks.api.savePrompt).not.toHaveBeenCalled()
    expect(mocks.api.savePromptVersion).toHaveBeenCalledTimes(1)
    expect(mocks.api.savePromptVersion).toHaveBeenCalledWith(MODEL)
  })

  it('保存版本失败：中文错误提示且不展开历史', async () => {
    mocks.api.savePromptVersion.mockRejectedValue({
      response: { data: { detail: '版本保存失败' } },
    })
    const wrapper = mountTab()
    await buttonIn(wrapper, '保存版本').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('版本保存失败')
    expect(wrapper.find('.prompt-versions').exists()).toBe(false)
  })
})
