/**
 * 服饰单品提取弹窗（GarmentExtractDialog）测试：
 * - 打开时先查进行中任务，没有则创建新任务并展示完成候选；
 * - 候选默认全选，确认入库把文件名/名称/类目/颜色传给 confirm 接口并 emit confirmed；
 * - 关闭后重开可接回进行中任务（轮询到完成后展示候选）；
 * - 丢弃候选走二次确认后调用丢弃接口。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ArcoVue, { Message, Modal } from '@arco-design/web-vue'
import type { GarmentExtractionJob } from '@/types/garment'

const mocks = vi.hoisted(() => ({
  api: {
    startGarmentExtraction: vi.fn(),
    fetchGarmentExtractionJob: vi.fn(),
    fetchLatestGarmentJob: vi.fn(),
    confirmGarmentCandidates: vi.fn(),
    discardGarmentExtractionJob: vi.fn(),
  },
}))

vi.mock('@/api/garments', () => mocks.api)

import GarmentExtractDialog from '../GarmentExtractDialog.vue'

function makeJob(overrides: Partial<GarmentExtractionJob> = {}): GarmentExtractionJob {
  return {
    id: 7,
    status: 'done',
    inspiration_id: 'insp-1',
    blogger_id: 3,
    total_items: 2,
    done_items: 2,
    error: null,
    method: 'redraw',
    model_key: 'qwen_2_1_i2i',
    candidates: [
      {
        filename: '01_seed-1.png',
        url: '/api/garments/extraction-jobs/7/candidates/01_seed-1.png',
        thumb_url: '/api/garments/extraction-jobs/7/candidates/01_seed-1.png?w=400',
        name: '黑色百褶短裙',
        category: 'skirt',
        color: '黑色',
        features: ['百褶'],
        status: 'ok',
        error: null,
        confirmed: false,
        garment_id: null,
      },
      {
        filename: '02_seed-2.png',
        url: '/api/garments/extraction-jobs/7/candidates/02_seed-2.png',
        thumb_url: '/api/garments/extraction-jobs/7/candidates/02_seed-2.png?w=400',
        name: '白色衬衫',
        category: 'upper',
        color: '白色',
        features: [],
        status: 'ok',
        error: null,
        confirmed: false,
        garment_id: null,
      },
    ],
    source_file_path: 'images/a.jpg',
    source_thumbnail_path: 'thumbnails/a.jpg',
    source_blogger_name: '测试博主',
    created_at: '2026-12-18T00:00:00Z',
    updated_at: '2026-12-18T00:00:00Z',
    ...overrides,
  }
}

function bodyButtons(): HTMLButtonElement[] {
  return Array.from(document.body.querySelectorAll('button'))
}

function inputValues(): string[] {
  return Array.from(document.body.querySelectorAll('input')).map(
    (el) => (el as HTMLInputElement).value,
  )
}

function findButton(text: string): HTMLButtonElement {
  const hit = bodyButtons().find((b) => (b.textContent || '').includes(text))
  if (!hit) throw new Error(`找不到按钮「${text}」`)
  return hit
}

async function settle() {
  await flushPromises()
  await nextTick()
  await nextTick()
}

describe('GarmentExtractDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    document.body.innerHTML = ''
    vi.spyOn(Message, 'success').mockImplementation(() => ({}) as never)
    vi.spyOn(Message, 'error').mockImplementation(() => ({}) as never)
    vi.spyOn(Message, 'warning').mockImplementation(() => ({}) as never)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    document.body.innerHTML = ''
  })

  it('打开：无进行中任务时创建新任务，并默认全选候选确认入库', async () => {
    mocks.api.fetchLatestGarmentJob.mockResolvedValue(null)
    mocks.api.startGarmentExtraction.mockResolvedValue({
      job_id: 7,
      task_id: 9,
      item_count: 2,
      message: 'ok',
    })
    mocks.api.fetchGarmentExtractionJob.mockResolvedValue(makeJob())
    mocks.api.confirmGarmentCandidates.mockResolvedValue({
      garment_ids: [11, 12],
      count: 2,
      message: '已入库 2 件单品',
    })

    const wrapper = mount(GarmentExtractDialog, {
      props: { visible: true, inspirationId: 'insp-1' },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    expect(mocks.api.fetchLatestGarmentJob).toHaveBeenCalledWith('insp-1')
    expect(mocks.api.startGarmentExtraction).toHaveBeenCalledWith({ inspiration_id: 'insp-1' })
    expect(inputValues()).toContain('黑色百褶短裙')
    expect(inputValues()).toContain('白色衬衫')
    expect(findButton('确认入库（2）')).toBeTruthy()

    findButton('确认入库（2）').click()
    await settle()

    expect(mocks.api.confirmGarmentCandidates).toHaveBeenCalledWith(7, [
      { filename: '01_seed-1.png', name: '黑色百褶短裙', category: 'skirt', color: '黑色' },
      { filename: '02_seed-2.png', name: '白色衬衫', category: 'upper', color: '白色' },
    ])
    expect(wrapper.emitted('confirmed')?.[0]).toEqual([2])
    expect(wrapper.emitted('update:visible')?.at(-1)).toEqual([false])
    wrapper.unmount()
  })

  it('重开时接回进行中任务并轮询到完成', async () => {
    vi.useFakeTimers()
    const running = makeJob({ status: 'running', done_items: 1, candidates: [] })
    mocks.api.fetchLatestGarmentJob.mockResolvedValue(running)
    mocks.api.fetchGarmentExtractionJob.mockResolvedValue(makeJob())

    const wrapper = mount(GarmentExtractDialog, {
      props: { visible: true, inspirationId: 'insp-1' },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    expect(mocks.api.startGarmentExtraction).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain('提取中')

    await vi.advanceTimersByTimeAsync(2000)
    await settle()

    expect(mocks.api.fetchGarmentExtractionJob).toHaveBeenCalledWith(7)
    expect(inputValues()).toContain('白色衬衫')
    wrapper.unmount()
  })

  it('丢弃候选：二次确认后调用丢弃接口', async () => {
    mocks.api.fetchLatestGarmentJob.mockResolvedValue(null)
    mocks.api.startGarmentExtraction.mockResolvedValue({
      job_id: 7,
      task_id: 9,
      item_count: 2,
      message: 'ok',
    })
    mocks.api.fetchGarmentExtractionJob.mockResolvedValue(makeJob())
    mocks.api.discardGarmentExtractionJob.mockResolvedValue(undefined)

    type ConfirmOpts = { onOk?: () => Promise<void> | void }
    let captured: ConfirmOpts | null = null
    vi.spyOn(Modal, 'confirm').mockImplementation(((opts: ConfirmOpts) => {
      captured = opts
      return {} as never
    }) as never)

    const wrapper = mount(GarmentExtractDialog, {
      props: { visible: true, inspirationId: 'insp-1' },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    findButton('丢弃候选').click()
    await settle()
    expect(captured).toBeTruthy()
    await captured!.onOk?.()
    await settle()

    expect(mocks.api.discardGarmentExtractionJob).toHaveBeenCalledWith(7)
    expect(wrapper.emitted('update:visible')?.at(-1)).toEqual([false])
    wrapper.unmount()
  })

  it('轮询失败后自动重试，连续失败暂停自动刷新并提供「重试查询」入口', async () => {
    vi.useFakeTimers()
    const running = makeJob({ status: 'running', done_items: 0, candidates: [] })
    mocks.api.fetchLatestGarmentJob.mockResolvedValue(running)
    mocks.api.fetchGarmentExtractionJob
      .mockRejectedValueOnce({ response: { data: { detail: '临时网络抖动' } } })
      .mockRejectedValueOnce({ response: { data: { detail: '临时网络抖动' } } })
      .mockRejectedValueOnce({ response: { data: { detail: '临时网络抖动' } } })
      .mockRejectedValueOnce({ response: { data: { detail: '临时网络抖动' } } })
      .mockResolvedValue(makeJob())

    const wrapper = mount(GarmentExtractDialog, {
      props: { visible: true, inspirationId: 'insp-1' },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()

    // 第 1 次失败：显示「正在重试…」并自动续排
    await vi.advanceTimersByTimeAsync(2000)
    await settle()
    expect(document.body.textContent).toContain('临时网络抖动')
    expect(document.body.textContent).toContain('正在重试')

    // 后续按退避间隔重试，第 4 次失败后停止自动刷新并给出重试入口
    await vi.advanceTimersByTimeAsync(4000)
    await settle()
    await vi.advanceTimersByTimeAsync(6000)
    await settle()
    await vi.advanceTimersByTimeAsync(8000)
    await settle()
    expect(document.body.textContent).toContain('已暂停自动刷新')
    expect(document.body.textContent).toContain('重试查询')

    // 点「重试查询」手动恢复：成功拉到 done 候选
    const retryLink = Array.from(document.body.querySelectorAll('a, button')).find((el) =>
      (el.textContent || '').includes('重试查询'),
    )
    expect(retryLink).toBeTruthy()
    retryLink!.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await settle()
    expect(inputValues()).toContain('黑色百褶短裙')
    wrapper.unmount()
  })

  it('创建失败后的重试走 latest 检查（避免并发 409 循环）', async () => {
    mocks.api.fetchLatestGarmentJob.mockResolvedValueOnce(null).mockResolvedValueOnce(null)
    mocks.api.startGarmentExtraction.mockRejectedValueOnce({
      response: { status: 409, data: { detail: '该素材已有进行中的单品提取任务' } },
    })
    mocks.api.fetchGarmentExtractionJob.mockResolvedValue(makeJob())

    const wrapper = mount(GarmentExtractDialog, {
      props: { visible: true, inspirationId: 'insp-1' },
      global: { plugins: [ArcoVue] },
      attachTo: document.body,
    })
    await settle()
    expect(document.body.textContent).toContain('已有进行中的单品提取任务')

    mocks.api.fetchLatestGarmentJob.mockResolvedValueOnce(makeJob({ status: 'running' }))
    findButton('重试').click()
    await settle()
    // 重试先查 latest，接回已有任务而不是再次 POST
    // （首次打开 1 次 + 409 回退 1 次 + 重试 1 次）
    expect(mocks.api.startGarmentExtraction).toHaveBeenCalledTimes(1)
    expect(mocks.api.fetchLatestGarmentJob).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })
})
