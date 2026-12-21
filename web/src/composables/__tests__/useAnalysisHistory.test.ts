/**
 * AI 分析历史面板逻辑（`useAnalysisHistory`）的测试。
 *
 * 重点钉住的语义：
 * 1. **筛选/翻页/排序都要把页码重置为 1 并清空选中**；
 * 2. **日期筛选发送带时区的 ISO 瞬时**（本地起始日 00:00:00 与结束日次日 00:00:00 前 1ms），
 *    避免无时区字符串被后端当 UTC/本地解析产生 8 小时偏差；
 * 3. **翻页清空选择、批量操作只作用于当前页选中**；
 * 4. **页码夹取**：列表加载/删除/清空后若当前页越界，回退最后一页并重拉；
 * 5. **过期响应丢弃**：连续切筛选时，先发的请求晚回来不能覆盖新结果；
 * 6. **主动取消不报错**：切换筛选触发的 abort 是正常流程；
 * 7. **批量重试/一键重试分支**：count=0 只提示、不弹「已启动」桌面通知；有任务时刷新队列、
 *    任务列表并接管轮询（loadAnalysisTasks + syncActiveTask）；
 * 8. 移入垃圾桶 / 批量删除 / 清空失败会触发队列与活动分析的刷新回调。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  // delete 是保留字，用 del 占位
  del: vi.fn(),
  moveToTrash: vi.fn(),
  message: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
  requestAndNotify: vi.fn(),
  loadQueue: vi.fn(),
  loadActiveAnalyses: vi.fn(),
  loadAnalysisTasks: vi.fn().mockResolvedValue(undefined),
  syncActiveTask: vi.fn(),
}))

vi.mock('@/api/client', () => ({
  default: { get: mocks.get, post: mocks.post, delete: mocks.del },
}))

vi.mock('@/api/inspirations', async () => {
  const actual = await vi.importActual<typeof import('@/api/inspirations')>('@/api/inspirations')
  return { ...actual, moveToTrash: mocks.moveToTrash }
})

vi.mock('@/composables/useNotification', () => ({
  useNotification: () => ({ requestAndNotify: mocks.requestAndNotify }),
}))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return { ...actual, Message: mocks.message }
})

import { useAnalysisHistory } from '../useAnalysisHistory'

function historyItem(overrides: Record<string, unknown> = {}) {
  return { id: 1, inspiration_id: 'insp-1', status: 'success', ...overrides }
}

function page(items: unknown[] = [historyItem()], total = items.length) {
  return { data: { items, total } }
}

async function flush() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve()
}

describe('useAnalysisHistory', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.get.mockResolvedValue(page())
    mocks.post.mockResolvedValue({ data: { message: 'ok' } })
    mocks.del.mockResolvedValue({ data: { message: 'ok' } })
    mocks.moveToTrash.mockResolvedValue(undefined)
    mocks.loadAnalysisTasks.mockResolvedValue(undefined)
  })

  function setup() {
    return useAnalysisHistory({
      loadQueue: mocks.loadQueue,
      loadActiveAnalyses: mocks.loadActiveAnalyses,
      loadAnalysisTasks: mocks.loadAnalysisTasks,
      syncActiveTask: mocks.syncActiveTask,
    })
  }

  describe('加载与筛选', () => {
    it('默认只带分页参数，并写入列表与总数', async () => {
      const h = setup()
      mocks.get.mockResolvedValue(page([historyItem({ id: 7 })], 42))

      await h.loadHistory()

      expect(mocks.get).toHaveBeenCalledWith('/ai/history', {
        params: { page: 1, size: 20 },
        signal: expect.any(AbortSignal),
      })
      expect(h.history.value).toHaveLength(1)
      expect(h.historyTotal.value).toBe(42)
      expect(h.historyLoading.value).toBe(false)
    })

    it('所有筛选条件都转成查询参数（日期改带时区 ISO 瞬时）', async () => {
      const h = setup()
      h.historyFilter.value = 'failed'
      h.historyModelFilter.value = 'qwen3-vl:8b-instruct'
      h.historyPromptFilter.value = 'abc123'
      h.historyPromptNameFilter.value = '模板 A'
      h.historySearchId.value = '  insp-42  '
      h.historyStartDate.value = new Date(2026, 0, 5).getTime()
      h.historyEndDate.value = new Date(2026, 0, 31).getTime()
      h.historySortBy.value = 'time_desc'

      await h.loadHistory()

      expect(mocks.get).toHaveBeenCalledWith(
        '/ai/history',
        expect.objectContaining({
          params: {
            page: 1,
            size: 20,
            status: 'failed',
            model_name: 'qwen3-vl:8b-instruct',
            prompt_version: 'abc123',
            prompt_name: '模板 A',
            inspiration_id: 'insp-42', // 去首尾空白
            // 本地起始日 00:00:00 与结束日次日 00:00:00 前 1ms 的 UTC ISO
            start_date: new Date(2026, 0, 5, 0, 0, 0, 0).toISOString(),
            end_date: new Date(2026, 0, 31, 23, 59, 59, 999).toISOString(),
            sort_by: 'time_desc',
          },
        }),
      )
      // toISOString 输出带 Z 后缀的 UTC 瞬时，不是无时区的 YYYY-MM-DD
      const params = mocks.get.mock.calls.at(-1)?.[1]?.params as Record<string, string>
      expect(params.start_date).toMatch(/Z$/)
      expect(params.end_date).toMatch(/Z$/)
    })

    it.each([
      ['filterHistory', 'historyFilter', 'failed'],
      ['filterByModel', 'historyModelFilter', 'm1'],
      ['filterByPrompt', 'historyPromptFilter', 'p1'],
      ['filterByPromptName', 'historyPromptNameFilter', '模板 A'],
    ] as const)('%s 会把页码重置为 1 并清空选中', async (method, field, value) => {
      const h = setup()
      h.historyPage.value = 3
      h.selectedHistoryIds.value = new Set([1, 2])

      h[method](value)

      expect(h[field].value).toBe(value)
      expect(h.historyPage.value).toBe(1)
      expect(h.selectedHistoryIds.value.size).toBe(0)
      await flush()
    })

    it('时间范围与耗时排序同样重置页码并清空选中', async () => {
      const h = setup()
      h.historyPage.value = 2
      h.selectedHistoryIds.value = new Set([1])

      h.filterByDate(new Date(2026, 0, 1).getTime(), null)
      expect(h.historyStartDate.value).not.toBeNull()
      expect(h.historyPage.value).toBe(1)
      expect(h.selectedHistoryIds.value.size).toBe(0)

      h.historyPage.value = 2
      h.selectedHistoryIds.value = new Set([2])
      h.sortByTime('time_asc')
      expect(h.historySortBy.value).toBe('time_asc')
      expect(h.historyPage.value).toBe(1)
      expect(h.selectedHistoryIds.value.size).toBe(0)
      await flush()
    })

    it('翻页清空选择并加载目标页', async () => {
      const h = setup()
      mocks.get.mockResolvedValue(page([historyItem()], 100))
      h.selectedHistoryIds.value = new Set([1])

      h.onHistoryPageChange(4)
      await flush()

      expect(h.historyPage.value).toBe(4)
      expect(h.selectedHistoryIds.value.size).toBe(0)
      expect(mocks.get).toHaveBeenCalledWith(
        '/ai/history',
        expect.objectContaining({ params: expect.objectContaining({ page: 4 }) }),
      )
    })

    it('当前页越界时回退最后一页并重拉（删除/清空后不留在空页）', async () => {
      const h = setup()
      h.historyPage.value = 5
      mocks.get.mockImplementation((_url: string, opts: { params: { page: number } }) => {
        if (opts.params.page === 5) return Promise.resolve(page([], 42)) // 42 条 → 最多 3 页
        return Promise.resolve(page([historyItem({ id: 31 })], 42))
      })

      await h.loadHistory()

      expect(h.historyPage.value).toBe(3)
      expect(h.history.value.map((item) => item.id)).toEqual([31])
      expect(mocks.get).toHaveBeenLastCalledWith(
        '/ai/history',
        expect.objectContaining({ params: expect.objectContaining({ page: 3 }) }),
      )
    })

    it('加载后选中项收敛到当前页（不残留已不在当前页的 id）', async () => {
      const h = setup()
      h.selectedHistoryIds.value = new Set([1, 99])
      mocks.get.mockResolvedValue(page([historyItem({ id: 1 })], 1))

      await h.loadHistory()

      expect([...h.selectedHistoryIds.value]).toEqual([1])
    })

    it('加载失败提示错误，loading 回落', async () => {
      const h = setup()
      mocks.get.mockRejectedValue(new Error('500'))

      await h.loadHistory()

      expect(mocks.message.error).toHaveBeenCalledWith('加载历史失败')
      expect(h.historyLoading.value).toBe(false)
    })

    it('主动取消（切换筛选）不弹错误提示', async () => {
      const h = setup()
      mocks.get.mockRejectedValue(Object.assign(new Error('canceled'), { code: 'ERR_CANCELED' }))

      await h.loadHistory()

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(h.historyLoading.value).toBe(false)
    })

    it('过期响应不覆盖新结果（先发晚回）', async () => {
      const h = setup()
      let resolveFirst: (v: unknown) => void = () => {}
      mocks.get
        .mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
        .mockResolvedValueOnce(page([historyItem({ id: 99 })], 1))

      const first = h.loadHistory() // 旧请求（挂起）
      await h.loadHistory() // 新请求先返回
      resolveFirst(page([historyItem({ id: 1 })], 1)) // 旧请求后返回
      await first

      expect(h.history.value).toHaveLength(1)
      expect((h.history.value[0] as { id: number }).id).toBe(99)
    })

    it('abortHistoryRequest 中止在途请求', () => {
      const h = setup()
      h.loadHistory()
      expect(() => h.abortHistoryRequest()).not.toThrow()
      h.abortHistoryRequest() // 无在途请求时也不能崩
    })
  })

  describe('下拉选项', () => {
    it('加载模型名与提示词版本', async () => {
      const h = setup()
      mocks.get
        .mockResolvedValueOnce({ data: { models: ['m1', 'm2'] } })
        .mockResolvedValueOnce({ data: { versions: [{ prompt_version: 'p1', count: 3 }] } })
        .mockResolvedValueOnce({ data: { names: [{ prompt_name: '模板 A', count: 2 }] } })

      await h.loadModelNames()
      await h.loadPromptVersions()
      await h.loadPromptNames()

      expect(h.historyModelNames.value).toEqual(['m1', 'm2'])
      expect(h.historyPromptVersions.value).toEqual([{ prompt_version: 'p1', count: 3 }])
      expect(h.historyPromptNames.value).toEqual([{ prompt_name: '模板 A', count: 2 }])
    })

    it('refreshFilterOptions 同时刷新模型与提示词版本（任务完成/历史刷新时用）', async () => {
      const h = setup()
      mocks.get
        .mockResolvedValueOnce({ data: { models: ['m-new'] } })
        .mockResolvedValueOnce({ data: { versions: [{ prompt_version: 'p-new', count: 1 }] } })
        .mockResolvedValueOnce({ data: { names: [{ prompt_name: '模板 B', count: 1 }] } })

      await h.refreshFilterOptions()

      expect(mocks.get).toHaveBeenCalledWith('/ai/history/model-names')
      expect(mocks.get).toHaveBeenCalledWith('/ai/history/prompt-versions')
      expect(mocks.get).toHaveBeenCalledWith('/ai/history/prompt-names')
      expect(h.historyModelNames.value).toEqual(['m-new'])
      expect(h.historyPromptVersions.value).toEqual([{ prompt_version: 'p-new', count: 1 }])
      expect(h.historyPromptNames.value).toEqual([{ prompt_name: '模板 B', count: 1 }])
    })

    it('refreshFilterOptions 默认节流 5s（轮询期间不重复打下拉接口），force=true 强制刷新', async () => {
      const h = setup()
      mocks.get.mockResolvedValue({ data: { models: ['m'], versions: [] } })

      await h.refreshFilterOptions()
      const callsAfterFirst = mocks.get.mock.calls.length
      await h.refreshFilterOptions() // 5s 内再次轮询：跳过
      expect(mocks.get.mock.calls.length).toBe(callsAfterFirst)

      await h.refreshFilterOptions(true) // 任务完成/手动刷新：强制
      expect(mocks.get.mock.calls.length).toBe(callsAfterFirst + 3)
    })

    it('下拉加载失败静默（不影响主列表）', async () => {
      const h = setup()
      mocks.get.mockRejectedValue(new Error('500'))

      await h.loadModelNames()
      await h.loadPromptVersions()

      expect(mocks.message.error).not.toHaveBeenCalled()
      expect(h.historyModelNames.value).toEqual([])
    })
  })

  describe('选中与批量操作', () => {
    it('单选切换、全选、再点一次取消全选', async () => {
      const h = setup()
      h.history.value = [historyItem({ id: 1 }), historyItem({ id: 2 })] as never

      h.toggleSelectHistory(1)
      expect([...h.selectedHistoryIds.value]).toEqual([1])
      h.toggleSelectHistory(1) // 再点取消
      expect(h.selectedHistoryIds.value.size).toBe(0)

      h.selectAllHistory()
      expect([...h.selectedHistoryIds.value].sort()).toEqual([1, 2])
      h.selectAllHistory() // 已全选 → 取消
      expect(h.selectedHistoryIds.value.size).toBe(0)
    })

    it('全选按当前页 ids 判断：选中集合含页外 id 时仍应视为「未全选」', () => {
      const h = setup()
      h.history.value = [historyItem({ id: 1 }), historyItem({ id: 2 })] as never
      h.selectedHistoryIds.value = new Set([1, 99])

      h.selectAllHistory()

      expect([...h.selectedHistoryIds.value].sort()).toEqual([1, 2])
    })

    it('空列表时全选不会选中任何项', () => {
      const h = setup()
      h.history.value = []
      h.selectAllHistory()
      expect(h.selectedHistoryIds.value.size).toBe(0)
    })

    it('没有选中项时批量删除/重试直接返回（不发请求）', async () => {
      const h = setup()
      await h.batchDeleteHistory()
      await h.batchRetryHistory()
      expect(mocks.post).not.toHaveBeenCalled()
    })

    it('批量删除成功：只删当前页选中、清空选中、刷新队列并夹取页码', async () => {
      const h = setup()
      h.history.value = [historyItem({ id: 1 }), historyItem({ id: 2 })] as never
      // 99 不在当前页：不得发给后端
      h.selectedHistoryIds.value = new Set([1, 2, 99])
      mocks.get.mockResolvedValue(page([historyItem({ id: 2 })], 1))

      await h.batchDeleteHistory()

      expect(mocks.post).toHaveBeenCalledWith('/ai/history/batch-delete', { ids: [1, 2] })
      expect(mocks.message.success).toHaveBeenCalledWith('已删除 2 条记录')
      expect(h.selectedHistoryIds.value.size).toBe(0)
      expect(mocks.loadQueue).toHaveBeenCalled()
    })

    it('批量删除后当前页为空：页码夹取到最后一页并重拉', async () => {
      const h = setup()
      h.historyPage.value = 2
      h.history.value = [historyItem({ id: 21 })] as never
      h.selectedHistoryIds.value = new Set([21])
      mocks.get.mockImplementation((_url: string, opts: { params: { page: number } }) => {
        if (opts.params.page === 2) return Promise.resolve(page([], 20)) // 20 条 → 只有 1 页
        return Promise.resolve(page([historyItem({ id: 1 })], 20))
      })

      await h.batchDeleteHistory()

      expect(h.historyPage.value).toBe(1)
      expect(h.history.value.map((item) => item.id)).toEqual([1])
      expect(mocks.get).toHaveBeenLastCalledWith(
        '/ai/history',
        expect.objectContaining({ params: expect.objectContaining({ page: 1 }) }),
      )
    })

    it('批量重试成功：提示 + 桌面通知 + 刷新队列/历史/任务列表并接管轮询', async () => {
      const h = setup()
      h.history.value = [historyItem({ id: 3 })] as never
      h.selectedHistoryIds.value = new Set([3])
      mocks.post.mockResolvedValue({
        data: { message: '已将 1 个素材加入分析队列（任务 #10）', count: 1, task_id: 10 },
      })

      await h.batchRetryHistory()

      expect(mocks.post).toHaveBeenCalledWith('/ai/history/batch-retry', { ids: [3] })
      expect(mocks.message.success).toHaveBeenCalledWith('已将 1 个素材加入分析队列（任务 #10）')
      expect(mocks.requestAndNotify).toHaveBeenCalledWith(
        '批量重试已启动',
        expect.objectContaining({ tag: 'batch-retry' }),
      )
      expect(mocks.loadQueue).toHaveBeenCalled()
      expect(mocks.loadAnalysisTasks).toHaveBeenCalled()
      expect(mocks.syncActiveTask).toHaveBeenCalled()
      expect(h.selectedHistoryIds.value.size).toBe(0)
    })

    it('批量重试 count=0：只提示，不弹「已启动」通知、不刷新任务轮询', async () => {
      const h = setup()
      h.history.value = [historyItem({ id: 3 })] as never
      h.selectedHistoryIds.value = new Set([3])
      mocks.post.mockResolvedValue({ data: { message: '没有可重试的素材', count: 0 } })

      await h.batchRetryHistory()

      expect(mocks.message.warning).toHaveBeenCalledWith('没有可重试的素材')
      expect(mocks.requestAndNotify).not.toHaveBeenCalled()
      expect(mocks.loadAnalysisTasks).not.toHaveBeenCalled()
      expect(mocks.syncActiveTask).not.toHaveBeenCalled()
    })

    it('批量操作失败给出对应错误文案', async () => {
      const h = setup()
      h.history.value = [historyItem({ id: 1 })] as never
      h.selectedHistoryIds.value = new Set([1])
      // 用「无 detail 无 message」的异常，验证回退到操作名文案
      mocks.post.mockRejectedValue(null)

      await h.batchDeleteHistory()
      await h.batchRetryHistory()

      expect(mocks.message.error).toHaveBeenNthCalledWith(
        1,
        expect.stringContaining('批量删除失败'),
      )
      expect(mocks.message.error).toHaveBeenNthCalledWith(
        2,
        expect.stringContaining('批量重试失败'),
      )
    })

    it('单条删除/应用标签/移入垃圾桶成功后刷新', async () => {
      const h = setup()

      await h.deleteLog(5)
      await h.applyLogToMaterial(6)
      await h.deleteInspirationFromHistory('insp-9', '质量差')

      expect(mocks.del).toHaveBeenCalledWith('/ai/history/5')
      expect(mocks.post).toHaveBeenCalledWith('/ai/history/6/apply')
      expect(mocks.moveToTrash).toHaveBeenCalledWith('insp-9', '质量差')
      expect(mocks.message.success).toHaveBeenCalledWith('分析记录已删除')
      expect(mocks.message.success).toHaveBeenCalledWith('素材已移入垃圾桶（可在垃圾桶恢复）')
      expect(mocks.loadQueue).toHaveBeenCalled()
      expect(mocks.loadActiveAnalyses).toHaveBeenCalled()
    })

    it('单条操作失败转为可读错误', async () => {
      const h = setup()
      mocks.del.mockRejectedValue(new Error('500'))
      mocks.post.mockRejectedValue(new Error('500'))
      mocks.moveToTrash.mockRejectedValue(new Error('500'))

      await h.deleteLog(1)
      await h.applyLogToMaterial(1)
      await h.deleteInspirationFromHistory('insp-1')

      expect(mocks.message.error).toHaveBeenCalledTimes(3)
    })

    it('一键重试失败记录：有任务时刷新队列/任务列表并接管轮询', async () => {
      const h = setup()
      mocks.post.mockResolvedValue({
        data: { message: '已将 2 个素材加入分析队列（任务 #11）', count: 2, task_id: 11 },
      })
      const promise = h.retryAllFailed()
      expect(h.retryingAll.value).toBe(true)
      await promise

      expect(h.retryingAll.value).toBe(false)
      expect(mocks.post).toHaveBeenCalledWith('/ai/retry-all-failed')
      expect(mocks.requestAndNotify).toHaveBeenCalledWith(
        '失败重试已启动',
        expect.objectContaining({ tag: 'retry-failed' }),
      )
      expect(mocks.loadQueue).toHaveBeenCalled()
      expect(mocks.loadAnalysisTasks).toHaveBeenCalled()
      expect(mocks.syncActiveTask).toHaveBeenCalled()
    })

    it('一键重试 count=0：info 提示，不弹「已启动」通知、不接管轮询', async () => {
      const h = setup()
      mocks.post.mockResolvedValue({ data: { message: '没有失败的记录', count: 0 } })

      await h.retryAllFailed()

      expect(mocks.message.info).toHaveBeenCalledWith('没有失败的记录')
      expect(mocks.requestAndNotify).not.toHaveBeenCalled()
      expect(mocks.loadAnalysisTasks).not.toHaveBeenCalled()
      expect(mocks.syncActiveTask).not.toHaveBeenCalled()
      expect(h.retryingAll.value).toBe(false)
    })

    it('清空失败记录：期间 clearingFailed 为 true，失败也复位', async () => {
      const h = setup()
      const promise = h.deleteAllFailed()
      expect(h.clearingFailed.value).toBe(true)
      await promise

      expect(h.clearingFailed.value).toBe(false)
      expect(mocks.del).toHaveBeenCalledWith('/ai/history/failed/all')
      expect(mocks.loadQueue).toHaveBeenCalled()

      mocks.del.mockRejectedValue(null)
      await h.deleteAllFailed()
      expect(h.clearingFailed.value).toBe(false)
      expect(mocks.message.error).toHaveBeenCalledWith(expect.stringContaining('清空失败'))
    })
  })

  describe('导出 CSV', () => {
    it('按当前筛选导出并触发下载', async () => {
      const h = setup()
      h.historyFilter.value = 'failed'
      h.historySearchId.value = 'insp-1'
      const blob = new Blob(['a,b'], { type: 'text/csv' })
      mocks.get.mockResolvedValue({ data: blob })
      const createObjectURL = vi.fn(() => 'blob:mock')
      const revokeObjectURL = vi.fn()
      vi.stubGlobal('URL', { createObjectURL, revokeObjectURL })
      const click = vi.fn()
      const realCreate = document.createElement.bind(document)
      const createSpy = vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
        const el = realCreate(tag) as HTMLAnchorElement
        if (tag === 'a') el.click = click
        return el
      })

      try {
        vi.useFakeTimers()
        await h.exportHistoryCsv()

        expect(mocks.get).toHaveBeenCalledWith('/ai/history/export', {
          params: { status: 'failed', inspiration_id: 'insp-1' },
          responseType: 'blob',
        })
        expect(createObjectURL).toHaveBeenCalled()
        expect(click).toHaveBeenCalled()
        expect(revokeObjectURL).not.toHaveBeenCalled()
        vi.advanceTimersByTime(1000)
        expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock')
        expect(mocks.message.success).toHaveBeenCalledWith('已导出 CSV')
        expect(mocks.message.warning).not.toHaveBeenCalled()
      } finally {
        createSpy.mockRestore()
        vi.unstubAllGlobals()
        vi.useRealTimers()
      }
    })

    it('导出时日期筛选同样发送带时区 ISO', async () => {
      const h = setup()
      h.historyStartDate.value = new Date(2026, 0, 5).getTime()
      h.historyEndDate.value = new Date(2026, 0, 5).getTime()
      const blob = new Blob(['a,b'], { type: 'text/csv' })
      mocks.get.mockResolvedValue({ data: blob })
      vi.stubGlobal('URL', { createObjectURL: vi.fn(() => 'blob:mock'), revokeObjectURL: vi.fn() })
      const realCreate = document.createElement.bind(document)
      const createSpy = vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
        const el = realCreate(tag) as HTMLAnchorElement
        if (tag === 'a') el.click = vi.fn()
        return el
      })

      try {
        await h.exportHistoryCsv()

        const call = mocks.get.mock.calls.find((c) => c[0] === '/ai/history/export')
        expect(call?.[1]?.params).toEqual({
          start_date: new Date(2026, 0, 5, 0, 0, 0, 0).toISOString(),
          end_date: new Date(2026, 0, 5, 23, 59, 59, 999).toISOString(),
        })
      } finally {
        createSpy.mockRestore()
        vi.unstubAllGlobals()
      }
    })

    it('筛选结果超过 10000 条时提示只导出前 10000 条', async () => {
      const h = setup()
      h.historyTotal.value = 10001
      const blob = new Blob(['a,b'], { type: 'text/csv' })
      mocks.get.mockResolvedValue({ data: blob })
      vi.stubGlobal('URL', { createObjectURL: vi.fn(() => 'blob:mock'), revokeObjectURL: vi.fn() })
      const realCreate = document.createElement.bind(document)
      const createSpy = vi.spyOn(document, 'createElement').mockImplementation((tag: string) => {
        const el = realCreate(tag) as HTMLAnchorElement
        if (tag === 'a') el.click = vi.fn()
        return el
      })

      try {
        await h.exportHistoryCsv()

        expect(mocks.message.warning).toHaveBeenCalledWith(
          '当前筛选结果超过 10000 条，CSV 仅导出前 10000 条',
        )
      } finally {
        createSpy.mockRestore()
        vi.unstubAllGlobals()
      }
    })

    it('导出失败提示错误', async () => {
      const h = setup()
      mocks.get.mockRejectedValue(null)

      await h.exportHistoryCsv()

      expect(mocks.message.error).toHaveBeenCalledWith(expect.stringContaining('导出失败'))
    })
  })
})
