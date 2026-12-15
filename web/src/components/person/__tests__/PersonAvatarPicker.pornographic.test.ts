/**
 * 人物头像选择弹窗（`PersonAvatarPicker`）的色情图片拦截：12-11 新增。
 *
 * 头像会出现在人物列表/详情等公开位置，色情图片不可设为头像：
 * - 网格里色情素材加 `is-pornographic` 类、显示「色情图片」遮罩与不可选 title；
 * - 点击色情素材不改变当前选择；提交按钮保持禁用；
 * - 已选中普通素材后误点色情素材，选中项不能被顶掉。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内聚 Arco 桩组件，按引用查找更稳 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { Message } from '@arco-design/web-vue'
import PersonAvatarPicker from '../PersonAvatarPicker.vue'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

const modalStub = defineComponent({
  name: 'AModal',
  props: { visible: { type: Boolean, default: false } },
  render() {
    return this.visible
      ? h('div', { class: 'modal' }, [this.$slots.default?.(), this.$slots.footer?.()])
      : null
  },
})
const tabsStub = defineComponent({
  name: 'ATabs',
  render() {
    return h('div', this.$slots.default?.())
  },
})
const tabPaneStub = defineComponent({
  name: 'ATabPane',
  render() {
    return h('div', { class: 'pane' }, this.$slots.default?.())
  },
})
const spaceStub = defineComponent({
  name: 'ASpace',
  render() {
    return h('div', this.$slots.default?.())
  },
})
const buttonStub = defineComponent({
  name: 'AButton',
  props: { disabled: { type: Boolean, default: false } },
  emits: ['click'],
  render() {
    return h(
      'button',
      { disabled: this.disabled, onClick: () => this.$emit('click') },
      this.$slots.default?.(),
    )
  },
})
const spinStub = defineComponent({
  name: 'ASpin',
  render() {
    return h('span', this.$slots.default?.())
  },
})
const gridStub = defineComponent({
  name: 'DensityImageGrid',
  render() {
    return h('div', { class: 'grid' }, this.$slots.default?.())
  },
})
const emptyStub = defineComponent({ name: 'AEmpty', render: () => h('div') })
const paginationStub = defineComponent({ name: 'APagination', render: () => h('div') })
const tagStub = defineComponent({
  name: 'ATag',
  render() {
    return h('span', this.$slots.default?.())
  },
})
const popStub = defineComponent({
  name: 'APopconfirm',
  render() {
    return h('span', this.$slots.default?.())
  },
})

function material(id: string, overrides: Record<string, unknown> = {}) {
  return {
    inspiration_id: id,
    file_path: `images/2026-09/${id}.webp`,
    thumbnail_path: `thumbnails/2026-09/${id}.jpg`,
    media_type: 'image',
    confidence: 1,
    created_at: '2026-09-15 01:41:19',
    is_pornographic: false,
    ...overrides,
  }
}

async function mountPicker(items: unknown[]) {
  mocks.get.mockResolvedValue({
    data: {
      person: { id: 7, name: '里香', platform: 'douyin' },
      items,
      total: items.length,
      page: 1,
      size: 24,
    },
  })
  const wrapper = mount(PersonAvatarPicker, {
    props: { visible: true, personId: 7, personName: '里香', hasAvatar: false },
    global: {
      stubs: {
        'a-modal': modalStub,
        'a-tabs': tabsStub,
        'a-tab-pane': tabPaneStub,
        'a-space': spaceStub,
        'a-button': buttonStub,
        'a-spin': spinStub,
        'a-empty': emptyStub,
        'a-pagination': paginationStub,
        'a-tag': tagStub,
        'a-popconfirm': popStub,
        DensityImageGrid: gridStub,
      },
    },
  })
  await flushPromises()
  return wrapper
}

describe('PersonAvatarPicker 色情图片不可设头像', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('色情素材加 is-pornographic 类、显示遮罩与不可选提示；普通素材不受影响', async () => {
    const wrapper = await mountPicker([
      material('normal'),
      material('porn', { is_pornographic: true }),
    ])

    const cells = wrapper.findAll('.avatar-pick-cell')
    expect(cells).toHaveLength(2)
    expect(cells[0].classes()).not.toContain('is-pornographic')
    expect(cells[0].find('.avatar-porn-flag').exists()).toBe(false)

    expect(cells[1].classes()).toContain('is-pornographic')
    expect(cells[1].find('.avatar-porn-flag').text()).toBe('色情图片')
    expect(cells[1].attributes('title')).toBe('色情图片不可设为头像')
  })

  it('点击色情素材不选中；提交按钮保持禁用、不发请求', async () => {
    const wrapper = await mountPicker([material('porn', { is_pornographic: true })])
    const cell = wrapper.find('.avatar-pick-cell')

    await cell.trigger('click')

    expect(cell.classes()).not.toContain('checked')
    const submit = wrapper.findAll('button').find((b) => b.text().includes('设为头像'))!
    expect(submit.attributes('disabled')).toBeDefined()
    await submit.trigger('click')
    await flushPromises()
    expect(mocks.post).not.toHaveBeenCalled()
  })

  it('已选普通素材后点色情素材：选中项不被顶掉，提交的仍是普通素材', async () => {
    mocks.post.mockResolvedValue({
      data: { avatar_path: 'avatars/avatar_7.jpg', face_cropped: true, message: '已设置' },
    })
    vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const wrapper = await mountPicker([
      material('normal'),
      material('porn', { is_pornographic: true }),
    ])
    const cells = wrapper.findAll('.avatar-pick-cell')

    await cells[0].trigger('click')
    await cells[1].trigger('click')

    expect(cells[0].classes()).toContain('checked')
    expect(cells[1].classes()).not.toContain('checked')

    const submit = wrapper.findAll('button').find((b) => b.text().includes('设为头像'))!
    expect(submit.attributes('disabled')).toBeUndefined()
    await submit.trigger('click')
    await flushPromises()

    const [url, body] = mocks.post.mock.calls[0]
    expect(url).toBe('/bloggers/7/avatar')
    expect((body as FormData).get('inspiration_id')).toBe('normal')
  })
})
