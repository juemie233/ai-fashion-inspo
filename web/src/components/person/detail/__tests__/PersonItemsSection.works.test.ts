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
})
