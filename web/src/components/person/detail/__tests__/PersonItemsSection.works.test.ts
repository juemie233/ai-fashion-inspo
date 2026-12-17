/** 作品视图：组内视频不能交给图片灯箱（否则第一张 mp4 会被当 <img> 加载成破图）。 */

import { describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

import PersonItemsSection from '../PersonItemsSection.vue'

const MasonryStub = defineComponent({
  name: 'MasonryGrid',
  props: { items: { type: Array, default: () => [] } },
  template: '<div class="masonry-stub" />',
})

const videoFirstWork = {
  work_id: 'f2:7300000000000000001',
  count: 2,
  cover: {
    inspiration_id: 'video-1',
    thumbnail_path: 'thumbnails/video.jpg',
    file_path: 'videos/2026-12/video.mp4',
  },
  media_type: 'video',
  created_at: '2026-12-12T00:00:00Z',
  items: [
    {
      inspiration_id: 'video-1',
      thumbnail_path: 'thumbnails/video.jpg',
      file_path: 'videos/2026-12/video.mp4',
      media_type: 'video',
    },
    {
      inspiration_id: 'image-1',
      thumbnail_path: 'thumbnails/image.jpg',
      file_path: 'images/2026-12/image.webp',
      media_type: 'image',
    },
  ],
}

describe('PersonItemsSection 作品视图', () => {
  it('打开作品只把图片路径交给灯箱，视频被过滤', async () => {
    const wrapper = mount(PersonItemsSection, {
      props: {
        kind: 'blogger',
        items: [],
        total: 2,
        page: 1,
        pageSize: 20,
        loading: false,
        filters: {},
        sort: 'newest',
        viewMode: 'works',
        works: [videoFirstWork],
        worksTotal: 1,
        worksTotalItems: 2,
        worksPage: 1,
        worksPageSize: 12,
        worksLoading: false,
        tagOptions: [],
        unbindMode: false,
        unbindSelectedIds: new Set<string>(),
        unbindSubmitting: false,
        clearingAll: false,
        isCurrentPageAllSelected: false,
        hasImageItems: true,
      },
      global: { plugins: [ArcoVue], stubs: { MasonryGrid: MasonryStub } },
    })

    await wrapper.find('.work-card').trigger('click')

    expect(wrapper.emitted('open-work')?.[0]?.[0]).toEqual(['images/2026-12/image.webp'])
    wrapper.unmount()
  })

  it('作品一键出图按钮把全部图片 ID 交给出图页，且不触发打开作品', async () => {
    const work = {
      ...videoFirstWork,
      image_ids: ['image-1', 'image-2', 'image-3'],
    }
    const wrapper = mount(PersonItemsSection, {
      props: {
        kind: 'blogger',
        items: [],
        total: 2,
        page: 1,
        pageSize: 20,
        loading: false,
        filters: {},
        sort: 'newest',
        viewMode: 'works',
        works: [work],
        worksTotal: 1,
        worksTotalItems: 2,
        worksPage: 1,
        worksPageSize: 12,
        worksLoading: false,
        tagOptions: [],
        unbindMode: false,
        unbindSelectedIds: new Set<string>(),
        unbindSubmitting: false,
        clearingAll: false,
        isCurrentPageAllSelected: false,
        hasImageItems: true,
      },
      global: { plugins: [ArcoVue], stubs: { MasonryGrid: MasonryStub } },
    })

    const buttons = wrapper.findAll('.work-actions button')
    expect(buttons.map((button) => button.text())).toEqual(['本地出图', '云端出图'])
    await buttons[0].trigger('click')
    await buttons[1].trigger('click')

    expect(wrapper.emitted('generate-work')).toEqual([
      ['local', ['image-1', 'image-2', 'image-3']],
      ['cloud', ['image-1', 'image-2', 'image-3']],
    ])
    expect(wrapper.emitted('open-work')).toBeUndefined()
    wrapper.unmount()
  })

  it('旧接口无 image_ids 时回退到过滤视频后的预览 items', async () => {
    const wrapper = mount(PersonItemsSection, {
      props: {
        kind: 'blogger',
        items: [],
        total: 2,
        page: 1,
        pageSize: 20,
        loading: false,
        filters: {},
        sort: 'newest',
        viewMode: 'works',
        works: [videoFirstWork],
        worksTotal: 1,
        worksTotalItems: 2,
        worksPage: 1,
        worksPageSize: 12,
        worksLoading: false,
        tagOptions: [],
        unbindMode: false,
        unbindSelectedIds: new Set<string>(),
        unbindSubmitting: false,
        clearingAll: false,
        isCurrentPageAllSelected: false,
        hasImageItems: true,
      },
      global: { plugins: [ArcoVue], stubs: { MasonryGrid: MasonryStub } },
    })
    const buttons = wrapper.findAll('.work-actions button')
    expect(buttons.every((button) => !button.attributes('disabled'))).toBe(true)
    await buttons[0].trigger('click')
    expect(wrapper.emitted('generate-work')?.[0]?.[1]).toEqual(['image-1'])
    wrapper.unmount()
  })

  it('作品里没有图片时禁用一键出图按钮', async () => {
    const videoOnly = {
      ...videoFirstWork,
      count: 1,
      media_type: 'video',
      image_ids: [],
      items: [videoFirstWork.items[0]],
    }
    const wrapper = mount(PersonItemsSection, {
      props: {
        kind: 'blogger',
        items: [],
        total: 1,
        page: 1,
        pageSize: 20,
        loading: false,
        filters: {},
        sort: 'newest',
        viewMode: 'works',
        works: [videoOnly],
        worksTotal: 1,
        worksTotalItems: 1,
        worksPage: 1,
        worksPageSize: 12,
        worksLoading: false,
        tagOptions: [],
        unbindMode: false,
        unbindSelectedIds: new Set<string>(),
        unbindSubmitting: false,
        clearingAll: false,
        isCurrentPageAllSelected: false,
        hasImageItems: false,
      },
      global: { plugins: [ArcoVue], stubs: { MasonryGrid: MasonryStub } },
    })
    expect(
      wrapper.findAll('.work-actions button').every((b) => b.attributes('disabled') !== undefined),
    ).toBe(true)
    wrapper.unmount()
  })
})
