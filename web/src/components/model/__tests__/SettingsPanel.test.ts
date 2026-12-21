/**
 * 分析配置与调优工作台容器（SettingsPanel）测试：
 * - 初始化：overview + 激活模型 config/prompt；URL query model 优先；四子页与 tab 名；
 * - 作用域条：编辑模型下拉（当前生效/未安装标记）、未保存计数、无激活切换/危险重置/人物简介；
 * - 模型切换：加载目标 config/prompt、不切激活模型；dirty 时确认（取消保持/确认切换）；
 * - 保存参数 / 保存 Prompt / 模型配置清除后由父级刷新对应数据并清 dirty；
 * - 离开路由 dirty 确认（取消 next(false)、确认 next()）；加载失败错误态与重试。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type DOMWrapper, type VueWrapper } from '@vue/test-utils'
import ArcoVue, { Modal } from '@arco-design/web-vue'
import type {
  AiConfigData,
  AiConfigValues,
  ModelConfigOverview,
  ModelConfigOverviewItem,
  PromptData,
} from '@/composables/useAiSettingsApi'

const mocks = vi.hoisted(() => ({
  api: {
    fetchModelConfigOverview: vi.fn(),
    fetchConfig: vi.fn(),
    saveConfig: vi.fn(),
    clearModelConfig: vi.fn(),
    copyModelConfig: vi.fn(),
    fetchPrompt: vi.fn(),
    fetchPrompts: vi.fn(),
    createPrompt: vi.fn(),
    updatePrompt: vi.fn(),
    copyPrompt: vi.fn(),
    deletePrompt: vi.fn(),
    bindPrompt: vi.fn(),
    resetPrompt: vi.fn(),
  },
  routeQuery: {} as Record<string, string>,
  leaveGuard: null as
    null | ((to: unknown, from: unknown, next: (value?: boolean) => void) => void),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.routeQuery }),
  onBeforeRouteLeave: (
    guard: (to: unknown, from: unknown, next: (value?: boolean) => void) => void,
  ) => {
    mocks.leaveGuard = guard
  },
}))

vi.mock('@/composables/useAiSettingsApi', () => ({
  useAiSettingsApi: () => mocks.api,
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import SettingsPanel from '../SettingsPanel.vue'
import SettingsParamsTab from '../SettingsParamsTab.vue'
import SettingsPromptTab from '../SettingsPromptTab.vue'
import SettingsModelsTab from '../SettingsModelsTab.vue'
import SettingsTestCard from '../SettingsTestCard.vue'

const MODEL_A = 'qwen3-vl:8b'
const MODEL_B = 'qwen3-vl:8b-thinking'
const MODEL_C = 'offline:latest'

const DEFAULTS: AiConfigValues = {
  timeout: 300,
  temperature: 0.7,
  top_p: 0.9,
  top_k: 40,
  num_predict: 4096,
  num_ctx: 16384,
  think: false,
}

const MODELS: ModelConfigOverviewItem[] = [
  {
    name: MODEL_A,
    is_active: true,
    installed: true,
    has_config: true,
    config_fields: ['timeout', 'num_predict'],
    overrides: { timeout: 180, num_predict: 2048 },
    has_prompt: true,
    prompt_length: 8,
  },
  {
    name: MODEL_B,
    is_active: false,
    installed: true,
    has_config: false,
    config_fields: [],
    overrides: {},
    has_prompt: false,
    prompt_length: 0,
  },
  {
    name: MODEL_C,
    is_active: false,
    installed: false,
    has_config: true,
    config_fields: ['temperature'],
    overrides: { temperature: 0.5 },
    has_prompt: false,
    prompt_length: 0,
  },
]

function makeOverview(over: Partial<ModelConfigOverview> = {}): ModelConfigOverview {
  return {
    ollama_connected: true,
    defaults: { ...DEFAULTS },
    models: MODELS.map((m) => ({
      ...m,
      overrides: { ...m.overrides },
      config_fields: [...m.config_fields],
    })),
    ...over,
  }
}

function configFor(model: string): AiConfigData {
  const base: AiConfigData = {
    active_model: MODEL_A,
    model,
    ollama_base_url: 'http://127.0.0.1:11434',
    defaults: { ...DEFAULTS },
    values: { ...DEFAULTS },
    overrides: {},
  }
  if (model === MODEL_A) {
    return {
      ...base,
      values: { ...DEFAULTS, timeout: 180, num_predict: 2048 },
      overrides: { timeout: 180, num_predict: 2048 },
    }
  }
  return base
}

function promptFor(model: string): PromptData {
  if (model === MODEL_A) {
    return {
      prompt: '自定义分析 Prompt',
      default_prompt: '默认分析 Prompt',
      length: 8,
      model,
      is_custom: true,
      prompt_version: 'a1b2c3d4',
      default_prompt_version: 'deadbeef',
      prompt_id: 1,
      prompt_name: '模型 A 模板',
    }
  }
  return {
    prompt: '默认分析 Prompt',
    default_prompt: '默认分析 Prompt',
    length: 7,
    model,
    is_custom: false,
    prompt_version: 'deadbeef',
    default_prompt_version: 'deadbeef',
    prompt_id: null,
    prompt_name: '系统默认提示词',
  }
}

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

async function mountPanel(props: Record<string, unknown> = {}) {
  const wrapper = mount(SettingsPanel, { props, global: { plugins: [ArcoVue] } })
  await flushPromises()
  await wrapper.vm.$nextTick()
  await flushPromises()
  return wrapper
}

function scopeText(wrapper: VueWrapper): string {
  return wrapper.find('.scope-bar').text()
}

function scopeSelect(wrapper: VueWrapper) {
  return wrapper.findAllComponents({ name: 'Select' })[0]
}

async function changeModel(wrapper: VueWrapper, model: string) {
  scopeSelect(wrapper).vm.$emit('change', model)
  await wrapper.vm.$nextTick()
  await flushPromises()
  await wrapper.vm.$nextTick()
}

function buttonIn(root: VueWrapper | DOMWrapper<Element>, text: string) {
  const hit = root.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

function paramsForm(wrapper: VueWrapper): AiConfigValues {
  const tab = wrapper.findComponent(SettingsParamsTab)
  return (tab.vm as unknown as { form: AiConfigValues }).form
}

function promptTabOf(wrapper: VueWrapper) {
  return wrapper.findComponent(SettingsPromptTab)
}

function modelsTabOf(wrapper: VueWrapper) {
  return wrapper.findComponent(SettingsModelsTab)
}

function rowOfModels(root: VueWrapper, model: string): DOMWrapper<Element> {
  const row = root.findAll('tbody tr').find((r) => r.text().includes(model))
  if (!row) throw new Error(`找不到模型行「${model}」`)
  return row
}

async function makeDirtyParams(wrapper: VueWrapper, timeout = 200) {
  paramsForm(wrapper).timeout = timeout
  await wrapper.vm.$nextTick()
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.routeQuery = {}
  mocks.leaveGuard = null
  mocks.api.fetchModelConfigOverview.mockResolvedValue(makeOverview())
  mocks.api.fetchConfig.mockImplementation(async (model: string) => configFor(model))
  mocks.api.fetchPrompt.mockImplementation(async (model: string) => promptFor(model))
  mocks.api.saveConfig.mockResolvedValue({
    message: '模型参数已保存',
    model: MODEL_A,
    values: { ...DEFAULTS, timeout: 200, num_predict: 2048 },
    overrides: { timeout: 200, num_predict: 2048 },
    defaults: DEFAULTS,
  })
  mocks.api.clearModelConfig.mockResolvedValue({
    message: `已清除模型 '${MODEL_A}' 的参数覆盖，恢复全局默认值`,
    model: MODEL_A,
    values: DEFAULTS,
    overrides: {},
  })
  mocks.api.copyModelConfig.mockResolvedValue({
    message: '已复制',
    source: MODEL_A,
    destination: MODEL_B,
    copied_config: true,
    copied_prompt: true,
  })
  mocks.api.fetchPrompts.mockResolvedValue({
    items: [
      {
        id: 1,
        name: '模型 A 模板',
        note: '',
        content: '自定义分析 Prompt',
        content_hash: 'a1b2c3d4',
        created_at: '2026-12-21T00:00:00Z',
        updated_at: '2026-12-21T00:00:00Z',
        used_by_models: [MODEL_A],
      },
    ],
    total: 1,
  })
  mocks.api.updatePrompt.mockResolvedValue({
    id: 1,
    name: '模型 A 模板',
    note: '',
    content: '新的分析 Prompt',
    content_hash: 'newhash1',
    created_at: '2026-12-21T00:00:00Z',
    updated_at: '2026-12-21T00:00:00Z',
    used_by_models: [MODEL_A],
  })
  mocks.api.bindPrompt.mockResolvedValue({
    ...promptFor(MODEL_A),
    message: '已设置当前提示词',
  })
  mocks.api.resetPrompt.mockResolvedValue({
    ...promptFor(MODEL_B),
    message: '已恢复系统默认提示词',
    model: MODEL_A,
    prompt: '默认分析 Prompt',
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SettingsPanel · 初始化与信息架构', () => {
  it('加载 overview + 激活模型 config/prompt，渲染作用域条与四个子页（无激活切换/危险重置/人物简介）', async () => {
    const wrapper = await mountPanel()

    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_A)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_A)

    const scope = scopeText(wrapper)
    expect(scope).toContain('分析配置与调优')
    expect(scope).toContain('编辑模型')
    expect(scope).toContain('当前生效')
    expect(scope).toContain('未保存 0 项')
    expect(scope).toContain('当前生效模型：qwen3-vl:8b')
    expect(scope).toContain('切换生效模型请到「模型管理」')

    // tab 名与四子页挂载（不懒加载，dirty 状态不会因切 tab 丢失）
    const tabTitles = wrapper.findAll('.arco-tabs-tab').map((t) => t.text().trim())
    expect(tabTitles).toEqual(['参数与采样', '分析 Prompt', '试跑', '模型配置'])
    expect(wrapper.findComponent(SettingsParamsTab).exists()).toBe(true)
    expect(wrapper.findComponent(SettingsPromptTab).exists()).toBe(true)
    expect(wrapper.findComponent(SettingsModelsTab).exists()).toBe(true)
    expect(wrapper.findComponent(SettingsTestCard).exists()).toBe(true)

    // 四子页内容均已渲染（默认参数、Prompt hash、试跑、模型总览）
    const text = wrapper.text()
    expect(text).toContain('全局默认：300 秒')
    expect(text).toContain('当前版本：a1b2c3d4')
    expect(text).toContain('开始测试')
    expect(text).toContain('模型配置总览')
    expect(text).toContain(MODEL_C)

    // 试跑接收所选模型与未保存状态
    expect(wrapper.findComponent(SettingsTestCard).props('model')).toBe(MODEL_A)
    expect(wrapper.findComponent(SettingsTestCard).props('hasUnsaved')).toBe(false)

    // 不包含已迁出/已移除内容；无激活模型切换
    expect(text).not.toContain('重置所有数据')
    expect(text).not.toContain('人物简介')
    expect(text).not.toContain('置信度')
    expect(text).not.toContain('危险操作')
    expect(text).not.toContain('激活模型')
    expect(wrapper.findAll('button').some((b) => b.text().includes('激活'))).toBe(false)
  })

  it('URL query model 可用时作为初始编辑模型；不可用时回退激活模型', async () => {
    mocks.routeQuery = { model: MODEL_C }
    let wrapper = await mountPanel()

    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_C)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_C)
    // 编辑对象是未安装模型：作用域条给出标记与提示，但生效模型仍是 A
    const scope = scopeText(wrapper)
    expect(scope).toContain('未安装')
    expect(scope).toContain('未在 Ollama 中检测到')
    expect(scope).toContain('当前生效模型：qwen3-vl:8b')
    wrapper.unmount()

    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchPrompt.mockClear()
    mocks.routeQuery = { model: '不存在的模型' }
    wrapper = await mountPanel()
    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_A)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_A)
    expect(scopeText(wrapper)).not.toContain('未在 Ollama 中检测到')
  })
})

describe('SettingsPanel · 模型切换与未保存保护', () => {
  it('切换编辑模型加载目标 config/prompt，不切换激活模型；无 dirty 不弹确认', async () => {
    const getConfirm = captureConfirm()
    const wrapper = await mountPanel()
    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchPrompt.mockClear()
    mocks.api.fetchModelConfigOverview.mockClear()

    await changeModel(wrapper, MODEL_B)

    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_B)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_B)
    // 不刷新 overview、不调用任何写入/激活接口
    expect(mocks.api.fetchModelConfigOverview).not.toHaveBeenCalled()
    expect(mocks.api.saveConfig).not.toHaveBeenCalled()
    expect(mocks.api.copyModelConfig).not.toHaveBeenCalled()
    expect(getConfirm()).toBeNull()

    // 激活模型仍是 A
    expect(scopeText(wrapper)).toContain('当前生效模型：qwen3-vl:8b')
    expect(scopeSelect(wrapper).props('modelValue')).toBe(MODEL_B)
    expect(wrapper.findComponent(SettingsTestCard).props('model')).toBe(MODEL_B)
    expect(scopeText(wrapper)).toContain('未保存 0 项')
  })

  it('未保存时切模型先确认：取消保持当前模型，确认后丢弃修改并加载新模型', async () => {
    const getConfirm = captureConfirm()
    const wrapper = await mountPanel()
    await makeDirtyParams(wrapper)
    expect(scopeText(wrapper)).toContain('未保存 1 项')
    expect(wrapper.findComponent(SettingsTestCard).props('hasUnsaved')).toBe(true)

    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchPrompt.mockClear()

    // 打开下拉选择 MODEL_B → 先弹确认
    await changeModel(wrapper, MODEL_B)
    const first = getConfirm()
    expect(first?.title).toBe('切换编辑模型')
    expect(first?.content).toContain('1 项未保存的修改')
    expect(first?.content).toContain(MODEL_B)
    // 尚未调用后端；取消（不调用 onOk）后仍编辑 A、dirty 保留
    expect(mocks.api.fetchConfig).not.toHaveBeenCalled()
    expect(scopeText(wrapper)).toContain('未保存 1 项')
    expect(scopeSelect(wrapper).props('modelValue')).toBe(MODEL_A)

    // 再次选择并确认：丢弃修改，加载 MODEL_B
    await changeModel(wrapper, MODEL_B)
    await getConfirm()?.onOk?.()
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_B)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_B)
    expect(scopeSelect(wrapper).props('modelValue')).toBe(MODEL_B)
    expect(scopeText(wrapper)).toContain('未保存 0 项')
    expect(wrapper.findComponent(SettingsTestCard).props('hasUnsaved')).toBe(false)
    expect(wrapper.findComponent(SettingsTestCard).props('model')).toBe(MODEL_B)
    // 激活模型始终未变
    expect(scopeText(wrapper)).toContain('当前生效模型：qwen3-vl:8b')
  })

  it('未保存项总数 = 参数修改项 + Prompt 修改项', async () => {
    const wrapper = await mountPanel()
    await makeDirtyParams(wrapper)
    await promptTabOf(wrapper).find('textarea').setValue('未保存的 Prompt 草稿')
    await wrapper.vm.$nextTick()
    await flushPromises()

    expect(scopeText(wrapper)).toContain('未保存 2 项')
    expect(wrapper.findComponent(SettingsTestCard).props('hasUnsaved')).toBe(true)
  })
})

describe('SettingsPanel · 离开路由确认', () => {
  it('无未保存修改时直接放行，不弹确认', async () => {
    captureConfirm()
    await mountPanel()
    const next = vi.fn()
    expect(mocks.leaveGuard).toBeTypeOf('function')

    mocks.leaveGuard?.({}, {}, next)

    expect(next).toHaveBeenCalledTimes(1)
    expect(next.mock.calls[0]).toEqual([])
    expect(Modal.confirm).not.toHaveBeenCalled()
  })

  it('有未保存修改时：取消调用 next(false)，确认才调用 next() 放行', async () => {
    const getConfirm = captureConfirm()
    const wrapper = await mountPanel()
    await makeDirtyParams(wrapper)
    expect(scopeText(wrapper)).toContain('未保存 1 项')

    // 第一次尝试离开：取消
    const nextCancel = vi.fn()
    mocks.leaveGuard?.({}, {}, nextCancel)
    const cancelDialog = getConfirm()
    expect(cancelDialog?.title).toBe('离开参数调优页')
    expect(cancelDialog?.content).toContain('1 项未保存的修改')
    expect(cancelDialog?.content).toContain('离开后将丢失')
    expect(nextCancel).not.toHaveBeenCalled()
    cancelDialog?.onCancel?.()
    expect(nextCancel).toHaveBeenCalledWith(false)

    // 第二次尝试离开：确认
    const nextOk = vi.fn()
    mocks.leaveGuard?.({}, {}, nextOk)
    const okDialog = getConfirm()
    expect(nextOk).not.toHaveBeenCalled()
    okDialog?.onOk?.()
    expect(nextOk).toHaveBeenCalledTimes(1)
    expect(nextOk.mock.calls[0]).toEqual([])
  })
})

describe('SettingsPanel · 保存后刷新', () => {
  it('参数保存成功：保存单请求 → 刷新 overview + config（不刷新 Prompt），dirty 清零', async () => {
    const wrapper = await mountPanel()
    await makeDirtyParams(wrapper, 200)
    expect(scopeText(wrapper)).toContain('未保存 1 项')

    const updatedConfig: AiConfigData = {
      ...configFor(MODEL_A),
      values: { ...DEFAULTS, timeout: 200, num_predict: 2048 },
      overrides: { timeout: 200, num_predict: 2048 },
    }
    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchModelConfigOverview.mockClear()
    mocks.api.fetchPrompt.mockClear()
    mocks.api.fetchConfig.mockResolvedValueOnce(updatedConfig)

    await buttonIn(wrapper, '保存参数').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.saveConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.saveConfig).toHaveBeenCalledWith({
      model: MODEL_A,
      timeout: 200,
      temperature: 0.7,
      top_p: 0.9,
      top_k: 40,
      num_predict: 2048,
      num_ctx: 16384,
      think: false,
    })
    // 父级刷新 config + overview；不碰 Prompt（避免覆盖 Prompt 页未保存草稿）
    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_A)
    expect(mocks.api.fetchPrompt).not.toHaveBeenCalled()
    expect(scopeText(wrapper)).toContain('未保存 0 项')
    expect(paramsForm(wrapper).timeout).toBe(200)
  })

  it('Prompt 提示词保存成功：刷新 overview + prompt（不刷新参数），dirty 清零', async () => {
    const wrapper = await mountPanel()
    const promptTab = promptTabOf(wrapper)
    await promptTab.find('textarea').setValue('新的分析 Prompt')
    await wrapper.vm.$nextTick()
    await flushPromises()
    expect(scopeText(wrapper)).toContain('未保存 1 项')

    const updatedPrompt: PromptData = {
      prompt: '新的分析 Prompt',
      default_prompt: '默认分析 Prompt',
      length: 7,
      model: MODEL_A,
      is_custom: true,
      prompt_version: 'newhash1',
      default_prompt_version: 'deadbeef',
      prompt_id: 1,
      prompt_name: '模型 A 模板',
    }
    mocks.api.fetchPrompt.mockClear()
    mocks.api.fetchModelConfigOverview.mockClear()
    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchPrompt.mockResolvedValueOnce(updatedPrompt)

    await buttonIn(wrapper, '保存').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.updatePrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.updatePrompt).toHaveBeenCalledWith(1, {
      name: '模型 A 模板',
      note: '',
      content: '新的分析 Prompt',
    })
    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_A)
    expect(mocks.api.fetchConfig).not.toHaveBeenCalled()
    expect(scopeText(wrapper)).toContain('未保存 0 项')
    expect(scopeText(wrapper)).not.toContain('未保存 1 项')
  })

  it('模型配置页清除参数覆盖：刷新 overview + 当前模型 config，并清 dirty', async () => {
    const getConfirm = captureConfirm()
    const wrapper = await mountPanel()
    await makeDirtyParams(wrapper)
    expect(scopeText(wrapper)).toContain('未保存 1 项')

    // 切到模型配置子页（仅用于贴近真实操作；隐藏 tab 中的按钮同样可点）
    ;(wrapper.vm as unknown as { activeTab: string }).activeTab = 'models'
    await wrapper.vm.$nextTick()

    const clearedOverview = makeOverview({
      models: MODELS.map((m) =>
        m.name === MODEL_A ? { ...m, has_config: false, config_fields: [], overrides: {} } : m,
      ),
    })
    const clearedConfig: AiConfigData = {
      ...configFor(MODEL_A),
      values: { ...DEFAULTS },
      overrides: {},
    }
    mocks.api.fetchModelConfigOverview.mockClear()
    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchPrompt.mockClear()
    mocks.api.fetchModelConfigOverview.mockResolvedValueOnce(clearedOverview)
    mocks.api.fetchConfig.mockResolvedValueOnce(clearedConfig)

    const modelsTab = modelsTabOf(wrapper)
    await buttonIn(rowOfModels(modelsTab, MODEL_A), '清除参数覆盖').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.clearModelConfig).toHaveBeenCalledWith(MODEL_A)
    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_A)
    expect(mocks.api.fetchPrompt).not.toHaveBeenCalled()
    // 已刷新：dirty 清零、当前模型参数回退默认、总览行更新为继承默认
    expect(scopeText(wrapper)).toContain('未保存 0 项')
    expect(paramsForm(wrapper).timeout).toBe(300)
    expect(rowOfModels(modelsTab, MODEL_A).text()).toContain('继承默认')
  })

  it('模型配置页「编辑」：选中该模型并切到参数页（不切激活模型）', async () => {
    const wrapper = await mountPanel()
    mocks.api.fetchConfig.mockClear()
    mocks.api.fetchPrompt.mockClear()

    const modelsTab = modelsTabOf(wrapper)
    await buttonIn(rowOfModels(modelsTab, MODEL_B), '编辑').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_B)
    expect(mocks.api.fetchPrompt).toHaveBeenCalledWith(MODEL_B)
    expect((wrapper.vm as unknown as { activeTab: string }).activeTab).toBe('params')
    expect(scopeSelect(wrapper).props('modelValue')).toBe(MODEL_B)
    expect(scopeText(wrapper)).toContain('当前生效模型：qwen3-vl:8b')
  })
})

describe('SettingsPanel · 加载失败与重试', () => {
  it('overview 加载失败：展示中文错误与重试；重试成功后渲染工作台', async () => {
    mocks.api.fetchModelConfigOverview.mockRejectedValueOnce({
      response: { data: { detail: '后端不可用' } },
    })
    const wrapper = await mountPanel()

    const text = wrapper.text()
    expect(text).toContain('加载分析配置失败')
    expect(text).toContain('后端不可用')
    expect(text).toContain('重试')
    expect(wrapper.findComponent(SettingsParamsTab).exists()).toBe(false)
    expect(mocks.api.fetchConfig).not.toHaveBeenCalled()

    await buttonIn(wrapper, '重试').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(2)
    expect(mocks.api.fetchConfig).toHaveBeenCalledWith(MODEL_A)
    expect(wrapper.findComponent(SettingsParamsTab).exists()).toBe(true)
    expect(wrapper.text()).toContain('全局默认：300 秒')
    expect(wrapper.text()).not.toContain('加载分析配置失败')
  })

  it('config/prompt 加载失败：错误态可重试，重试时只重载目标模型数据', async () => {
    mocks.api.fetchConfig.mockRejectedValueOnce({
      response: { data: { detail: '模型配置读取失败' } },
    })
    const wrapper = await mountPanel()

    expect(wrapper.text()).toContain('加载分析配置失败')
    expect(wrapper.text()).toContain('模型配置读取失败')
    expect(wrapper.findComponent(SettingsParamsTab).exists()).toBe(false)

    await buttonIn(wrapper, '重试').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()

    // overview 已成功，重试只重载目标模型 config/prompt，不重复拉 overview
    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchConfig).toHaveBeenCalledTimes(2)
    expect(wrapper.findComponent(SettingsParamsTab).exists()).toBe(true)
    expect(wrapper.text()).toContain('全局默认：300 秒')
  })

  it('切换模型加载失败：展示错误态，重试后进入目标模型', async () => {
    const wrapper = await mountPanel()
    mocks.api.fetchConfig.mockRejectedValueOnce({
      response: { data: { detail: '目标模型不存在' } },
    })

    await changeModel(wrapper, MODEL_B)
    expect(wrapper.text()).toContain('加载分析配置失败')
    expect(wrapper.text()).toContain('目标模型不存在')

    await buttonIn(wrapper, '重试').trigger('click')
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(scopeSelect(wrapper).props('modelValue')).toBe(MODEL_B)
    expect(scopeText(wrapper)).toContain('当前生效模型：qwen3-vl:8b')
    expect(wrapper.findComponent(SettingsParamsTab).exists()).toBe(true)
  })
})

describe('SettingsPanel · 外部切换生效模型', () => {
  it('ModelManageView 传入的 activeModel 变化时只刷新总览标记，不切编辑对象、不清草稿', async () => {
    const wrapper = await mountPanel({ activeModel: MODEL_A })
    mocks.api.fetchModelConfigOverview.mockClear()
    const movedOverview = makeOverview({
      models: MODELS.map((m) => ({
        ...m,
        is_active: m.name === MODEL_B,
        overrides: { ...m.overrides },
        config_fields: [...m.config_fields],
      })),
    })
    mocks.api.fetchModelConfigOverview.mockResolvedValueOnce(movedOverview)

    await wrapper.setProps({ activeModel: MODEL_B })
    await flushPromises()
    await wrapper.vm.$nextTick()

    expect(mocks.api.fetchModelConfigOverview).toHaveBeenCalledTimes(1)
    expect(scopeText(wrapper)).toContain(`当前生效模型：${MODEL_B}`)
    expect(scopeSelect(wrapper).props('modelValue')).toBe(MODEL_A)
    expect(mocks.api.fetchConfig).toHaveBeenCalledTimes(1)
  })
})
