/**
 * 组合分析推荐与批量应用 API 封装测试：路径、查询参数与请求体契约。
 *
 * 端点见 docs/features/组合分析结果推荐与批量应用.md §5；应用/回滚是破坏性接口，
 * 由 apiClient 拦截器自动带 X-API-Key，这里只锁 URL / params / body，防止前后端字段漂移。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.get, post: mocks.post },
}))

import {
  applyRecommendedCombo,
  fetchApplyPreview,
  fetchRecentMultiTasks,
  fetchTaskComparison,
  rollbackApplyBatch,
} from '../analysisReview'
import { describeAnalysisReviewError } from '../analysisReviewError'

describe('analysisReview API', () => {
  beforeEach(() => {
    mocks.get.mockReset()
    mocks.post.mockReset()
  })

  it('fetchTaskComparison 打 /ai/compare/task/{task_id}', async () => {
    const payload = { task: { id: 12 }, combinations: [], recommendation: null }
    mocks.get.mockResolvedValue({ data: payload })

    const data = await fetchTaskComparison(12)

    expect(mocks.get).toHaveBeenCalledWith('/ai/compare/task/12')
    expect(data).toBe(payload)
  })

  it('fetchApplyPreview 把 combo_key 作为 query 传给 apply-preview', async () => {
    const payload = { task_id: 12, combo_key: 'qwen3-vl:8b|a1b2c3d4', applicable_count: 9 }
    mocks.get.mockResolvedValue({ data: payload })

    const data = await fetchApplyPreview(12, 'qwen3-vl:8b|a1b2c3d4')

    expect(mocks.get).toHaveBeenCalledWith('/ai/compare/task/12/apply-preview', {
      params: { combo_key: 'qwen3-vl:8b|a1b2c3d4' },
    })
    expect(data).toBe(payload)
  })

  it('applyRecommendedCombo POST /ai/compare/task/{task_id}/apply，body 为 {combo_key}', async () => {
    const payload = {
      batch_id: 3,
      task_id: 21,
      count: 9,
      skipped_count: 1,
      message: '已创建应用任务 #21',
    }
    mocks.post.mockResolvedValue({ data: payload })

    const data = await applyRecommendedCombo(12, 'qwen3-vl:8b|a1b2c3d4')

    expect(mocks.post).toHaveBeenCalledWith('/ai/compare/task/12/apply', {
      combo_key: 'qwen3-vl:8b|a1b2c3d4',
    })
    expect(data).toBe(payload)
  })

  it('rollbackApplyBatch POST /ai/compare/apply-batches/{batch_id}/rollback，无请求体', async () => {
    const payload = { batch_id: 3, task_id: 25, count: 9, message: '已创建回滚任务 #25' }
    mocks.post.mockResolvedValue({ data: payload })

    const data = await rollbackApplyBatch(3)

    expect(mocks.post).toHaveBeenCalledWith('/ai/compare/apply-batches/3/rollback')
    expect(data).toBe(payload)
  })

  it('fetchRecentMultiTasks 拉 /tasks?type=multi_analyze&size=20，缺 items 时返回空数组', async () => {
    const items = [{ id: 12, type: 'multi_analyze', status: 'success' }]
    mocks.get.mockResolvedValueOnce({ data: { items, total: 1 } })

    await expect(fetchRecentMultiTasks()).resolves.toEqual(items)
    expect(mocks.get).toHaveBeenCalledWith('/tasks', {
      params: { type: 'multi_analyze', size: 20 },
    })

    // 契约异常（缺 items / 非数组）按空列表兜底，不让卡片整块报错
    mocks.get.mockResolvedValueOnce({ data: {} })
    await expect(fetchRecentMultiTasks(5)).resolves.toEqual([])
    expect(mocks.get).toHaveBeenLastCalledWith('/tasks', {
      params: { type: 'multi_analyze', size: 5 },
    })
  })
})

describe('describeAnalysisReviewError（中文错误文案）', () => {
  it('后端中文 detail 原样透传（400/409/404/422）', () => {
    expect(
      describeAnalysisReviewError(
        { response: { status: 409, data: { detail: '已有应用任务进行中，请稍候' } } },
        '创建应用任务失败',
      ),
    ).toBe('已有应用任务进行中，请稍候')
    // 422 校验错误 detail 为数组：收敛为「请求参数校验失败：…」
    const validation = describeAnalysisReviewError(
      {
        response: {
          status: 422,
          data: { detail: [{ loc: ['body', 'combo_key'], msg: 'combo_key 不能为空' }] },
        },
      },
      '创建应用任务失败',
    )
    expect(validation).toContain('请求参数校验失败')
    expect(validation).toContain('combo_key 不能为空')
    // 对象型 detail（error + hint）同样透传，不退化成 HTTP 兜底
    expect(
      describeAnalysisReviewError(
        {
          response: {
            status: 400,
            data: { detail: { error: '参数不合法', hint: '请检查应用范围' } },
          },
        },
        '创建应用任务失败',
      ),
    ).toBe('参数不合法；请检查应用范围')
  })

  it('无 detail 的 HTTP 错误给出中文兜底 + 状态码', () => {
    expect(
      describeAnalysisReviewError(
        { response: { status: 500, data: {} }, message: 'Request failed with status code 500' },
        '加载组合对比失败',
      ),
    ).toBe('加载组合对比失败（HTTP 500），请稍后重试')
  })

  it('网络异常（无 response）不直接展示英文 Network Error', () => {
    const msg = describeAnalysisReviewError(new Error('Network Error'), '加载组合对比失败')
    expect(msg).toContain('加载组合对比失败')
    expect(msg).toContain('网络异常')
    expect(msg).toContain('确认后端已启动')
    expect(msg).not.toContain('Network Error')
  })
})
