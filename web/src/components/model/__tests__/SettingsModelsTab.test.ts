/**
 * 模型配置子页（SettingsModelsTab）测试：
 * - 只读全局默认（7 项 + .env 说明）、Ollama 未连接提示；
 * - 全部可用模型总览（激活/未安装标记、参数覆盖 tags 或继承默认、Prompt 状态、空态）；
 * - 行内编辑 emit、清除参数/Prompt 覆盖确认（取消不调用、成功 emit changed、失败中文提示）；
 * - 跨模型复制：下拉选项（目标不含源、未安装标注）、源无覆盖校验、覆盖确认、结果提示与刷新事件。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type DOMWrapper, type VueWrapper } from '@vue/test-utils'
import ArcoVue, { Modal } from '@arco-design/web-vue'
import type {
  AiConfigValues,
  ModelConfigOverview,
  ModelConfigOverviewItem,
} from '@/composables/useAiSettingsApi'

const mocks = vi.hoisted(() => ({
  api: {
    clearModelConfig: vi.fn(),
    resetPrompt: vi.fn(),
    copyModelConfig: vi.fn(),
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

import SettingsModelsTab from '../SettingsModelsTab.vue'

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
    name: 'qwen3-vl:8b',
    is_active: true,
    installed: true,
    has_config: true,
    config_fields: ['timeout', 'num_predict'],
    overrides: { timeout: 180, num_predict: 2048 },
    has_prompt: true,
    prompt_length: 4836,
  },
  {
    name: 'qwen3-vl:8b-thinking',
    is_active: false,
    installed: true,
    has_config: false,
    config_fields: [],
    overrides: {},
    has_prompt: false,
    prompt_length: 0,
  },
  {
    name: 'offline:latest',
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
  return { ollama_connected: true, defaults: { ...DEFAULTS }, models: MODELS, ...over }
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

async function mountTab(
  overview: ModelConfigOverview | null = makeOverview(),
  loading = false,
  hasUnsaved = false,
) {
  const wrapper = mount(SettingsModelsTab, {
    props: { overview, loading, hasUnsaved },
    global: { plugins: [ArcoVue] },
  })
  // 列通过 #columns 插槽注册，表体需要等一次渲染后才出现
  await wrapper.vm.$nextTick()
  return wrapper
}

function rowByModel(wrapper: VueWrapper, name: string): DOMWrapper<Element> {
  const row = wrapper.findAll('tbody tr').find((r) => r.text().includes(name))
  if (!row) throw new Error(`找不到模型行「${name}」`)
  return row
}

function rowButton(row: DOMWrapper<Element>, text: string) {
  const hit = row.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`行内找不到按钮「${text}」`)
  return hit
}

function buttonIn(wrapper: VueWrapper, text: string) {
  const hit = wrapper.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

function selects(wrapper: VueWrapper) {
  return wrapper.findAllComponents({ name: 'Select' })
}

async function selectSource(wrapper: VueWrapper, value: string) {
  selects(wrapper)[0].vm.$emit('change', value)
  await wrapper.vm.$nextTick()
}

async function selectDestination(wrapper: VueWrapper, value: string) {
  selects(wrapper)[1].vm.$emit('change', value)
  await wrapper.vm.$nextTick()
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.api.clearModelConfig.mockReset()
  mocks.api.resetPrompt.mockReset()
  mocks.api.copyModelConfig.mockReset()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SettingsModelsTab · 只读全局默认与模型总览', () => {
  it('展示全部全局默认字段（来自 .env、第一批只读）', async () => {
    const wrapper = await mountTab()
    const text = wrapper.text()
    expect(text).toContain('来自 .env')
    expect(text).toContain('第一批只读')
    expect(text).toContain('分析超时（timeout）')
    expect(text).toContain('300 秒')
    expect(text).toContain('Temperature')
    expect(text).toContain('0.7')
    expect(text).toContain('Top P')
    expect(text).toContain('0.9')
    expect(text).toContain('Top K')
    expect(text).toContain('40')
    expect(text).toContain('Max Tokens（num_predict）')
    expect(text).toContain('4096')
    expect(text).toContain('上下文窗口（num_ctx）')
    expect(text).toContain('16384')
    expect(text).toContain('思考模式（think）')
    expect(text).toContain('关闭')
  })

  it('Ollama 未连接时给出提示，但默认值与模型列表仍展示', async () => {
    const wrapper = await mountTab(makeOverview({ ollama_connected: false }))
    expect(wrapper.text()).toContain('Ollama')
    expect(wrapper.text()).toContain('当前未连接')
    expect(wrapper.text()).toContain('300 秒')
    expect(wrapper.text()).toContain('qwen3-vl:8b')
  })

  it('总览列出全部可用模型（含无覆盖模型）：激活/未安装标记、参数覆盖、Prompt 状态，无时间列', async () => {
    const wrapper = await mountTab()

    const active = rowByModel(wrapper, 'qwen3-vl:8b')
    expect(active.text()).toContain('当前生效')
    expect(active.text()).not.toContain('未安装')
    expect(active.text()).toContain('timeout=180')
    expect(active.text()).toContain('num_predict=2048')
    expect(active.text()).toContain('自定义')
    expect(active.text()).toContain('4836 字符')

    const plain = rowByModel(wrapper, 'qwen3-vl:8b-thinking')
    expect(plain.text()).not.toContain('当前生效')
    expect(plain.text()).not.toContain('未安装')
    // 参数覆盖与 Prompt 两列均为「继承默认」
    expect(plain.text().match(/继承默认/g)?.length).toBeGreaterThanOrEqual(2)

    const offline = rowByModel(wrapper, 'offline:latest')
    expect(offline.text()).toContain('未安装')
    expect(offline.text()).not.toContain('当前生效')
    expect(offline.text()).toContain('temperature=0.5')
    expect(offline.text()).toContain('继承默认')

    // 表头：模型/参数覆盖/Prompt/操作；无「时间」列
    const header = wrapper.find('thead').text()
    expect(header).toContain('模型')
    expect(header).toContain('参数覆盖')
    expect(header).toContain('Prompt')
    expect(header).toContain('操作')
    expect(header).not.toContain('时间')
  })

  it('空态：overview 为 null 或模型列表为空时提示', async () => {
    const empty = await mountTab(null)
    expect(empty.text()).toContain('暂无全局默认数据')
    expect(empty.text()).toContain('暂无可用模型')

    const noModels = await mountTab(makeOverview({ models: [] }))
    expect(noModels.text()).toContain('共 0 个可用模型')
    expect(noModels.text()).toContain('暂无可用模型')
    // 无模型时复制按钮禁用
    expect(buttonIn(noModels, '复制配置').attributes('disabled')).toBeDefined()
  })

  it('遗留覆盖键（等于全局默认）不显示为覆盖；仅有遗留键时提示含遗留键且仍可清除', async () => {
    const legacyModels: ModelConfigOverviewItem[] = [
      {
        ...MODELS[0],
        name: 'legacy-model',
        is_active: false,
        installed: true,
        has_config: true,
        config_fields: ['timeout', 'temperature', 'top_p'],
        overrides: { timeout: 180, temperature: 0.7, top_p: 0.9 },
        has_prompt: false,
        prompt_length: 0,
      },
      {
        ...MODELS[0],
        name: 'legacy-only',
        is_active: false,
        installed: true,
        has_config: true,
        config_fields: ['temperature'],
        overrides: { temperature: 0.7 },
        has_prompt: false,
        prompt_length: 0,
      },
    ]
    const wrapper = await mountTab(makeOverview({ models: legacyModels }))

    const row = rowByModel(wrapper, 'legacy-model')
    expect(row.text()).toContain('timeout=180')
    expect(row.text()).not.toContain('temperature=0.7')
    expect(row.text()).not.toContain('top_p=0.9')

    const onlyLegacy = rowByModel(wrapper, 'legacy-only')
    expect(onlyLegacy.text()).toContain('继承默认（含遗留键）')
    // 原始覆盖非空：仍允许清除遗留键
    expect(rowButton(onlyLegacy, '清除参数覆盖').attributes('disabled')).toBeUndefined()
  })
})

describe('SettingsModelsTab · 行内编辑与清除覆盖', () => {
  it('点击「编辑」emit edit（由父级选中模型并切到参数页），不发请求', async () => {
    const wrapper = await mountTab()
    await rowButton(rowByModel(wrapper, 'qwen3-vl:8b-thinking'), '编辑').trigger('click')
    expect(wrapper.emitted('edit')?.[0]).toEqual(['qwen3-vl:8b-thinking'])
    expect(mocks.api.clearModelConfig).not.toHaveBeenCalled()
    expect(mocks.api.resetPrompt).not.toHaveBeenCalled()
  })

  it('清除参数覆盖：先确认（取消不调用），成功后提示并 emit changed(kind=config)', async () => {
    const getConfirm = captureConfirm()
    mocks.api.clearModelConfig.mockResolvedValue({
      message: "已清除模型 'qwen3-vl:8b' 的参数覆盖，恢复全局默认值",
      model: 'qwen3-vl:8b',
      values: DEFAULTS,
      overrides: {},
    })
    const wrapper = await mountTab()

    // 无参数覆盖的模型按钮禁用
    expect(
      rowButton(rowByModel(wrapper, 'qwen3-vl:8b-thinking'), '清除参数覆盖').attributes('disabled'),
    ).toBeDefined()
    // 未安装但有覆盖的模型可清除
    expect(
      rowButton(rowByModel(wrapper, 'offline:latest'), '清除参数覆盖').attributes('disabled'),
    ).toBeUndefined()

    const active = rowByModel(wrapper, 'qwen3-vl:8b')
    await rowButton(active, '清除参数覆盖').trigger('click')
    expect(getConfirm()?.title).toBe('清除参数覆盖')
    expect(getConfirm()?.content).toContain('qwen3-vl:8b')
    expect(getConfirm()?.content).toContain('不影响该模型的 Prompt')
    expect(mocks.api.clearModelConfig).not.toHaveBeenCalled()

    await rowButton(rowByModel(wrapper, 'qwen3-vl:8b'), '清除参数覆盖').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.clearModelConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.clearModelConfig).toHaveBeenCalledWith('qwen3-vl:8b')
    expect(mocks.api.resetPrompt).not.toHaveBeenCalled()
    expect(mocks.message.success).toHaveBeenCalledWith(
      "已清除模型 'qwen3-vl:8b' 的参数覆盖，恢复全局默认值",
    )
    expect(wrapper.emitted('changed')?.[0]).toEqual([{ model: 'qwen3-vl:8b', kind: 'config' }])
  })

  it('清除参数覆盖失败：中文错误提示且不 emit changed', async () => {
    const getConfirm = captureConfirm()
    mocks.api.clearModelConfig.mockRejectedValue({
      response: { data: { detail: '未知模型：qwen3-vl:8b' } },
    })
    const wrapper = await mountTab()

    await rowButton(rowByModel(wrapper, 'qwen3-vl:8b'), '清除参数覆盖').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('未知模型：qwen3-vl:8b')
    expect(wrapper.emitted('changed')).toBeUndefined()
  })

  it('解除提示词绑定：先确认，成功后提示并 emit changed(kind=prompt)', async () => {
    const getConfirm = captureConfirm()
    mocks.api.resetPrompt.mockResolvedValue({
      message: "已恢复模型 'qwen3-vl:8b' 使用系统默认提示词",
      model: 'qwen3-vl:8b',
      prompt: '默认 Prompt',
      is_custom: false,
      prompt_version: 'deadbeef',
    })
    const wrapper = await mountTab()

    // 无自定义 Prompt 的模型按钮禁用
    expect(
      rowButton(rowByModel(wrapper, 'qwen3-vl:8b-thinking'), '解除提示词绑定').attributes(
        'disabled',
      ),
    ).toBeDefined()
    expect(
      rowButton(rowByModel(wrapper, 'offline:latest'), '解除提示词绑定').attributes('disabled'),
    ).toBeDefined()

    await rowButton(rowByModel(wrapper, 'qwen3-vl:8b'), '解除提示词绑定').trigger('click')
    expect(getConfirm()?.title).toBe('解除提示词绑定')
    expect(getConfirm()?.content).toContain('命名提示词')
    expect(getConfirm()?.content).toContain('系统默认 Prompt')
    expect(mocks.api.resetPrompt).not.toHaveBeenCalled()

    await rowButton(rowByModel(wrapper, 'qwen3-vl:8b'), '解除提示词绑定').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.resetPrompt).toHaveBeenCalledTimes(1)
    expect(mocks.api.resetPrompt).toHaveBeenCalledWith('qwen3-vl:8b')
    expect(mocks.api.clearModelConfig).not.toHaveBeenCalled()
    expect(mocks.message.success).toHaveBeenCalledWith(
      expect.stringContaining("已恢复模型 'qwen3-vl:8b' 使用系统默认提示词"),
    )
    expect(wrapper.emitted('changed')?.[0]).toEqual([{ model: 'qwen3-vl:8b', kind: 'prompt' }])
  })
})

describe('SettingsModelsTab · 跨模型复制', () => {
  it('源/目标下拉：目标不含源、未安装有标注；源无覆盖时提示并禁用复制', async () => {
    const wrapper = await mountTab()
    const [sourceSelect, destSelect] = selects(wrapper)

    // 源：全部模型；标注当前生效/未安装
    const sourceOptions = sourceSelect.props('options') as { label: string; value: string }[]
    expect(sourceOptions.map((o) => o.value)).toEqual([
      'qwen3-vl:8b',
      'qwen3-vl:8b-thinking',
      'offline:latest',
    ])
    expect(sourceOptions.find((o) => o.value === 'qwen3-vl:8b')?.label).toContain('当前生效')
    expect(sourceOptions.find((o) => o.value === 'offline:latest')?.label).toContain('未安装')

    // 未选源时目标禁用，复制按钮禁用
    expect(destSelect.props('disabled')).toBe(true)
    expect(buttonIn(wrapper, '复制配置').attributes('disabled')).toBeDefined()

    // 选有覆盖的源：目标不含源
    await selectSource(wrapper, 'qwen3-vl:8b')
    const destOptions = selects(wrapper)[1].props('options') as {
      label: string
      value: string
    }[]
    expect(destOptions.map((o) => o.value)).toEqual(['qwen3-vl:8b-thinking', 'offline:latest'])
    expect(destOptions.find((o) => o.value === 'offline:latest')?.label).toContain('未安装')
    expect(selects(wrapper)[1].props('disabled')).toBe(false)

    // 选目标后可复制
    await selectDestination(wrapper, 'qwen3-vl:8b-thinking')
    expect(buttonIn(wrapper, '复制配置').attributes('disabled')).toBeUndefined()

    // 源改成无任何覆盖的模型：目标被清空、提示无法复制、按钮禁用
    await selectSource(wrapper, 'qwen3-vl:8b-thinking')
    await wrapper.vm.$nextTick()
    expect(wrapper.text()).toContain('没有参数或 Prompt 覆盖，无法复制')
    expect(buttonIn(wrapper, '复制配置').attributes('disabled')).toBeDefined()
    // 源变成 thinking 后，目标若与其相同应被清空
    const vm = wrapper.vm as unknown as { copySource: string; copyDestination: string }
    expect(vm.copySource).toBe('qwen3-vl:8b-thinking')
    expect(vm.copyDestination).toBe('')
  })

  it('复制成功（参数与 Prompt 均复制）：先确认覆盖目标，成功后提示 copied_* 并 emit changed(kind=copy)', async () => {
    const getConfirm = captureConfirm()
    mocks.api.copyModelConfig.mockResolvedValue({
      message: "已将 'qwen3-vl:8b' 的参数覆盖、Prompt 复制到 'qwen3-vl:8b-thinking'",
      source: 'qwen3-vl:8b',
      destination: 'qwen3-vl:8b-thinking',
      copied_config: true,
      copied_prompt: true,
    })
    const wrapper = await mountTab()
    await selectSource(wrapper, 'qwen3-vl:8b')
    await selectDestination(wrapper, 'qwen3-vl:8b-thinking')

    await buttonIn(wrapper, '复制配置').trigger('click')
    expect(getConfirm()?.title).toBe('确认复制模型配置')
    expect(getConfirm()?.content).toContain('qwen3-vl:8b')
    expect(getConfirm()?.content).toContain('qwen3-vl:8b-thinking')
    expect(getConfirm()?.content).toContain('共享绑定同一提示词模板')
    expect(getConfirm()?.content).toContain('不是独立副本')
    expect(mocks.api.copyModelConfig).not.toHaveBeenCalled()

    await buttonIn(wrapper, '复制配置').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.copyModelConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.copyModelConfig).toHaveBeenCalledWith('qwen3-vl:8b', 'qwen3-vl:8b-thinking')
    const successText = String(mocks.message.success.mock.calls[0]?.[0] ?? '')
    expect(successText).toContain('参数覆盖：已复制')
    expect(successText).toContain('Prompt：已共享同一模板')
    expect(wrapper.emitted('changed')?.[0]).toEqual([
      { model: 'qwen3-vl:8b-thinking', kind: 'copy' },
    ])
  })

  it('仅参数覆盖可复制时提示 Prompt 未复制（copied_prompt=false）', async () => {
    const getConfirm = captureConfirm()
    mocks.api.copyModelConfig.mockResolvedValue({
      message: "已将 'offline:latest' 的参数覆盖复制到 'qwen3-vl:8b-thinking'",
      source: 'offline:latest',
      destination: 'qwen3-vl:8b-thinking',
      copied_config: true,
      copied_prompt: false,
    })
    const wrapper = await mountTab()
    await selectSource(wrapper, 'offline:latest')
    await selectDestination(wrapper, 'qwen3-vl:8b-thinking')

    await buttonIn(wrapper, '复制配置').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    const successText = String(mocks.message.success.mock.calls[0]?.[0] ?? '')
    expect(successText).toContain('参数覆盖：已复制')
    expect(successText).toContain('Prompt：无（未复制）')
    expect(wrapper.emitted('changed')?.[0]).toEqual([
      { model: 'qwen3-vl:8b-thinking', kind: 'copy' },
    ])
  })

  it('复制失败：中文错误提示、不 emit changed、loading 复位', async () => {
    const getConfirm = captureConfirm()
    mocks.api.copyModelConfig.mockRejectedValue({
      response: { data: { detail: "源模型 'x' 没有可复制的参数或 Prompt 覆盖" } },
    })
    const wrapper = await mountTab()
    await selectSource(wrapper, 'qwen3-vl:8b')
    await selectDestination(wrapper, 'qwen3-vl:8b-thinking')

    await buttonIn(wrapper, '复制配置').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith("源模型 'x' 没有可复制的参数或 Prompt 覆盖")
    expect(wrapper.emitted('changed')).toBeUndefined()
    // 失败后按钮恢复可点（非 loading 禁用）
    expect(buttonIn(wrapper, '复制配置').attributes('disabled')).toBeUndefined()
  })

  it('有未保存修改时：给出提示并在确认文案中警告草稿会丢失', async () => {
    const getConfirm = captureConfirm()
    const wrapper = await mountTab(makeOverview(), false, true)
    expect(wrapper.text()).toContain('当前有未保存的参数或 Prompt 修改')
    // 行内清除仍可进入确认，但确认文案明确警告未保存修改会丢失
    await rowButton(rowByModel(wrapper, 'qwen3-vl:8b'), '清除参数覆盖').trigger('click')
    expect(getConfirm()?.content).toContain('当前有未保存的参数/Prompt 修改')
    expect(getConfirm()?.content).toContain('这些未保存修改将丢失')
    expect(mocks.api.clearModelConfig).not.toHaveBeenCalled()
    // 复制同样可在确认后继续，确认文案带警告
    await selectSource(wrapper, 'qwen3-vl:8b')
    await selectDestination(wrapper, 'qwen3-vl:8b-thinking')
    expect(buttonIn(wrapper, '复制配置').attributes('disabled')).toBeUndefined()
    await buttonIn(wrapper, '复制配置').trigger('click')
    expect(getConfirm()?.content).toContain('这些未保存修改将丢失')
    expect(mocks.api.copyModelConfig).not.toHaveBeenCalled()
  })
})
