/**
 * 素材人脸识别区块（`FaceDetectionSection`）的错误态与竞态：12-11 新增/修复。
 *
 * 关键约定：
 * - 加载失败要显示错误 alert 与「重试」按钮，不能伪装成「暂无检测结果」空态；
 * - 切换素材（详情页上一张/下一张）时旧素材的响应（加载或检测）不得覆盖新素材；
 * - 用户手动指定（match_status=manual）的低置信度结果按高置信度展示，不标「待确认」；
 * - 已确认人脸会禁用「检测并匹配」并上报 lock-change。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  fetchFaceDetections: vi.fn(),
  faceDetectInspiration: vi.fn(),
  updateFaceDetection: vi.fn(),
  deleteFaceDetection: vi.fn(),
  bloggerFetchList: vi.fn(),
  modelFetchList: vi.fn(),
  routerPush: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.routerPush }),
}))

vi.mock('@/api/inspirations', () => ({
  fetchFaceDetections: mocks.fetchFaceDetections,
  faceDetectInspiration: mocks.faceDetectInspiration,
  updateFaceDetection: mocks.updateFaceDetection,
  deleteFaceDetection: mocks.deleteFaceDetection,
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: { fetchList: mocks.bloggerFetchList },
  modelsApi: { fetchList: mocks.modelFetchList },
}))

vi.mock('@arco-design/web-vue', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@arco-design/web-vue')>()
  return {
    ...actual,
    Message: { success: mocks.success, error: mocks.error, info: mocks.info, warning: vi.fn() },
  }
})

import FaceDetectionSection from '../FaceDetectionSection.vue'

function det(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    face_index: 0,
    confidence: 0.95,
    det_score: 0.9,
    matched_blogger_id: null,
    matched_blogger_name: null,
    matched_model_id: null,
    matched_model_name: null,
    match_status: null,
    inspiration_id: 'insp-1',
    thumbnail_path: null,
    ...overrides,
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function mountSection(id = 'insp-1') {
  return mount(FaceDetectionSection, {
    props: { inspirationId: id },
    global: { plugins: [ArcoVue] },
  })
}

describe('FaceDetectionSection 错误态与竞态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.fetchFaceDetections.mockResolvedValue({ detections: [] })
    mocks.faceDetectInspiration.mockResolvedValue({ detections: [], face_count: 0 })
    mocks.bloggerFetchList.mockResolvedValue({ items: [], total: 0 })
    mocks.modelFetchList.mockResolvedValue({ items: [], total: 0 })
  })

  it('加载失败：显示后端文案的错误 alert 与重试按钮，不显示「暂无检测结果」', async () => {
    mocks.fetchFaceDetections.mockRejectedValueOnce({
      response: { data: { detail: '人脸服务未启动' } },
    })
    const wrapper = mountSection()
    await flushPromises()

    expect(wrapper.text()).toContain('人脸服务未启动')
    expect(wrapper.text()).toContain('重试')
    expect(wrapper.text()).not.toContain('暂无检测结果')
  })

  it('加载失败且无后端文案：回退「加载人脸检测结果失败」', async () => {
    mocks.fetchFaceDetections.mockRejectedValueOnce(null)
    const wrapper = mountSection()
    await flushPromises()

    expect(wrapper.text()).toContain('加载人脸检测结果失败')
  })

  it('点「重试」重新加载：成功后错误消失并展示检测结果', async () => {
    mocks.fetchFaceDetections
      .mockRejectedValueOnce(new Error('临时网络错误'))
      .mockResolvedValueOnce({ detections: [det()] })
    const wrapper = mountSection()
    await flushPromises()
    expect(wrapper.text()).toContain('临时网络错误')

    const retry = wrapper.findAll('button').find((b) => b.text() === '重试')!
    await retry.trigger('click')
    await flushPromises()

    expect(mocks.fetchFaceDetections).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('临时网络错误')
    expect(wrapper.text()).toContain('人脸 #1')
    expect(wrapper.find('.face-list').exists()).toBe(true)
  })

  it('切换素材：旧素材的加载响应迟到不覆盖新素材', async () => {
    const oldReq = deferred<{ detections: unknown[] }>()
    const newReq = deferred<{ detections: unknown[] }>()
    mocks.fetchFaceDetections
      .mockReturnValueOnce(oldReq.promise)
      .mockReturnValueOnce(newReq.promise)
    const wrapper = mountSection('insp-a')
    await flushPromises()

    await wrapper.setProps({ inspirationId: 'insp-b' })
    newReq.resolve({
      detections: [det({ id: 2, matched_blogger_id: 8, matched_blogger_name: '新素材博主' })],
    })
    await flushPromises()
    expect(wrapper.text()).toContain('新素材博主')

    oldReq.resolve({
      detections: [det({ id: 1, matched_blogger_id: 9, matched_blogger_name: '旧素材博主' })],
    })
    await flushPromises()

    expect(wrapper.text()).toContain('新素材博主')
    expect(wrapper.text()).not.toContain('旧素材博主')
  })

  it('切换素材后立即清空旧检测结果（不残留上一个素材的人脸）', async () => {
    mocks.fetchFaceDetections
      .mockResolvedValueOnce({ detections: [det()] })
      .mockReturnValueOnce(new Promise(() => {})) // 新素材加载挂起
    const wrapper = mountSection('insp-a')
    await flushPromises()
    expect(wrapper.text()).toContain('人脸 #1')

    await wrapper.setProps({ inspirationId: 'insp-b' })
    await flushPromises()

    expect(wrapper.text()).not.toContain('人脸 #1')
    expect(wrapper.text()).toContain('加载中')
  })

  it('手动指定（manual）的低置信度也按高置信度展示；自动匹配低置信度仍标「待确认」', async () => {
    mocks.fetchFaceDetections.mockResolvedValue({
      detections: [
        det({
          id: 1,
          confidence: 0.5,
          match_status: 'manual',
          matched_blogger_id: 8,
          matched_blogger_name: '手动指定博主',
        }),
        det({
          id: 2,
          confidence: 0.5,
          match_status: null,
          matched_model_id: 9,
          matched_model_name: '自动匹配模特',
        }),
      ],
    })
    const wrapper = mountSection()
    await flushPromises()

    const tags = wrapper.findAll('.face-match-tag')
    expect(tags).toHaveLength(2)
    // manual：已由用户亲手指定，属于已确认 → 不标待确认
    expect(tags[0].text()).toContain('穿搭博主 手动指定博主')
    expect(tags[0].text()).not.toContain('待确认')
    // 自动匹配但置信度低于 0.9 → 标待确认
    expect(tags[1].text()).toContain('职业模特 自动匹配模特')
    expect(tags[1].text()).toContain('待确认')
  })

  it('检测并匹配：成功提示人脸数并更新结果；0 张人脸时提示未检测到', async () => {
    mocks.faceDetectInspiration.mockResolvedValueOnce({
      detections: [det()],
      face_count: 1,
    })
    const wrapper = mountSection()
    await flushPromises()

    const detectBtn = wrapper.findAll('button').find((b) => b.text().includes('检测并匹配'))!
    await detectBtn.trigger('click')
    await flushPromises()

    expect(mocks.faceDetectInspiration).toHaveBeenCalledWith('insp-1')
    expect(mocks.success).toHaveBeenCalledWith('检测到 1 张人脸，已与人物特征库匹配')
    expect(wrapper.text()).toContain('人脸 #1')

    mocks.faceDetectInspiration.mockResolvedValueOnce({ detections: [], face_count: 0 })
    await detectBtn.trigger('click')
    await flushPromises()
    expect(mocks.info).toHaveBeenCalledWith('未检测到人脸')
  })

  it('检测期间切换素材：旧素材的检测结果不写入新素材', async () => {
    const detectReq = deferred<{ detections: unknown[]; face_count: number }>()
    mocks.faceDetectInspiration.mockReturnValueOnce(detectReq.promise)
    mocks.fetchFaceDetections
      .mockResolvedValueOnce({ detections: [] })
      .mockResolvedValueOnce({ detections: [] })
    const wrapper = mountSection('insp-a')
    await flushPromises()

    const detectBtn = wrapper.findAll('button').find((b) => b.text().includes('检测并匹配'))!
    await detectBtn.trigger('click')
    await wrapper.setProps({ inspirationId: 'insp-b' })
    await flushPromises()

    detectReq.resolve({
      detections: [det({ id: 1, matched_blogger_id: 8, matched_blogger_name: '旧素材结果' })],
      face_count: 1,
    })
    await flushPromises()

    expect(wrapper.text()).not.toContain('旧素材结果')
    expect(mocks.success).not.toHaveBeenCalledWith(expect.stringContaining('检测到 1 张人脸'))
  })

  it('已确认人脸：禁用「检测并匹配」并上报 lock-change=true', async () => {
    mocks.fetchFaceDetections.mockResolvedValue({
      detections: [
        det({
          match_status: 'confirmed',
          matched_blogger_id: 8,
          matched_blogger_name: '已确认博主',
        }),
      ],
    })
    const wrapper = mountSection()
    await flushPromises()

    expect(wrapper.emitted('lock-change')?.at(-1)).toEqual([true])
    const detectBtn = wrapper.findAll('button').find((b) => b.text().includes('检测并匹配'))!
    expect(detectBtn.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('已确认：穿搭博主 已确认博主')
  })
})
