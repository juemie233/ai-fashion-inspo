/**
 * 人物随机浏览弹窗（`PersonRandomBrowseModal`）的色情图片屏蔽：12-11 新增。
 *
 * 随机浏览是「快速翻着看」的场景，色情图片不应直接铺出来，也不应被「看大图」
 * 送进灯箱；应显示「色情图片 / 请到素材详情页查看」。本文件同时锁住键盘翻页
 * 与关闭后移除监听的既有行为。
 */

/* eslint-disable vue/one-component-per-file -- 单文件内聚 Arco 桩组件，按引用查找更稳 */

import { defineComponent, h } from 'vue'
import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import PersonRandomBrowseModal from '../PersonRandomBrowseModal.vue'

const modalStub = defineComponent({
  name: 'AModal',
  props: { visible: { type: Boolean, default: false } },
  render() {
    return this.visible ? h('div', { class: 'modal' }, this.$slots.default?.()) : null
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
const spaceStub = defineComponent({
  name: 'ASpace',
  render() {
    return h('div', this.$slots.default?.())
  },
})
const spinStub = defineComponent({
  name: 'ASpin',
  render() {
    return h('span', this.$slots.default?.())
  },
})

function item(overrides: Record<string, unknown> = {}) {
  return {
    inspiration_id: 'insp-1',
    file_path: 'images/a.jpg',
    thumbnail_path: 'thumbnails/a.jpg',
    media_type: 'image',
    confidence: 0.9,
    created_at: '2026-11-01T10:00:00Z',
    is_pornographic: false,
    ...overrides,
  }
}

const mounted: Array<ReturnType<typeof mount>> = []

function mountModal(itemValue: Record<string, unknown> | null, visible = true) {
  const wrapper = mount(PersonRandomBrowseModal, {
    props: {
      visible,
      loading: false,
      item: itemValue as never,
      historyCount: 0,
      total: 10,
      personName: '里香',
    },
    global: {
      stubs: {
        'a-modal': modalStub,
        'a-button': buttonStub,
        'a-space': spaceStub,
        'a-spin': spinStub,
      },
    },
  })
  mounted.push(wrapper)
  return wrapper
}

describe('PersonRandomBrowseModal 色情图片屏蔽', () => {
  afterEach(() => {
    // 弹窗打开时会在 window 上挂 keydown 监听：统一卸载，避免影响同进程的其他用例
    while (mounted.length) mounted.pop()!.unmount()
  })

  it('色情图片：不渲染 img，显示明确提示，且不提供「看大图」', async () => {
    const wrapper = mountModal(item({ is_pornographic: true }))

    expect(wrapper.find('.rb-sensitive').exists()).toBe(true)
    expect(wrapper.find('.rb-sensitive-label').text()).toBe('色情图片')
    expect(wrapper.find('.rb-sensitive').text()).toContain('请到素材详情页查看')
    expect(wrapper.find('.rb-img').exists()).toBe(false)
    expect(wrapper.findAll('button').some((b) => b.text().includes('看大图'))).toBe(false)
    // 「上一张 / 换一张 / 关闭」仍可用，用户能继续浏览或退出
    expect(wrapper.findAll('button').some((b) => b.text().includes('换一张'))).toBe(true)
    expect(wrapper.emitted('open-fullscreen')).toBeUndefined()
  })

  it('色情视频：同样屏蔽播放，不显示「看大图」', () => {
    const wrapper = mountModal(item({ is_pornographic: true, media_type: 'video' }))

    expect(wrapper.find('.rb-sensitive').exists()).toBe(true)
    expect(wrapper.find('video').exists()).toBe(false)
    expect(wrapper.findAll('button').some((b) => b.text().includes('看大图'))).toBe(false)
  })

  it('普通图片：渲染缩略图，点「看大图」把当前素材交给灯箱', async () => {
    const value = item({ is_pornographic: false })
    const wrapper = mountModal(value)

    expect(wrapper.find('.rb-sensitive').exists()).toBe(false)
    const img = wrapper.find('img.rb-img')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toContain('thumbnails/a.jpg')

    const fullscreen = wrapper.findAll('button').find((b) => b.text().includes('看大图'))!
    await fullscreen.trigger('click')
    expect(wrapper.emitted('open-fullscreen')?.[0]).toEqual([value])
  })

  it('普通视频：渲染播放器，不提供「看大图」（灯箱只支持图片）', () => {
    const wrapper = mountModal(item({ media_type: 'video' }))

    expect(wrapper.find('video').exists()).toBe(true)
    expect(wrapper.find('img.rb-img').exists()).toBe(false)
    expect(wrapper.findAll('button').some((b) => b.text().includes('看大图'))).toBe(false)
  })

  it('键盘：→ / 空格 换一张、← 上一张；弹窗关闭后不再响应', async () => {
    const wrapper = mountModal(item())
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ' }))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft' }))
    expect(wrapper.emitted('next')).toHaveLength(2)
    expect(wrapper.emitted('prev')).toHaveLength(1)

    await wrapper.setProps({ visible: false })
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    expect(wrapper.emitted('next')).toHaveLength(2)
  })
})
