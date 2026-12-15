/**
 * 批量注册 Tab（`FaceRegisterTab`）的加载失败态：12-11 新增。
 *
 * 以前读取失败只弹 toast，弹窗内会落到「暂无有稳定人脸的未注册博主」空态——
 * 把请求失败伪装成「确实没有可注册的人」，用户会以为无需操作。现在：
 * - 失败时展示错误 alert（带后端原因）与「重试」按钮；
 * - 空态文案只在没有错误时出现；
 * - 点击重试重新拉计划，成功后清掉错误。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

import FaceRegisterTab from '../FaceRegisterTab.vue'

const mocks = vi.hoisted(() => ({
  fetchFaceRegisterPlan: vi.fn(),
  registerFaceBatch: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}))

vi.mock('@/api/faceScan', () => ({
  fetchFaceRegisterPlan: mocks.fetchFaceRegisterPlan,
  registerFaceBatch: mocks.registerFaceBatch,
}))

vi.mock('@arco-design/web-vue', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@arco-design/web-vue')>()
  return {
    ...actual,
    Message: { success: mocks.success, error: mocks.error, info: vi.fn(), warning: vi.fn() },
  }
})

const PLAN = {
  items: [
    {
      person_type: 'blogger' as const,
      person_id: 192,
      name: '示例博主',
      avatar_path: null,
      inspiration_count: 342,
      registered: false,
      skip_reason: null,
      clusters: [
        {
          size: 18,
          avg_det_score: 0.71,
          suggested_inspiration_ids: ['a', 'b', 'c'],
          cover_detection_ids: [1, 2, 3],
          candidates: [
            {
              detection_id: 1,
              inspiration_id: 'a',
              det_score: 0.7,
              thumbnail_path: 'thumbs/a.jpg',
            },
          ],
        },
      ],
    },
  ],
  summary: {
    total: 484,
    with_candidates: 1,
    no_candidates: 483,
    min_cluster_size: 3,
    min_det_score: 0.5,
  },
}

function mountTab() {
  return mount(FaceRegisterTab, {
    props: { offline: false },
    global: { plugins: [ArcoVue] },
  })
}

describe('FaceRegisterTab 加载失败态', () => {
  beforeEach(() => {
    mocks.fetchFaceRegisterPlan.mockReset()
    mocks.registerFaceBatch.mockReset()
    mocks.success.mockReset()
    mocks.error.mockReset()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('失败：展示后端文案的 alert 与重试按钮，不显示「暂无」空态', async () => {
    mocks.fetchFaceRegisterPlan.mockRejectedValue({
      response: { data: { detail: '人脸服务未启动' } },
    })
    const wrapper = mountTab()
    await flushPromises()

    expect(wrapper.text()).toContain('人脸服务未启动')
    expect(wrapper.text()).toContain('重试')
    // 不能把请求失败显示成「确实没有可注册的人」
    expect(wrapper.text()).not.toContain('暂无有稳定人脸的未注册博主')
    expect(mocks.error).toHaveBeenCalledWith('人脸服务未启动')
  })

  it('失败且无后端文案：回退「读取批量注册计划失败」', async () => {
    mocks.fetchFaceRegisterPlan.mockRejectedValue(null)
    const wrapper = mountTab()
    await flushPromises()

    expect(wrapper.text()).toContain('读取批量注册计划失败')
    expect(mocks.error).toHaveBeenCalledWith('读取批量注册计划失败')
  })

  it('点「重试」重新拉取；成功后清掉错误并展示计划', async () => {
    mocks.fetchFaceRegisterPlan
      .mockRejectedValueOnce(new Error('临时网络错误'))
      .mockResolvedValueOnce(PLAN)
    const wrapper = mountTab()
    await flushPromises()
    expect(wrapper.text()).toContain('临时网络错误')

    const retry = wrapper.findAll('button').find((b) => b.text() === '重试')!
    expect(retry, '错误态应提供重试按钮').toBeTruthy()
    await retry.trigger('click')
    await flushPromises()

    expect(mocks.fetchFaceRegisterPlan).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('临时网络错误')
    expect(wrapper.text()).toContain('示例博主')
    expect(wrapper.text()).toContain('出现 18 次')
  })
})
