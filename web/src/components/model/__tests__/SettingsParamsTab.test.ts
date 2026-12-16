/**
 * 参数与采样子页（SettingsParamsTab）测试：
 * - 每项展示全局默认与「覆盖」标记；行内「恢复默认」；
 * - dirty 上报、撤销修改、保存单请求 PUT 体（全部 7 项 + model）；
 * - 清除本模型参数覆盖需确认（取消不调用）、成功后回退默认；错误中文提示；空态。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ArcoVue, { Modal } from '@arco-design/web-vue'
import type { AiConfigData, AiConfigValues } from '@/composables/useAiSettingsApi'

const mocks = vi.hoisted(() => ({
  api: {
    saveConfig: vi.fn(),
    clearModelConfig: vi.fn(),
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

import SettingsParamsTab from '../SettingsParamsTab.vue'

const MODEL = 'qwen3-vl:8b'

const DEFAULTS: AiConfigValues = {
  timeout: 300,
  temperature: 0.7,
  top_p: 0.9,
  top_k: 40,
  num_predict: 4096,
  num_ctx: 16384,
  think: false,
}

function makeConfig(over: Partial<AiConfigData> = {}): AiConfigData {
  return {
    active_model: MODEL,
    model: MODEL,
    ollama_base_url: 'http://127.0.0.1:11434',
    defaults: { ...DEFAULTS },
    values: { ...DEFAULTS, timeout: 180, num_predict: 2048 },
    overrides: { timeout: 180, num_predict: 2048 },
    ...over,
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

/** 拦截 Modal.confirm，返回捕获到的选项（不打开真实弹窗） */
function captureConfirm() {
  let captured: ConfirmOptions | null = null
  vi.spyOn(Modal, 'confirm').mockImplementation(((options: ConfirmOptions) => {
    captured = options
    return {} as never
  }) as never)
  return () => captured
}

function mountTab(config: AiConfigData | null = makeConfig(), extra: { saving?: boolean } = {}) {
  return mount(SettingsParamsTab, {
    props: { config, ...extra },
    global: { plugins: [ArcoVue] },
  })
}

function field(wrapper: VueWrapper, key: string) {
  const hit = wrapper.find(`[data-field="${key}"]`)
  if (!hit.exists()) throw new Error(`找不到参数字段 ${key}`)
  return hit
}

function buttonIn(wrapper: VueWrapper, text: string) {
  const hit = wrapper.findAll('button').find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

function fieldButton(wrapper: VueWrapper, key: string, text: string) {
  const hit = field(wrapper, key)
    .findAll('button')
    .find((b) => b.text().trim() === text)
  if (!hit) throw new Error(`字段 ${key} 找不到按钮「${text}」`)
  return hit
}

function formOf(wrapper: VueWrapper): AiConfigValues {
  return (wrapper.vm as unknown as { form: AiConfigValues }).form
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.api.saveConfig.mockReset()
  mocks.api.clearModelConfig.mockReset()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SettingsParamsTab · 默认值与覆盖展示', () => {
  it('展示全部 7 项、全局默认与覆盖标记（仅偏离默认的项显示覆盖）', () => {
    const wrapper = mountTab()

    const timeout = field(wrapper, 'timeout')
    expect(timeout.text()).toContain('全局默认：300 秒')
    expect(timeout.findAll('.arco-tag').map((t) => t.text())).toContain('覆盖')

    const temperature = field(wrapper, 'temperature')
    expect(temperature.text()).toContain('全局默认：0.7')
    expect(temperature.findAll('.arco-tag').map((t) => t.text())).not.toContain('覆盖')

    const numPredict = field(wrapper, 'num_predict')
    expect(numPredict.text()).toContain('全局默认：4096')
    expect(numPredict.findAll('.arco-tag').map((t) => t.text())).toContain('覆盖')

    const think = field(wrapper, 'think')
    expect(think.text()).toContain('全局默认：关闭')
    expect(think.findAll('.arco-tag').map((t) => t.text())).not.toContain('覆盖')

    // 生效时机与自动放大说明（按代码实际）
    const text = wrapper.text()
    expect(text).toContain('下一次 AI 分析任务')
    expect(text).toContain('思考模式下会自动放大到至少 8192')
    expect(text).toContain('遇上下文窗口错误或输出截断会自动加倍重试')
    // 没有遗留覆盖键时不出现清理提示
    expect(text).not.toContain('遗留覆盖键')
    // 无置信度阈值滑杆
    expect(text).not.toContain('置信度')
  })

  it('遗留覆盖键（等于全局默认）不显示为覆盖，但给出清理提示且可清除', () => {
    const wrapper = mountTab(
      makeConfig({
        values: { ...DEFAULTS, timeout: 180, num_predict: 2048 },
        overrides: {
          timeout: 180,
          num_predict: 2048,
          temperature: 0.7,
          top_p: 0.9,
          top_k: 40,
          think: false,
        },
      }),
    )
    const text = wrapper.text()
    expect(text).toContain('遗留覆盖键')
    expect(text).toContain('保存参数或清除覆盖后会自动清理')
    // 与默认相等的 temperature / top_p / top_k / think 不算覆盖
    for (const key of ['temperature', 'top_p', 'top_k', 'think']) {
      expect(
        field(wrapper, key)
          .findAll('.arco-tag')
          .map((t) => t.text()),
      ).not.toContain('覆盖')
    }
    // 真正偏离默认的 timeout / num_predict 仍显示覆盖
    expect(
      field(wrapper, 'timeout')
        .findAll('.arco-tag')
        .map((t) => t.text()),
    ).toContain('覆盖')
    expect(
      field(wrapper, 'num_predict')
        .findAll('.arco-tag')
        .map((t) => t.text()),
    ).toContain('覆盖')
    // 原始覆盖非空（含遗留键）：清除按钮可用
    expect(buttonIn(wrapper, '清除本模型参数覆盖').attributes('disabled')).toBeUndefined()
  })

  it('空态：未加载到配置时展示提示且不渲染表单', () => {
    const wrapper = mountTab(null)
    expect(wrapper.text()).toContain('暂无可编辑的模型配置')
    expect(wrapper.findAll('button')).toHaveLength(0)
    expect(wrapper.emitted('dirty-change')).toBeUndefined()
  })

  it('父级 saving 为 true 时禁用保存/清除按钮', () => {
    const wrapper = mountTab(makeConfig(), { saving: true })
    for (const label of ['保存参数', '撤销修改', '清除本模型参数覆盖']) {
      expect(buttonIn(wrapper, label).attributes('disabled')).toBeDefined()
    }
  })
})

describe('SettingsParamsTab · 恢复默认 / 撤销 / dirty', () => {
  it('行内恢复默认：字段回到全局默认、覆盖标记消失、dirty 按字段上报', async () => {
    const wrapper = mountTab()
    expect(field(wrapper, 'timeout').text()).toContain('覆盖')

    await fieldButton(wrapper, 'timeout', '恢复默认').trigger('click')
    await wrapper.vm.$nextTick()

    expect(formOf(wrapper).timeout).toBe(300)
    // num_predict 仍是覆盖，所以只上报 timeout 1 项
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])
    expect(
      field(wrapper, 'timeout')
        .findAll('.arco-tag')
        .map((t) => t.text()),
    ).not.toContain('覆盖')
    expect(mocks.message.info).toHaveBeenCalledWith(
      '已将「分析超时」恢复为全局默认值，点击「保存参数」后生效',
    )
  })

  it('思考模式切换后显示覆盖并可行内恢复默认', async () => {
    const wrapper = mountTab()
    formOf(wrapper).think = true
    await wrapper.vm.$nextTick()
    expect(
      field(wrapper, 'think')
        .findAll('.arco-tag')
        .map((t) => t.text()),
    ).toContain('覆盖')
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])

    await fieldButton(wrapper, 'think', '恢复默认').trigger('click')
    await wrapper.vm.$nextTick()
    expect(formOf(wrapper).think).toBe(false)
    expect(
      field(wrapper, 'think')
        .findAll('.arco-tag')
        .map((t) => t.text()),
    ).not.toContain('覆盖')
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
  })

  it('撤销修改：回到上次保存基线并清零 dirty', async () => {
    const wrapper = mountTab()
    formOf(wrapper).timeout = 200
    formOf(wrapper).think = true
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([2])

    await buttonIn(wrapper, '撤销修改').trigger('click')
    await wrapper.vm.$nextTick()

    expect(formOf(wrapper).timeout).toBe(180)
    expect(formOf(wrapper).think).toBe(false)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
    expect(mocks.message.info).toHaveBeenCalledWith('已撤销未保存的修改')
  })
})

describe('SettingsParamsTab · 保存参数', () => {
  it('单次 PUT 保存全部 7 项 + model；提交与默认相等的值由后端剔除覆盖；成功后清 dirty 并 emit saved', async () => {
    const wrapper = mountTab()
    mocks.api.saveConfig.mockResolvedValue({
      message: '模型参数已保存',
      model: MODEL,
      values: { ...DEFAULTS, num_predict: 2048 },
      overrides: { num_predict: 2048 },
      defaults: DEFAULTS,
    })

    // 恢复 timeout 为默认（300），再改 temperature
    await fieldButton(wrapper, 'timeout', '恢复默认').trigger('click')
    formOf(wrapper).temperature = 0.5
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([2])

    await buttonIn(wrapper, '保存参数').trigger('click')
    await flushPromises()

    expect(mocks.api.saveConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.saveConfig).toHaveBeenCalledWith({
      model: MODEL,
      timeout: 300,
      temperature: 0.5,
      top_p: 0.9,
      top_k: 40,
      num_predict: 2048,
      num_ctx: 16384,
      think: false,
    })
    expect(mocks.api.clearModelConfig).not.toHaveBeenCalled()
    expect(mocks.message.success).toHaveBeenCalledWith(
      `参数已保存（模型 ${MODEL}），将在下一次 AI 分析任务中生效`,
    )
    expect(wrapper.emitted('saved')).toHaveLength(1)
    // 保存响应/默认值回写后 dirty 清零
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
    expect(formOf(wrapper).timeout).toBe(300)
  })

  it('无修改时保存不会发请求（但不误报失败）', async () => {
    const wrapper = mountTab()
    // 所有字段均与基线一致：直接调用保存按钮（初始 disabled）
    expect(buttonIn(wrapper, '保存参数').attributes('disabled')).toBeDefined()
    expect(mocks.api.saveConfig).not.toHaveBeenCalled()
  })

  it('保存失败：中文错误提示、保留 dirty、不 emit saved', async () => {
    const wrapper = mountTab()
    formOf(wrapper).timeout = 220
    await wrapper.vm.$nextTick()
    mocks.api.saveConfig.mockRejectedValue({
      response: { data: { detail: '未知模型：qwen3-vl:8b' } },
    })

    await buttonIn(wrapper, '保存参数').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('未知模型：qwen3-vl:8b')
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])
  })
})

describe('SettingsParamsTab · 清除本模型参数覆盖', () => {
  it('先确认后 DELETE；取消不调用；成功后回退默认并 emit saved', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountTab()
    // 先制造一项未保存修改：清除覆盖会丢弃它并清零 dirty
    formOf(wrapper).temperature = 0.4
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([1])
    mocks.api.clearModelConfig.mockResolvedValue({
      message: `已清除模型 '${MODEL}' 的参数覆盖，恢复全局默认值`,
      model: MODEL,
      values: { ...DEFAULTS },
      overrides: {},
    })

    // 第一次点击：确认框出现，取消不调用后端
    await buttonIn(wrapper, '清除本模型参数覆盖').trigger('click')
    expect(getConfirm()?.title).toBe('清除本模型参数覆盖')
    expect(getConfirm()?.content).toContain(MODEL)
    expect(getConfirm()?.content).toContain('Prompt 不受影响')
    expect(getConfirm()?.content).toContain('未保存的参数修改也会被丢弃')
    expect(mocks.api.clearModelConfig).not.toHaveBeenCalled()

    // 第二次点击并确认
    await buttonIn(wrapper, '清除本模型参数覆盖').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.api.clearModelConfig).toHaveBeenCalledTimes(1)
    expect(mocks.api.clearModelConfig).toHaveBeenCalledWith(MODEL)
    expect(mocks.message.success).toHaveBeenCalledWith(
      `已清除模型 '${MODEL}' 的参数覆盖，恢复全局默认值`,
    )
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('dirty-change')?.at(-1)).toEqual([0])
    expect(formOf(wrapper).timeout).toBe(300)
    expect(formOf(wrapper).num_predict).toBe(4096)

    // 父级刷新后覆盖为空：清除按钮禁用
    await wrapper.setProps({ config: makeConfig({ values: { ...DEFAULTS }, overrides: {} }) })
    expect(buttonIn(wrapper, '清除本模型参数覆盖').attributes('disabled')).toBeDefined()
  })

  it('清除失败：中文错误提示、保留原表单与 dirty', async () => {
    const getConfirm = captureConfirm()
    const wrapper = mountTab()
    formOf(wrapper).temperature = 0.4
    await wrapper.vm.$nextTick()
    mocks.api.clearModelConfig.mockRejectedValue({
      response: { data: { detail: '服务暂时不可用' } },
    })

    await buttonIn(wrapper, '清除本模型参数覆盖').trigger('click')
    await getConfirm()?.onOk?.()
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('服务暂时不可用')
    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(formOf(wrapper).temperature).toBe(0.4)
  })
})
