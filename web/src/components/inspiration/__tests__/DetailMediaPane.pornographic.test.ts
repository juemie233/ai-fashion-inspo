/**
 * 素材详情左栏（`DetailMediaPane`）的色情标记展示：12-11 新增。
 *
 * 约定：详情页**不模糊**内容，但必须给出明确「色情图片」提示（图片与视频都要），
 * 模糊只发生在素材库缩略图。同时锁住图片裁剪入口随删除态隐藏、点击主图开灯箱。
 */

import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import DetailMediaPane from '../DetailMediaPane.vue'

function detail(overrides: Record<string, unknown> = {}) {
  return {
    id: 'insp-1',
    file_path: 'images/a.jpg',
    thumbnail_path: 'thumbnails/a.jpg',
    media_type: 'image',
    is_favorite: false,
    is_pornographic: false,
    deleted_at: null,
    tags: [],
    ...overrides,
  } as never
}

function mountPane(
  overrides: Record<string, unknown> = {},
  extraProps: Record<string, unknown> = {},
) {
  return mount(DetailMediaPane, {
    props: {
      detail: detail(overrides),
      mainImageSrc: '/files/images/a.jpg',
      lightboxPaths: ['images/a.jpg'],
      fileVersion: 'v1',
      lightboxOpen: false,
      cropOpen: false,
      ...extraProps,
    },
    global: {
      plugins: [ArcoVue],
      stubs: { ImageLightbox: true, VideoKeyframes: true },
    },
  })
}

describe('DetailMediaPane 色情标记与裁剪入口', () => {
  it('已标记色情图片：详情展示原图 + 明确「色情图片」角标（不模糊、不遮挡）', () => {
    const wrapper = mountPane({ is_pornographic: true })

    expect(wrapper.find('img.main-image').exists()).toBe(true)
    const flag = wrapper.find('.porn-flag')
    expect(flag.exists()).toBe(true)
    expect(flag.text()).toBe('色情图片')
    expect(wrapper.find('.image-section').text()).toContain('色情图片')
  })

  it('未标记的图片不显示色情角标', () => {
    const wrapper = mountPane({ is_pornographic: false })

    expect(wrapper.find('.porn-flag').exists()).toBe(false)
    expect(wrapper.find('img.main-image').exists()).toBe(true)
  })

  it('视频素材已标记色情：同样显示角标，并保留关键帧条带', () => {
    const wrapper = mountPane({
      media_type: 'video',
      file_path: 'videos/a.mp4',
      is_pornographic: true,
    })

    expect(wrapper.find('video.main-image').exists()).toBe(true)
    expect(wrapper.find('.porn-flag').text()).toBe('色情图片')
    expect(wrapper.find('video-keyframes-stub').exists()).toBe(true)
    // 视频不渲染图片裁剪入口
    expect(wrapper.find('.crop-entry-btn').exists()).toBe(false)
  })

  it('视频未标记色情：不显示角标', () => {
    const wrapper = mountPane({ media_type: 'video', is_pornographic: false })

    expect(wrapper.find('.porn-flag').exists()).toBe(false)
    expect(wrapper.find('video.main-image').exists()).toBe(true)
  })

  it('点击主图打开灯箱（v-model:lightboxOpen 置真）', async () => {
    const wrapper = mountPane()

    await wrapper.find('img.main-image').trigger('click')

    // defineModel：由父组件 v-model:lightboxOpen 接住更新
    expect(wrapper.emitted('update:lightboxOpen')?.[0]).toEqual([true])
  })

  it('图片裁剪入口：点击置 cropOpen；素材已删除时不显示入口', async () => {
    const normal = mountPane()
    const cropBtn = normal.find('.crop-entry-btn')
    expect(cropBtn.exists()).toBe(true)
    await cropBtn.trigger('click')
    expect(normal.emitted('update:cropOpen')?.[0]).toEqual([true])

    const deleted = mountPane({ deleted_at: '2026-12-01T00:00:00Z' })
    expect(deleted.find('.crop-entry-btn').exists()).toBe(false)
  })
})

describe('DetailMediaPane 视频时间点定位', () => {
  it('传入 seekToSeconds 时定位到视频时间点并播放', async () => {
    const wrapper = mountPane({ media_type: 'video', file_path: 'videos/a.mp4' })
    const video = wrapper.find('video.main-image').element as HTMLVideoElement
    Object.defineProperty(video, 'readyState', { value: 1, configurable: true })
    const play = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(video, 'play', { value: play, configurable: true })

    await wrapper.setProps({ seekToSeconds: 5.5 })
    await Promise.resolve()
    await Promise.resolve()

    expect(video.currentTime).toBe(5.5)
    expect(play).toHaveBeenCalled()
    wrapper.unmount()
  })
})
