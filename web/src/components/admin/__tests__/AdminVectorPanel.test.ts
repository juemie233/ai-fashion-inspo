/** 向量管理面板：统计加载、回填/重建任务创建、轮询恢复与按钮禁用条件。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ArcoVue from '@arco-design/web-vue'
import type { Ref } from 'vue'
import type { AdminTask, VectorStats } from '@/types/admin'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  message: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
  },
  startAdminPolling: vi.fn(),
  stopAdminPolling: vi.fn(),
  resumeAdminTask: vi.fn(async (_onDone?: () => void) => {}),
  adminTaskRef: null as Ref<AdminTask | null> | null,
}))

vi.mock('@/api/client', () => ({ default: { get: mocks.get, post: mocks.post } }))
vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})
vi.mock('@/composables/useAdminTask', async () => {
  const { ref } = await import('vue')
  return {
    useAdminTask: () => {
      const adminTask = ref<AdminTask | null>(null)
      mocks.adminTaskRef = adminTask
      return {
        adminTask,
        startAdminPolling: mocks.startAdminPolling,
        stopAdminPolling: mocks.stopAdminPolling,
        resumeAdminTask: mocks.resumeAdminTask,
      }
    },
  }
})

import AdminVectorPanel from '../AdminVectorPanel.vue'

function makeStats(overrides: Record<string, unknown> = {}): VectorStats {
  return {
    total_inspirations: 10,
    image_vectors: 8,
    text_vectors: 9,
    missing: 2,
    lancedb_available: true,
    text_vector_version: { current: 2, stored: 2, stale: false },
    image_vector_version: { current: 2, stored: 2, stale: false },
    ...overrides,
  } as VectorStats
}

async function mountPanel(statsData: VectorStats | Error = makeStats()) {
  if (statsData instanceof Error) {
    mocks.get.mockRejectedValue(statsData)
  } else {
    mocks.get.mockResolvedValue({ data: statsData })
  }
  const wrapper = mount(AdminVectorPanel, { global: { plugins: [ArcoVue] } })
  await flushPromises()
  return wrapper
}

function buttonTexts(wrapper: ReturnType<typeof mount>): string[] {
  return wrapper.findAll('button').map((b) => b.text())
}

function findButton(wrapper: ReturnType<typeof mount>, text: string) {
  return wrapper.findAll('button').find((b) => b.text().includes(text))
}

describe('AdminVectorPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.resumeAdminTask.mockResolvedValue(undefined)
  })

  it('挂载时加载向量统计并展示回填入口', async () => {
    const wrapper = await mountPanel()
    expect(mocks.get).toHaveBeenCalledWith('/admin/vector-stats')
    expect(wrapper.text()).toContain('缺失（待向量化）')
    expect(wrapper.text()).toContain('一键向量化缺失素材（2 个）')
    expect(wrapper.text()).toContain('打开素材详情卡顿的常见原因')
    const backfill = findButton(wrapper, '一键向量化缺失素材')
    expect(backfill?.attributes('disabled')).toBeUndefined()
  })

  it('加载失败时提示错误且不渲染统计区', async () => {
    const wrapper = await mountPanel(new Error('network down'))
    expect(mocks.message.error).toHaveBeenCalledWith('加载向量化状态失败')
    expect(wrapper.find('button').exists()).toBe(false)
  })

  it('无缺失向量时回填按钮禁用且不显示数量', async () => {
    const wrapper = await mountPanel(makeStats({ missing: 0, image_vectors: 10 }))
    expect(wrapper.text()).not.toContain('（2 个）')
    const backfill = findButton(wrapper, '一键向量化缺失素材')
    expect(backfill?.attributes('disabled')).toBeDefined()
  })

  it('lancedb 不可用时展示告警并禁用回填', async () => {
    const wrapper = await mountPanel(makeStats({ lancedb_available: false }))
    expect(wrapper.text()).toContain('未检测到 lancedb')
    const backfill = findButton(wrapper, '一键向量化缺失素材')
    expect(backfill?.attributes('disabled')).toBeDefined()
  })

  it('图像/文本向量过期时展示对应告警与重建按钮', async () => {
    const wrapper = await mountPanel(
      makeStats({
        text_vector_version: { stale: true },
        image_vector_version: { stale: true },
      }),
    )
    expect(wrapper.text()).toContain('图像向量公式已升级')
    expect(wrapper.text()).toContain('文本向量公式已升级')
    expect(buttonTexts(wrapper)).toEqual(
      expect.arrayContaining([
        expect.stringContaining('重建文本向量'),
        expect.stringContaining('重建图像向量'),
      ]),
    )
    // 两个都过期时不再显示普通卡顿说明
    expect(wrapper.text()).not.toContain('打开素材详情卡顿的常见原因')
  })

  it('重建文本向量：下发 rebuild_text 并启动轮询与完成回调', async () => {
    mocks.post.mockResolvedValue({ data: { task_id: 11, count: 5, message: '' } })
    const wrapper = await mountPanel(makeStats({ text_vector_version: { stale: true } }))
    await findButton(wrapper, '重建文本向量')!.trigger('click')
    await flushPromises()
    expect(mocks.post).toHaveBeenCalledWith('/admin/vector-backfill', {
      rebuild_text: true,
    })
    expect(mocks.message.success).toHaveBeenCalledWith('已创建文本向量重建任务 #11（5 个素材）')
    expect(mocks.startAdminPolling).toHaveBeenCalledWith(11, expect.any(Function))
    const onDone = mocks.startAdminPolling.mock.calls[0]![1] as () => void
    const before = mocks.get.mock.calls.length
    onDone()
    expect(mocks.message.success).toHaveBeenCalledWith(
      '文本向量重建完成，正文 caption 已参与语义搜索',
    )
    expect(mocks.get.mock.calls.length).toBe(before + 1)
  })

  it('重建图像向量：下发 rebuild_image 并启动轮询', async () => {
    mocks.post.mockResolvedValue({ data: { task_id: 12, count: 3, message: '' } })
    const wrapper = await mountPanel(makeStats({ image_vector_version: { stale: true } }))
    await findButton(wrapper, '重建图像向量')!.trigger('click')
    await flushPromises()
    expect(mocks.post).toHaveBeenCalledWith('/admin/vector-backfill', {
      rebuild_image: true,
    })
    expect(mocks.message.success).toHaveBeenCalledWith('已创建图像向量重建任务 #12（3 个素材）')
    const onDone = mocks.startAdminPolling.mock.calls[0]![1] as () => void
    onDone()
    expect(mocks.message.success).toHaveBeenCalledWith('图像向量重建完成，视频已按多帧聚合口径更新')
  })

  it('后端返回无任务时展示 info 而不是启动轮询', async () => {
    mocks.post.mockResolvedValue({ data: { task_id: null, count: 0, message: '' } })
    const wrapper = await mountPanel(
      makeStats({
        text_vector_version: { stale: true },
        image_vector_version: { stale: true },
      }),
    )
    await findButton(wrapper, '重建文本向量')!.trigger('click')
    await flushPromises()
    await findButton(wrapper, '重建图像向量')!.trigger('click')
    await flushPromises()
    await findButton(wrapper, '一键向量化缺失素材')!.trigger('click')
    await flushPromises()
    expect(mocks.message.info).toHaveBeenCalledWith('没有可重建文本向量的素材')
    expect(mocks.message.info).toHaveBeenCalledWith('没有可重建图像向量的素材')
    expect(mocks.message.info).toHaveBeenCalledWith('没有缺失向量的素材')
    expect(mocks.startAdminPolling).not.toHaveBeenCalled()
  })

  it('一键回填成功启动轮询，完成回调刷新统计', async () => {
    mocks.post.mockResolvedValue({ data: { task_id: 21, count: 2, message: '' } })
    const wrapper = await mountPanel()
    await findButton(wrapper, '一键向量化缺失素材')!.trigger('click')
    await flushPromises()
    expect(mocks.post).toHaveBeenCalledWith('/admin/vector-backfill')
    expect(mocks.message.success).toHaveBeenCalledWith('已创建向量回填任务 #21（2 个素材）')
    const onDone = mocks.startAdminPolling.mock.calls[0]![1] as () => void
    onDone()
    expect(mocks.message.success).toHaveBeenCalledWith('向量回填完成，素材打开将不再卡顿')
  })

  it('回填/重建失败时透出后端 detail', async () => {
    mocks.post.mockRejectedValue({ response: { data: { detail: '后端拒绝创建' } } })
    const wrapper = await mountPanel(
      makeStats({
        text_vector_version: { stale: true },
        image_vector_version: { stale: true },
      }),
    )
    await findButton(wrapper, '一键向量化缺失素材')!.trigger('click')
    await flushPromises()
    expect(mocks.message.error).toHaveBeenCalledWith('后端拒绝创建')

    await findButton(wrapper, '重建文本向量')!.trigger('click')
    await flushPromises()
    expect(mocks.message.error).toHaveBeenCalledTimes(2)

    await findButton(wrapper, '重建图像向量')!.trigger('click')
    await flushPromises()
    expect(mocks.message.error).toHaveBeenCalledTimes(3)
  })

  it('回填/重建失败且无法提取具体文案时使用各自兜底', async () => {
    mocks.post.mockRejectedValue({})
    const wrapper = await mountPanel(
      makeStats({
        text_vector_version: { stale: true },
        image_vector_version: { stale: true },
      }),
    )
    await findButton(wrapper, '一键向量化缺失素材')!.trigger('click')
    await flushPromises()
    await findButton(wrapper, '重建文本向量')!.trigger('click')
    await flushPromises()
    await findButton(wrapper, '重建图像向量')!.trigger('click')
    await flushPromises()
    expect(mocks.message.error).toHaveBeenCalledWith('创建向量回填任务失败')
    expect(mocks.message.error).toHaveBeenCalledWith('创建文本向量重建任务失败')
    expect(mocks.message.error).toHaveBeenCalledWith('创建图像向量重建任务失败')
  })

  it('向量数为 0 时对应重建按钮禁用', async () => {
    const wrapper = await mountPanel(
      makeStats({
        image_vectors: 0,
        text_vectors: 0,
        text_vector_version: { stale: true },
        image_vector_version: { stale: true },
      }),
    )
    expect(findButton(wrapper, '重建文本向量')?.attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '重建图像向量')?.attributes('disabled')).toBeDefined()
  })

  it('任务进行中禁用所有操作并显示进度', async () => {
    const wrapper = await mountPanel(makeStats({ text_vector_version: { stale: true } }))
    mocks.adminTaskRef!.value = {
      id: 5,
      type: 'vector_backfill',
      status: 'running',
      progress: 40,
      done: 4,
      total: 10,
      error: null,
    } as AdminTask
    await nextTick()
    expect(wrapper.text()).toContain('向量化任务进行中…')
    expect(wrapper.text()).toContain('向量回填任务 #5：40%（4/10）')
    expect(findButton(wrapper, '向量化任务进行中…')?.attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '重建文本向量')?.attributes('disabled')).toBeDefined()
    expect(findButton(wrapper, '刷新统计')?.attributes('disabled')).toBeDefined()
  })

  it('刷新统计按钮重新加载数据', async () => {
    const wrapper = await mountPanel()
    const before = mocks.get.mock.calls.length
    await findButton(wrapper, '刷新统计')!.trigger('click')
    await flushPromises()
    expect(mocks.get.mock.calls.length).toBe(before + 1)
  })

  it('挂载恢复进行中的轮询，卸载时停止轮询', async () => {
    const wrapper = await mountPanel()
    expect(mocks.resumeAdminTask).toHaveBeenCalledWith(expect.any(Function))
    const onDone = mocks.resumeAdminTask.mock.calls[0]![0] as () => void
    const before = mocks.get.mock.calls.length
    onDone()
    expect(mocks.message.success).toHaveBeenCalledWith('向量回填完成')
    expect(mocks.get.mock.calls.length).toBe(before + 1)
    wrapper.unmount()
    expect(mocks.stopAdminPolling).toHaveBeenCalledTimes(1)
  })
})
