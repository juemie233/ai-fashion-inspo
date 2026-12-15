/**
 * 人脸库结果区 Tab 的可访问性与缩略图兜底：12-11 修复。
 *
 * 明细格从「只能点的 div」改成可键盘操作（role=button / tabindex=0 / Enter / Space），
 * 同时缩略图改为 `v-if="thumbUrl(item)"`（视频没有缩略图时不再渲染必破图的 <img>）。
 * 本文件覆盖待审核、未匹配、聚合分组三处相同的明细格与聚合组代表图。
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'
import type { DetectionItem, FaceClusterGroup } from '@/api/faceScan'
import FacePendingTab from '../FacePendingTab.vue'
import FaceUnmatchedTab from '../FaceUnmatchedTab.vue'
import FaceClusterTab from '../FaceClusterTab.vue'

function imageItem(overrides: Partial<DetectionItem> = {}): DetectionItem {
  return {
    detection_id: 1,
    inspiration_id: 'insp-1',
    confidence: 0.8,
    file_path: 'images/2026/09/a.jpg',
    thumbnail_path: 'thumbnails/2026/09/a.webp',
    media_type: 'image',
    ...overrides,
  } as DetectionItem
}

/** 视频且无缩略图：thumbUrl 为空 → 不渲染 img（否则 <img src=""> 必破图） */
function videoWithoutThumb(overrides: Partial<DetectionItem> = {}): DetectionItem {
  return imageItem({
    detection_id: 2,
    inspiration_id: 'insp-2',
    file_path: 'videos/2026/09/b.mp4',
    thumbnail_path: null,
    media_type: 'video',
    ...overrides,
  })
}

function mountPending(detailItems: DetectionItem[]) {
  return mount(FacePendingTab, {
    props: {
      persons: [
        {
          person_type: 'blogger',
          person_id: 12,
          name: '小A',
          avatar_path: null,
          count: 1,
          best_conf: 0.9,
        },
      ],
      loading: false,
      page: 1,
      total: 1,
      detailKey: 'blogger:12',
      detailItems,
      detailPage: 1,
      detailTotal: detailItems.length,
      detailLoading: false,
      detailChecked: new Set<number>(),
      actionBusy: false,
      highConfidence: 0.65,
      gridColumns: 6,
    },
    global: { plugins: [ArcoVue] },
  })
}

function mountUnmatched(items: DetectionItem[]) {
  return mount(FaceUnmatchedTab, {
    props: {
      items,
      loading: false,
      page: 1,
      total: items.length,
      checked: new Set<number>(),
      assignOptions: [],
      assignLoading: false,
      assigning: false,
      filterOption: () => true,
      assignKind: 'blogger',
      assignPersonId: undefined,
    },
    global: { plugins: [ArcoVue] },
  })
}

function clusterGroup(overrides: Record<string, unknown> = {}): FaceClusterGroup {
  return {
    group_id: 5,
    detection_ids: [1, 2],
    size: 2,
    rep_file_path: 'images/2026/09/rep.jpg',
    rep_thumbnail_path: 'thumbnails/2026/09/rep.webp',
    rep_media_type: 'image',
    ...overrides,
  } as unknown as FaceClusterGroup
}

function mountCluster(overrides: Record<string, unknown> = {}) {
  return mount(FaceClusterTab, {
    props: {
      clusterTask: null,
      clusterGroups: [clusterGroup()],
      clusterTotal: 1,
      clusterPage: 1,
      clusterLoading: false,
      clustering: false,
      expandedGroupId: 5,
      groupDetailItems: [imageItem()],
      groupDetailTotal: 1,
      groupDetailPage: 1,
      groupDetailLoading: false,
      groupChecked: new Set<number>(),
      groupActionBusy: false,
      assignOptions: [],
      assignLoading: false,
      busy: false,
      filterOption: () => true,
      clusterAssignKind: 'blogger',
      clusterAssignPersonId: undefined,
      ...overrides,
    },
    global: { plugins: [ArcoVue] },
  })
}

describe('人脸 Tab 明细格键盘可访问性与缩略图兜底', () => {
  describe('待审核候选 Tab', () => {
    it('明细格可聚焦、role=button，Enter / Space 打开素材详情', async () => {
      const wrapper = mountPending([imageItem()])
      const cell = wrapper.find('.detail-item')

      expect(cell.attributes('role')).toBe('button')
      expect(cell.attributes('tabindex')).toBe('0')

      await cell.trigger('keydown', { key: 'Enter' })
      await cell.trigger('keydown', { key: ' ' })
      expect(wrapper.emitted('openInspiration')).toEqual([['insp-1'], ['insp-1']])
    })

    it('点击明细格打开素材详情；「对比」按钮不触发打开详情（stop 冒泡）', async () => {
      const wrapper = mountPending([imageItem()])
      await wrapper.find('.detail-item').trigger('click')
      expect(wrapper.emitted('openInspiration')).toEqual([['insp-1']])

      const compare = wrapper.find('.compare-btn')
      expect(compare.exists()).toBe(true)
      await compare.trigger('click')
      expect(wrapper.emitted('compareFace')).toHaveLength(1)
      // 点对比不应顺带打开素材详情
      expect(wrapper.emitted('openInspiration')).toHaveLength(1)
    })

    it('图片明细渲染缩略图并带可读 alt；无缩略图的视频不渲染破图 <img>', () => {
      const wrapper = mountPending([imageItem(), videoWithoutThumb()])
      const cells = wrapper.findAll('.detail-item')

      const img = cells[0].find('img')
      expect(img.exists()).toBe(true)
      expect(img.attributes('src')).toBe('/api/files/thumbnails/2026/09/a.webp')
      expect(img.attributes('alt')).toBe('素材 insp-1')

      // 视频无缩略图：不渲染 img，但仍保留视频角标与可点击明细格
      expect(cells[1].find('img').exists()).toBe(false)
      expect(cells[1].find('.face-video-badge').exists()).toBe(true)
    })
  })

  describe('未匹配人脸 Tab', () => {
    it('明细格 Enter / Space 打开素材详情；无缩略图视频不渲染 img', async () => {
      const wrapper = mountUnmatched([
        imageItem({ inspiration_id: 'insp-u1' }),
        videoWithoutThumb({ inspiration_id: 'insp-u2' }),
      ])
      const cells = wrapper.findAll('.detail-item')
      expect(cells).toHaveLength(2)

      expect(cells[0].find('img').attributes('alt')).toBe('素材 insp-u1')
      expect(cells[1].find('img').exists()).toBe(false)
      expect(cells[1].find('.face-video-badge').exists()).toBe(true)

      await cells[0].trigger('keydown', { key: 'Enter' })
      await cells[0].trigger('keydown', { key: ' ' })
      expect(wrapper.emitted('openInspiration')).toEqual([['insp-u1'], ['insp-u1']])
    })
  })

  describe('聚合分组 Tab', () => {
    it('展开组内明细格可键盘打开素材详情，图片带 alt', async () => {
      const wrapper = mountCluster()
      const cell = wrapper.find('.detail-item')

      expect(cell.exists()).toBe(true)
      expect(cell.attributes('role')).toBe('button')
      expect(cell.find('img').attributes('alt')).toBe('素材 insp-1')

      await cell.trigger('keydown', { key: 'Enter' })
      await cell.trigger('keydown', { key: ' ' })
      expect(wrapper.emitted('openInspiration')).toEqual([['insp-1'], ['insp-1']])
    })

    it('组代表图：有 rep_file_path 渲染图片；无路径时退回数量头像而不是破图', () => {
      const withRep = mountCluster()
      const repImg = withRep.find('.group-rep-img')
      expect(repImg.exists()).toBe(true)
      expect(repImg.attributes('alt')).toBe('组5')

      const noRep = mountCluster({
        clusterGroups: [clusterGroup({ rep_file_path: null, rep_thumbnail_path: null })],
      })
      expect(noRep.find('.group-rep-img').exists()).toBe(false)
      // 退回数量头像（未解析的 a-avatar 元素仍带内容）
      expect(noRep.text()).toContain('2')
    })
  })
})
