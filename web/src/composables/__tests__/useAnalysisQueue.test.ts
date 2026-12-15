/**
 * useAnalysisQueue 回归测试：标签分析页「分析任务」列表只保留未完成任务——
 * 已完成的批量分析（success/failed/cancelled）不再展示，避免挤占队列区。
 * 完成后的进度与结果可在「任务管理」页 / 分析历史查看。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'
import { useAnalysisQueue } from '../useAnalysisQueue'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

interface TaskLike {
  id: number
  type: string
  status: string
  progress: number
  total: number
  done: number
  result: Record<string, unknown> | null
  error: string | null
  retry_count: number
  max_retries: number
  next_retry_at: string | null
  created_at: string
  updated_at: string
}

function makeTask(id: number, status: string, type = 'batch_analyze'): TaskLike {
  return {
    id,
    type,
    status,
    progress: status === 'running' ? 40 : status === 'paused' ? 30 : 100,
    total: 10,
    done: 6,
    result: null,
    error: null,
    retry_count: 0,
    max_retries: 2,
    next_retry_at: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  }
}

function mockTaskFetch(legacy: TaskLike[], multi: TaskLike[] = []) {
  mocks.get.mockImplementation(
    (url: string, opts?: { params?: { type?: string; size?: number } }) => {
      if (url === '/tasks' && opts?.params?.type === 'batch_analyze') {
        return Promise.resolve({ data: { items: legacy } })
      }
      if (url === '/tasks' && opts?.params?.type === 'multi_analyze') {
        return Promise.resolve({ data: { items: multi } })
      }
      return Promise.resolve({ data: { items: [], total: 0 } })
    },
  )
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('useAnalysisQueue.loadAnalysisTasks（已完成批量分析不再展示）', () => {
  it('终态任务（success/failed/cancelled）不进入列表，未完成的任务保留', async () => {
    mockTaskFetch([
      makeTask(1, 'success'),
      makeTask(2, 'running'),
      makeTask(3, 'failed'),
      makeTask(4, 'paused'),
      makeTask(5, 'pending'),
      makeTask(6, 'cancelled'),
    ])

    const { analysisTasks, loadAnalysisTasks } = useAnalysisQueue()
    await loadAnalysisTasks()

    const ids = analysisTasks.value.map((t) => t.id).sort((a, b) => a - b)
    expect(ids).toEqual([2, 4, 5]) // 只剩 running / paused / pending
  })

  it('全部任务都已完成时列表为空', async () => {
    mockTaskFetch([makeTask(1, 'success'), makeTask(2, 'failed')])

    const { analysisTasks, loadAnalysisTasks } = useAnalysisQueue()
    await loadAnalysisTasks()

    expect(analysisTasks.value).toEqual([])
  })

  it('multi_analyze 任务同样只保留未完成项，按 id 倒序', async () => {
    mockTaskFetch(
      [makeTask(1, 'success')],
      [makeTask(7, 'running', 'multi_analyze'), makeTask(8, 'success', 'multi_analyze')],
    )

    const { analysisTasks, loadAnalysisTasks } = useAnalysisQueue()
    await loadAnalysisTasks()

    expect(analysisTasks.value.map((t) => t.id)).toEqual([7])
  })
})

describe('useAnalysisQueue.triggerBatchAnalyze（按指定数量分析）', () => {
  /** 模拟「未分析 ID 列表 + 任务创建 + 批量轮询」三段响应 */
  function mockAnalyzeFlow(unanalyzed: string[], taskType = 'batch_analyze') {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/ai/unanalyzed-ids') {
        return Promise.resolve({ data: { ids: unanalyzed, count: unanalyzed.length } })
      }
      if (url === '/tasks/999/result') {
        return Promise.resolve({
          data: { id: 999, result: { success_count: unanalyzed.length, failed_count: 0 } },
        })
      }
      if (url.startsWith('/tasks/')) {
        return Promise.resolve({ data: makeTask(999, 'success', taskType) })
      }
      if (url === '/ai/queue') {
        return Promise.resolve({
          data: { total: unanalyzed.length, analyzed: 0, unanalyzed: unanalyzed.length, failed: 0 },
        })
      }
      return Promise.resolve({ data: { items: [], total: 0, active_analyses: {}, paused: false } })
    })
    mocks.post.mockResolvedValue({
      data: {
        task_id: 999,
        message: '已创建批量分析任务',
        count: unanalyzed.length,
        skipped: 0,
        status: 'pending',
      },
    })
  }

  it('传数量时把 limit 下推给未分析接口，且只提交前 N 个未分析素材', async () => {
    mockAnalyzeFlow(['a', 'b', 'c', 'd', 'e'])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze(undefined, 2)

    // 新后端按 limit 只返回前 N 个 id，前端先拉全量的问题被消除
    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids', { params: { limit: 2 } })
    // 即使旧后端多返回，slice 兜底保证最终只提交前 2 个
    expect(mocks.post).toHaveBeenCalledWith('/ai/batch-analyze', ['a', 'b'])
  })

  it('不传数量时提交全部未分析素材（不携带 limit 参数）', async () => {
    mockAnalyzeFlow(['a', 'b', 'c'])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze()

    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids')
    expect(mocks.post).toHaveBeenCalledWith('/ai/batch-analyze', ['a', 'b', 'c'])
  })

  it('limit=0 视为全量，不携带 limit 参数', async () => {
    mockAnalyzeFlow(['a', 'b'])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze(undefined, 0)

    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids')
    expect(mocks.post).toHaveBeenCalledWith('/ai/batch-analyze', ['a', 'b'])
  })

  it('数量超过实际未分析数时按实际数量提交，不报错', async () => {
    mockAnalyzeFlow(['a', 'b'])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze(undefined, 999)

    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids', { params: { limit: 999 } })
    expect(mocks.post).toHaveBeenCalledWith('/ai/batch-analyze', ['a', 'b'])
  })

  it('未分析数量为 0 时只提示、不创建任务（limit 下推不改变该语义）', async () => {
    mockAnalyzeFlow([])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze(undefined, 5)

    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids', { params: { limit: 5 } })
    expect(mocks.post).not.toHaveBeenCalled()
  })

  it('组合分析 + limit：body 的 inspiration_ids 只含前 N 个，其它组合参数不变', async () => {
    mockAnalyzeFlow(['a', 'b', 'c'])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze({ models: ['qwen3-vl:8b'], promptIds: [1], applyTags: true }, 2)

    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids', { params: { limit: 2 } })
    expect(mocks.post).toHaveBeenCalledWith(
      '/ai/batch-analyze',
      expect.objectContaining({
        inspiration_ids: ['a', 'b'],
        models: ['qwen3-vl:8b'],
        prompt_ids: [1],
        // 组合分析始终不合并标签：即使旧调用方传 applyTags=true 也强制 false（后端会 400）
        apply_tags: false,
      }),
    )
  })

  it('limit 超过后端上限 5000 时夹取为 5000（/ai/unanalyzed-ids limit 1~5000）', async () => {
    mockAnalyzeFlow(['a', 'b'])

    const { triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze(undefined, 99999)

    expect(mocks.get).toHaveBeenCalledWith('/ai/unanalyzed-ids', { params: { limit: 5000 } })
    expect(mocks.post).toHaveBeenCalledWith('/ai/batch-analyze', ['a', 'b'])
  })

  it('空模型 / 空提示词选择仍按组合分析提交对象体，apply_tags=false，combinations 缺失兜底 1', async () => {
    mocks.get.mockImplementation((url: string) => {
      if (url === '/ai/unanalyzed-ids') {
        return Promise.resolve({ data: { ids: ['a'], count: 1 } })
      }
      if (url === '/tasks/999') {
        // 轮询立即返回运行中快照：type/total 保持组合分析口径
        return Promise.resolve({
          data: { ...makeTask(999, 'running', 'multi_analyze'), total: 1, done: 0, progress: 0 },
        })
      }
      if (url === '/ai/queue') {
        return Promise.resolve({ data: { total: 1, analyzed: 0, unanalyzed: 1, failed: 0 } })
      }
      return Promise.resolve({ data: { items: [], total: 0 } })
    })
    mocks.post.mockResolvedValue({
      data: {
        task_id: 999,
        message: '已创建组合分析任务',
        count: 1,
        skipped: 0,
        // 旧/异常后端未返回 combinations：不能出现 undefined 个组合或 NaN 总数
      },
    })
    const successSpy = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const { batchTask, triggerBatchAnalyze } = useAnalysisQueue()
    await triggerBatchAnalyze({ models: [], promptIds: [], applyTags: false })
    await Promise.resolve()

    expect(mocks.post).toHaveBeenCalledWith('/ai/batch-analyze', {
      inspiration_ids: ['a'],
      models: [],
      prompt_ids: [],
      apply_tags: false,
    })
    expect(batchTask.value?.type).toBe('multi_analyze')
    expect(batchTask.value?.total).toBe(1)
    expect(batchTask.value?.total).not.toBeNaN()
    // combinations 缺失兜底 1：提示里不能出现 undefined 个组合
    expect(successSpy).toHaveBeenCalledWith('已创建组合分析任务 #999，共 1 个素材，1 个组合')
    successSpy.mockRestore()
  })
})
