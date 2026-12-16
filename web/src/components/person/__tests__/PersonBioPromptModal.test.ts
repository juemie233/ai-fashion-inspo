/**
 * PersonBioPromptModal（「AI 简介模板（全局）」弹窗）测试。
 *
 * 关注：打开才加载（页面挂载不发请求）、占位符说明、加载失败重试、非空校验、
 * 保存 / 撤销 / 恢复默认（确认 + is_default 禁用）、保存中禁止关闭与关闭后重新拉取。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  fetchPrompt: vi.fn(),
  updatePrompt: vi.fn(),
  resetPrompt: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock('@/api/personBioPrompt', () => ({
  fetchPersonBioPrompt: mocks.fetchPrompt,
  updatePersonBioPrompt: mocks.updatePrompt,
  resetPersonBioPrompt: mocks.resetPrompt,
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import PersonBioPromptModal from '../PersonBioPromptModal.vue'

const DEFAULT_TEMPLATE =
  '默认模板：请为{kind}{name}写简介，参考 {platform}/{ip_location}/{top_tags}/{category_summary}'
const CUSTOM_TEMPLATE = '自定义模板：为{name}写一段简介'

const CUSTOM_DATA = {
  prompt: CUSTOM_TEMPLATE,
  default: DEFAULT_TEMPLATE,
  length: CUSTOM_TEMPLATE.length,
  is_default: false,
}

const DEFAULT_DATA = {
  prompt: DEFAULT_TEMPLATE,
  default: DEFAULT_TEMPLATE,
  length: DEFAULT_TEMPLATE.length,
  is_default: true,
}

/** a-modal 会把内容 teleport 到 body，wrapper 读不到；用桩就地渲染并按 visible 显隐 */
const ModalStub = defineComponent({
  name: 'AModalStub',
  props: {
    visible: { type: Boolean, default: false },
    title: { type: String, default: '' },
    footer: { type: Boolean, default: true },
    closable: { type: Boolean, default: true },
    maskClosable: { type: Boolean, default: true },
  },
  emits: ['cancel'],
  render() {
    if (!this.visible) return null
    return h('div', { class: 'modal-stub' }, [
      h('div', { class: 'modal-title' }, this.title),
      this.$slots.default?.(),
    ])
  },
})

function mountModal(visible = true) {
  return mount(PersonBioPromptModal, {
    props: { visible },
    global: { plugins: [ArcoVue], stubs: { 'a-modal': ModalStub } },
    attachTo: document.body,
  })
}

type ModalWrapper = ReturnType<typeof mountModal>

function findButton(wrapper: ModalWrapper, text: string) {
  const hit = wrapper.findAll('button').find((b) => b.text().includes(text))
  expect(hit, `应存在按钮「${text}」`).toBeTruthy()
  return hit!
}

function textareaValue(wrapper: ModalWrapper): string {
  return (wrapper.find('textarea').element as HTMLTextAreaElement).value
}

/** 挂载并等待打开时的模板加载完成 */
async function mountLoaded(data = CUSTOM_DATA): Promise<ModalWrapper> {
  mocks.fetchPrompt.mockResolvedValueOnce(data)
  const wrapper = mountModal(true)
  await flushPromises()
  return wrapper
}

enableAutoUnmount(afterEach)

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
  mocks.fetchPrompt.mockReset()
  mocks.updatePrompt.mockReset()
  mocks.resetPrompt.mockReset()
  mocks.fetchPrompt.mockResolvedValue(CUSTOM_DATA)
  mocks.updatePrompt.mockResolvedValue({
    message: '人物简介 Prompt 已更新（10 字符）',
    length: 10,
  })
  mocks.resetPrompt.mockResolvedValue({
    message: '已恢复默认人物简介 Prompt',
    prompt: DEFAULT_TEMPLATE,
    length: DEFAULT_TEMPLATE.length,
  })
})

describe('PersonBioPromptModal 加载与展示', () => {
  it('未打开时不请求模板（人物管理页挂载不发额外请求）', async () => {
    const wrapper = mountModal(false)
    await flushPromises()

    expect(mocks.fetchPrompt).not.toHaveBeenCalled()
    expect(wrapper.find('textarea').exists()).toBe(false)
  })

  it('打开时加载模板，展示占位符说明、全局提示与当前保存内容', async () => {
    const wrapper = await mountLoaded()

    expect(mocks.fetchPrompt).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.modal-title').text()).toContain('AI 简介模板')
    const text = wrapper.text()
    for (const placeholder of [
      '{kind}',
      '{name}',
      '{platform}',
      '{ip_location}',
      '{top_tags}',
      '{category_summary}',
    ]) {
      expect(text).toContain(placeholder)
    }
    expect(text).toContain('全局')
    expect(text).toContain('当前为自定义模板')
    expect(text).toContain(`已保存 ${CUSTOM_TEMPLATE.length} 字符`)
    expect(textareaValue(wrapper)).toBe(CUSTOM_TEMPLATE)
  })

  it('加载失败显示中文错误，可点击重试恢复', async () => {
    mocks.fetchPrompt.mockReset()
    mocks.fetchPrompt.mockRejectedValueOnce({
      response: { data: { detail: '读取模板失败：文件损坏' } },
    })
    const wrapper = mountModal(true)
    await flushPromises()

    expect(wrapper.text()).toContain('读取模板失败：文件损坏')
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(findButton(wrapper, '保存模板').attributes('disabled')).toBeDefined()

    mocks.fetchPrompt.mockResolvedValueOnce(CUSTOM_DATA)
    await findButton(wrapper, '重试').trigger('click')
    await flushPromises()

    expect(mocks.fetchPrompt).toHaveBeenCalledTimes(2)
    expect(textareaValue(wrapper)).toBe(CUSTOM_TEMPLATE)
  })

  it('加载中禁用保存 / 撤销 / 恢复默认，加载完成后恢复', async () => {
    mocks.fetchPrompt.mockReset()
    let resolveFetch!: (v: unknown) => void
    mocks.fetchPrompt.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveFetch = resolve
      }),
    )
    const wrapper = mountModal(true)
    await nextTick()

    expect(findButton(wrapper, '保存模板').attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '撤销修改').attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '恢复默认').attributes('disabled')).toBeDefined()

    resolveFetch(CUSTOM_DATA)
    await flushPromises()
    expect(findButton(wrapper, '保存模板').attributes('disabled')).toBeUndefined()
  })
})

describe('PersonBioPromptModal 保存与撤销', () => {
  it('保存空模板被拦截：中文提示且不发请求', async () => {
    const wrapper = await mountLoaded()
    await wrapper.find('textarea').setValue('   \n ')

    await findButton(wrapper, '保存模板').trigger('click')
    await flushPromises()

    expect(mocks.updatePrompt).not.toHaveBeenCalled()
    expect(mocks.message.warning).toHaveBeenCalledWith('人物简介模板不能为空')
    expect(wrapper.emitted('update:visible')).toBeUndefined()
  })

  it('保存成功：去掉首尾空白后提交，提示、emit saved 并关闭弹窗', async () => {
    const wrapper = await mountLoaded()
    await wrapper.find('textarea').setValue('  新模板 {name}  ')

    await findButton(wrapper, '保存模板').trigger('click')
    await flushPromises()

    expect(mocks.updatePrompt).toHaveBeenCalledWith('新模板 {name}')
    expect(mocks.message.success).toHaveBeenCalledWith('人物简介 Prompt 已更新（10 字符）')
    expect(wrapper.emitted('saved')?.[0]?.[0]).toBe('新模板 {name}')
    expect(wrapper.emitted('update:visible')?.[0]?.[0]).toBe(false)
    expect(textareaValue(wrapper)).toBe('新模板 {name}')
  })

  it('保存失败：中文错误提示，弹窗不关闭且保留编辑内容', async () => {
    mocks.updatePrompt.mockRejectedValueOnce({
      response: { data: { detail: '写入 person_bio_prompt.json 失败' } },
    })
    const wrapper = await mountLoaded()
    await wrapper.find('textarea').setValue('新模板 {unknown}')

    await findButton(wrapper, '保存模板').trigger('click')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('写入 person_bio_prompt.json 失败')
    expect(wrapper.emitted('update:visible')).toBeUndefined()
    expect(textareaValue(wrapper)).toBe('新模板 {unknown}')
  })

  it('撤销修改：恢复为上次保存的模板并提示', async () => {
    const wrapper = await mountLoaded()
    await wrapper.find('textarea').setValue('临时改动')
    expect(findButton(wrapper, '撤销修改').attributes('disabled')).toBeUndefined()

    await findButton(wrapper, '撤销修改').trigger('click')
    await nextTick()

    expect(textareaValue(wrapper)).toBe(CUSTOM_TEMPLATE)
    expect(mocks.message.info).toHaveBeenCalledWith('已撤销修改，恢复为上次保存的模板')
    expect(findButton(wrapper, '撤销修改').attributes('disabled')).toBeDefined()
  })
})

describe('PersonBioPromptModal 恢复默认', () => {
  it('需在确认框中确认后才调用 DELETE；成功后更新为默认模板并禁用恢复', async () => {
    const wrapper = await mountLoaded()
    expect(findButton(wrapper, '恢复默认').attributes('disabled')).toBeUndefined()

    // 仅点击按钮不会立即重置，需确认
    await findButton(wrapper, '恢复默认').trigger('click')
    await nextTick()
    expect(mocks.resetPrompt).not.toHaveBeenCalled()

    const popconfirm = wrapper.findComponent({ name: 'Popconfirm' })
    expect(popconfirm.exists()).toBe(true)
    expect(popconfirm.props('content')).toContain('恢复默认')

    popconfirm.vm.$emit('ok')
    await flushPromises()

    expect(mocks.resetPrompt).toHaveBeenCalledTimes(1)
    expect(mocks.message.success).toHaveBeenCalledWith('已恢复默认人物简介 Prompt')
    expect(textareaValue(wrapper)).toBe(DEFAULT_TEMPLATE)
    expect(wrapper.emitted('saved')?.[0]?.[0]).toBe(DEFAULT_TEMPLATE)
    expect(findButton(wrapper, '恢复默认').attributes('disabled')).toBeDefined()
  })

  it('当前已是默认模板时「恢复默认」禁用，即使触发确认也不发请求', async () => {
    const wrapper = await mountLoaded(DEFAULT_DATA)

    expect(wrapper.text()).toContain('当前为默认模板')
    expect(findButton(wrapper, '恢复默认').attributes('disabled')).toBeDefined()

    const popconfirm = wrapper.findComponent({ name: 'Popconfirm' })
    popconfirm.vm.$emit('ok')
    await flushPromises()
    expect(mocks.resetPrompt).not.toHaveBeenCalled()
  })

  it('恢复默认失败：中文错误提示且保留当前自定义模板', async () => {
    mocks.resetPrompt.mockRejectedValueOnce({
      response: { data: { detail: '默认模板恢复失败' } },
    })
    const wrapper = await mountLoaded()
    wrapper.findComponent({ name: 'Popconfirm' }).vm.$emit('ok')
    await flushPromises()

    expect(mocks.message.error).toHaveBeenCalledWith('默认模板恢复失败')
    expect(textareaValue(wrapper)).toBe(CUSTOM_TEMPLATE)
    expect(wrapper.emitted('saved')).toBeUndefined()
  })
})

describe('PersonBioPromptModal 关闭与保存结果', () => {
  it('点击「关闭」仅关闭弹窗，不触发保存', async () => {
    const wrapper = await mountLoaded()

    await findButton(wrapper, '关闭').trigger('click')

    expect(wrapper.emitted('update:visible')?.[0]?.[0]).toBe(false)
    expect(mocks.updatePrompt).not.toHaveBeenCalled()
  })

  it('保存中禁止关闭；完成后 emit saved 与关闭，保存结果不丢', async () => {
    mocks.updatePrompt.mockReset()
    let resolveUpdate!: (v: unknown) => void
    mocks.updatePrompt.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveUpdate = resolve
      }),
    )
    const wrapper = await mountLoaded()
    await wrapper.find('textarea').setValue('新模板 {name}')

    await findButton(wrapper, '保存模板').trigger('click')
    await nextTick()

    // 保存中：关闭按钮禁用，模拟弹窗取消（X / ESC）也不得关闭
    expect(findButton(wrapper, '关闭').attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '保存模板').classes()).toContain('arco-btn-loading')
    wrapper.findComponent(ModalStub).vm.$emit('cancel')
    await nextTick()
    expect(wrapper.emitted('update:visible')).toBeUndefined()

    resolveUpdate({ message: '人物简介模板已保存', length: 10 })
    await flushPromises()

    expect(wrapper.emitted('saved')?.[0]?.[0]).toBe('新模板 {name}')
    expect(wrapper.emitted('update:visible')?.[0]?.[0]).toBe(false)
    expect(mocks.message.success).toHaveBeenCalledWith('人物简介模板已保存')
  })

  it('关闭后重新打开会重新拉取后端模板，保存结果不丢', async () => {
    const wrapper = await mountLoaded()
    await wrapper.find('textarea').setValue('已保存新模板')
    mocks.updatePrompt.mockResolvedValueOnce({ message: '人物简介模板已保存', length: 6 })
    await findButton(wrapper, '保存模板').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:visible')?.[0]?.[0]).toBe(false)

    // 模拟父组件关闭弹窗，再打开：应再次 GET 并展示后端已保存的新模板
    await wrapper.setProps({ visible: false })
    await nextTick()
    mocks.fetchPrompt.mockResolvedValueOnce({
      prompt: '已保存新模板',
      default: DEFAULT_TEMPLATE,
      length: 6,
      is_default: false,
    })
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(mocks.fetchPrompt).toHaveBeenCalledTimes(2)
    expect(textareaValue(wrapper)).toBe('已保存新模板')
  })
})
