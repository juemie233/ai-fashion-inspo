/**
 * 人物管理页「AI 简介模板（全局）」入口回归。
 *
 * 入口在页头（优先评分 / 人脸库扫描附近），点击打开 PersonBioPromptModal；
 * 模板为全局共用，博主与职业模特两个 Tab 都应可见、可打开。
 * 弹窗自身的加载 / 保存 / 恢复默认逻辑由 PersonBioPromptModal.test.ts 覆盖。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  query: { kind: 'blogger' } as Record<string, unknown>,
  push: vi.fn(),
  replace: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.query }),
  useRouter: () => ({ push: mocks.push, replace: mocks.replace }),
}))

vi.mock('@/components/person/PersonListSection.vue', () => ({
  default: { name: 'PersonListSection', template: '<div class="person-list-stub" />' },
}))

import PersonView from '../PersonView.vue'

/** 模板弹窗替身：只观察 visible 与关闭回写，避免真实弹窗打开时发请求 */
const BioPromptModalStub = defineComponent({
  name: 'PersonBioPromptModal',
  props: { visible: { type: Boolean, default: false } },
  emits: ['update:visible', 'saved'],
  render() {
    return h('div', { class: 'bio-prompt-modal-stub', 'data-visible': String(this.visible) })
  },
})

function mountView() {
  return mount(PersonView, {
    global: {
      plugins: [ArcoVue],
      stubs: { PersonBioPromptModal: BioPromptModalStub },
    },
  })
}

type ViewWrapper = ReturnType<typeof mountView>

function headerButton(wrapper: ViewWrapper, text: string) {
  return wrapper.findAll('button').find((b) => b.text().includes(text))
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.query = { kind: 'blogger' }
})

describe('PersonView AI 简介模板入口', () => {
  it('页头显示「AI 简介模板（全局）」按钮（与优先评分 / 人脸库扫描并列）', async () => {
    const wrapper = mountView()
    await wrapper.vm.$nextTick()

    const entry = headerButton(wrapper, 'AI 简介模板')
    expect(entry, '页头应有 AI 简介模板入口').toBeTruthy()
    // 文案明确是全局模板，避免用户误以为是某个博主/模特的专属模板
    expect(entry!.text()).toContain('全局')
    expect(entry!.attributes('title')).toContain('全局')
    expect(headerButton(wrapper, '优先评分')).toBeTruthy()
    expect(headerButton(wrapper, '人脸库扫描')).toBeTruthy()
  })

  it('点击入口打开模板弹窗，弹窗关闭后可再次打开', async () => {
    const wrapper = mountView()
    await wrapper.vm.$nextTick()

    const modal = wrapper.findComponent(BioPromptModalStub)
    expect(modal.exists()).toBe(true)
    expect(modal.props('visible')).toBe(false)

    await headerButton(wrapper, 'AI 简介模板')!.trigger('click')
    await nextTick()
    expect(modal.props('visible')).toBe(true)

    modal.vm.$emit('update:visible', false)
    await nextTick()
    expect(modal.props('visible')).toBe(false)

    await headerButton(wrapper, 'AI 简介模板')!.trigger('click')
    await nextTick()
    expect(modal.props('visible')).toBe(true)
  })

  it('职业模特 Tab 同样保留「AI 简介模板（全局）」入口（全局模板不分博主 / 模特）', async () => {
    mocks.query = { kind: 'model' }
    const wrapper = mountView()
    await wrapper.vm.$nextTick()

    const entry = headerButton(wrapper, 'AI 简介模板')
    expect(entry, '模特 Tab 也应有 AI 简介模板入口').toBeTruthy()
    expect(wrapper.text()).toContain('AI 简介模板（全局）')
    // 模特 Tab 仍不显示「优先评分」
    expect(wrapper.text()).not.toContain('优先评分')
  })
})
