/** Spider_XHS 结果面板：复用公共网格组件，并按质量审核状态控制 AI 分析按钮。 */

/* eslint-disable vue/one-component-per-file -- 单文件内联最小桩组件，便于断言 */

import { defineComponent, h } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SpiderXhsResultsPanel from '../SpiderXhsResultsPanel.vue'

const mocks = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('@/api/client', () => ({ default: mocks }))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }))

const ButtonStub = defineComponent({
  name: 'AButton',
  props: { disabled: Boolean, loading: Boolean },
  emits: ['click'],
  render() {
    return h('button', { disabled: this.disabled }, this.$slots.default?.())
  },
})
const PopconfirmStub = defineComponent({
  name: 'APopconfirm',
  render() {
    return h('div', this.$slots.default?.())
  },
})
const SlotStub = defineComponent({
  name: 'SlotStub',
  render() {
    return h('div', this.$slots.default?.())
  },
})

const stubs = {
  AButton: ButtonStub,
  APopconfirm: PopconfirmStub,
  ARadioGroup: SlotStub,
  ARadioButton: SlotStub,
  ASelect: SlotStub,
  ATag: SlotStub,
  ACheckbox: SlotStub,
}

function payload(counts: Record<string, number>, state: string) {
  return {
    data: {
      task: {
        id: 7,
        status: 'success',
        created_at: '2026-12-19 11:00:00',
        updated_at: '2026-12-19 11:05:00',
        error: null,
        mode: 'search',
        notes_found: 1,
        total_media: 1,
        imported: 1,
        failed: 0,
      },
      batch_id: 'spider-xhs-7',
      items: [
        {
          id: 'i1',
          state,
          quality_status: state,
          media_type: 'image',
          caption: '穿搭正文',
          author: '博主',
          file_path: 'images/a.jpg',
          thumbnail_path: 'thumbnails/a.jpg',
          is_favorite: false,
          trash_reason: null,
          source_url: 'https://www.xiaohongshu.com/explore/i1',
          created_at: '2026-12-19 10:00:00',
        },
      ],
      total: 1,
      page: 1,
      size: 60,
      counts,
      authors: [{ name: '博主', count: 1 }],
      has_batch: true,
    },
  }
}

async function mountPanel() {
  const wrapper = mount(SpiderXhsResultsPanel, {
    props: { taskId: 7 },
    global: { stubs },
  })
  await flushPromises()
  return wrapper
}

function findButton(wrapper: Awaited<ReturnType<typeof mountPanel>>, text: string) {
  return wrapper.findAll('button').find((button) => button.text().includes(text))
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.get.mockResolvedValue(
    payload(
      { total: 1, live: 1, trash: 0, gone: 0, pending: 1, approved: 0, rejected: 0 },
      'pending',
    ),
  )
})

describe('SpiderXhsResultsPanel', () => {
  it('图片网格复用 common 的 DensityImageGrid + ThumbCard，待审核批次禁用 AI 分析', async () => {
    const wrapper = await mountPanel()
    expect(mocks.get).toHaveBeenCalledWith('/spider-xhs/tasks/7/results', {
      params: expect.objectContaining({ page: 1, state: 'all' }),
    })
    expect(wrapper.find('.density-grid-body').exists()).toBe(true)
    expect(wrapper.find('.thumb-card').exists()).toBe(true)
    expect(wrapper.text()).toContain('待审核')

    const analyze = findButton(wrapper, '提交 AI 标签分析')
    expect(analyze, '应渲染提交 AI 标签分析按钮').toBeTruthy()
    expect(analyze!.attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '质量审核')!.attributes('disabled')).toBeUndefined()
  })

  it('存在已通过素材时 AI 分析按钮可用', async () => {
    mocks.get.mockResolvedValue(
      payload(
        { total: 1, live: 1, trash: 0, gone: 0, pending: 0, approved: 1, rejected: 0 },
        'approved',
      ),
    )
    const wrapper = await mountPanel()
    const analyze = findButton(wrapper, '提交 AI 标签分析')
    expect(analyze!.attributes('disabled')).toBeUndefined()
    expect(wrapper.text()).toContain('已通过')
  })
})
