/** services/api.ts（补缺）：f2 采集、任务契约/暂停恢复、应用更新、评分与出图提交。
 *
 * 既有 `api.requests.test.ts` 覆盖出图批次/合集/人物/向量；这里补 12-11 前后新增但
 * 尚未有契约测试的接口函数——重点是路径/参数形状与「后端缺字段 / 404 / 500」时的兜底，
 * 避免页面拿到 undefined 或把失败误当成功。
 */

import {
  apiClient,
  fetchAppRelease,
  fetchF2Collects,
  fetchF2Status,
  fetchGenerateModelSpecs,
  fetchTaskMeta,
  pauseTask,
  rateInspiration,
  resumeTask,
  submitF2CollectionImport,
  submitGenerateRun,
  type GenerateRunInput,
} from '../services/api'

afterEach(() => {
  jest.restoreAllMocks()
})

const RUN_INPUT: GenerateRunInput = {
  kind: 't2i',
  prompt: '白色连衣裙',
  width: 1024,
  height: 1024,
  steps: 8,
  count: 2,
  model_key: 'z_image_int8',
}

describe('f2 采集接口', () => {
  it('fetchF2Collects 打 GET /scraper/f2-collects，并用 normalizeCollects 归一缺省字段', async () => {
    const get = jest.spyOn(apiClient, 'get').mockResolvedValue({
      data: {
        folders: [
          { id: '111', name: 'JK 合集', total: '5' },
          { id: 222, name: '通勤穿搭' },
        ],
        cookie_source: '/data/f2/cookies.json',
      },
    })

    const result = await fetchF2Collects()

    expect(get).toHaveBeenCalledWith('/scraper/f2-collects')
    expect(result).toEqual({
      folders: [
        { id: '111', name: 'JK 合集', total: 5 },
        { id: '222', name: '通勤穿搭', total: 0 },
      ],
      total_folders: 2,
      total_works: 5,
      cookie_source: '/data/f2/cookies.json',
    })
  })

  it('fetchF2Collects 后端返回 null 时给空清单，不抛错', async () => {
    jest.spyOn(apiClient, 'get').mockResolvedValue({ data: null })

    await expect(fetchF2Collects()).resolves.toEqual({
      folders: [],
      total_folders: 0,
      total_works: 0,
      cookie_source: null,
    })
  })

  it('fetchF2Status 打 GET /scraper/f2-status；null 响应退化为空对象', async () => {
    const get = jest
      .spyOn(apiClient, 'get')
      .mockResolvedValueOnce({ data: { available: true, 每日自动获取: false } })
      .mockResolvedValueOnce({ data: null })

    await expect(fetchF2Status()).resolves.toEqual({ available: true, 每日自动获取: false })
    await expect(fetchF2Status()).resolves.toEqual({})
    expect(get).toHaveBeenNthCalledWith(1, '/scraper/f2-status')
  })

  it('submitF2CollectionImport 用 query 提交逗号串（不走 body），空白 id 被剔除', async () => {
    const post = jest.spyOn(apiClient, 'post').mockResolvedValue({ data: { task_id: 88 } })

    const result = await submitF2CollectionImport([' 111 ', '222', ''])

    expect(result).toEqual({ task_id: 88 })
    expect(post).toHaveBeenCalledWith('/scraper/f2-import', undefined, {
      params: { mode: 'collection', collect_ids: '111,222', fetch: true },
    })
  })

  it('submitF2CollectionImport 空选择直接拒绝，不发请求（防止整棵收藏目录被平铺）', async () => {
    const post = jest.spyOn(apiClient, 'post').mockResolvedValue({ data: {} })

    await expect(submitF2CollectionImport(['', '   '])).rejects.toThrow('请至少选择一个收藏夹')
    expect(post).not.toHaveBeenCalled()
  })

  it('submitF2CollectionImport 响应为 null 时返回空对象', async () => {
    jest.spyOn(apiClient, 'post').mockResolvedValue({ data: null })

    await expect(submitF2CollectionImport(['111'])).resolves.toEqual({})
  })
})

describe('任务契约与暂停/恢复', () => {
  it('fetchTaskMeta 打 GET /tasks/types（不是 /tasks/meta），只取 pausable 白名单', async () => {
    const get = jest.spyOn(apiClient, 'get').mockResolvedValue({
      data: {
        types: ['f2_import', 'vector_backfill'],
        pausable: ['f2_import', 'vector_backfill'],
        cancelable: ['f2_import'],
        gpu_exclusive: ['vector_backfill'],
      },
    })

    await expect(fetchTaskMeta()).resolves.toEqual({
      pausable: ['f2_import', 'vector_backfill'],
    })
    expect(get).toHaveBeenCalledWith('/tasks/types')
  })

  it('fetchTaskMeta 在 pausable 缺失/非数组/响应为 null 时给空数组', async () => {
    const get = jest
      .spyOn(apiClient, 'get')
      .mockResolvedValueOnce({ data: {} })
      .mockResolvedValueOnce({ data: { pausable: 'f2_import' } })
      .mockResolvedValueOnce({ data: null })

    await expect(fetchTaskMeta()).resolves.toEqual({ pausable: [] })
    await expect(fetchTaskMeta()).resolves.toEqual({ pausable: [] })
    await expect(fetchTaskMeta()).resolves.toEqual({ pausable: [] })
    expect(get).toHaveBeenCalledTimes(3)
  })

  it('pauseTask / resumeTask 分别 POST /tasks/{id}/pause 与 /resume', async () => {
    const post = jest.spyOn(apiClient, 'post').mockResolvedValue({ data: {} })

    await expect(pauseTask(7)).resolves.toBeUndefined()
    await expect(resumeTask(7)).resolves.toBeUndefined()

    expect(post).toHaveBeenNthCalledWith(1, '/tasks/7/pause')
    expect(post).toHaveBeenNthCalledWith(2, '/tasks/7/resume')
  })
})

describe('应用内更新接口', () => {
  it('fetchAppRelease 打 GET /app/release 并返回发布信息', async () => {
    const get = jest.spyOn(apiClient, 'get').mockResolvedValue({
      data: {
        version: '0.11.0',
        version_code: 36,
        download_url: '/api/app/download?version=0.11.0',
        apk_available: false,
        notes: null,
        released_at: null,
      },
    })

    await expect(fetchAppRelease()).resolves.toMatchObject({
      version: '0.11.0',
      version_code: 36,
      apk_available: false,
    })
    expect(get).toHaveBeenCalledWith('/app/release')
  })

  it('fetchAppRelease：404 / 缺 version_code / 响应 null 都返回 null（按无更新处理）', async () => {
    const get = jest
      .spyOn(apiClient, 'get')
      .mockRejectedValueOnce(Object.assign(new Error('Not Found'), { response: { status: 404 } }))
      .mockResolvedValueOnce({ data: { version: '0.11.0', version_code: '36' } })
      .mockResolvedValueOnce({ data: null })

    await expect(fetchAppRelease()).resolves.toBeNull()
    await expect(fetchAppRelease()).resolves.toBeNull()
    await expect(fetchAppRelease()).resolves.toBeNull()
  })

  it('fetchAppRelease：500 与网络错误继续抛出（不能静默当成无更新）', async () => {
    const get = jest
      .spyOn(apiClient, 'get')
      .mockRejectedValueOnce(
        Object.assign(new Error('服务器错误'), { response: { status: 500 } }),
      )
      .mockRejectedValueOnce(new Error('Network Error'))

    await expect(fetchAppRelease()).rejects.toThrow('服务器错误')
    await expect(fetchAppRelease()).rejects.toThrow('Network Error')
    expect(get).toHaveBeenCalledTimes(2)
  })
})

describe('出图档位详情缓存', () => {
  it('fetchGenerateModelSpecs 会话内只请求一次；缺 limits 字段时用默认上限', async () => {
    const get = jest.spyOn(apiClient, 'get').mockResolvedValue({
      data: { items: [{ key: 'a', label: 'A' }], limits: {} },
    })

    const first = await fetchGenerateModelSpecs()
    expect(first.items).toEqual([{ key: 'a', label: 'A' }])
    expect(first.limits).toEqual({ max_count: 4, max_pixels: 1024 * 1024, max_steps: 50 })
    expect(get).toHaveBeenCalledWith('/generate/models')

    // 第二次命中模块级缓存，不再请求（切档位/进候选页不用重复拉）
    await fetchGenerateModelSpecs()
    expect(get).toHaveBeenCalledTimes(1)
  })
})

describe('评分与出图提交', () => {
  it('rateInspiration 把评分钳制到 0~5 并取整后 PATCH 到 /inspirations/{id}', async () => {
    const patch = jest.spyOn(apiClient, 'patch').mockResolvedValue({ data: {} })

    await rateInspiration('i1', 4.6)
    expect(patch).toHaveBeenLastCalledWith('/inspirations/i1', { rating: 5 })

    await rateInspiration('i1', 3.2)
    expect(patch).toHaveBeenLastCalledWith('/inspirations/i1', { rating: 3 })

    await rateInspiration('i1', -2)
    expect(patch).toHaveBeenLastCalledWith('/inspirations/i1', { rating: 0 })

    await rateInspiration('i1', 99)
    expect(patch).toHaveBeenLastCalledWith('/inspirations/i1', { rating: 5 })
  })

  it('submitGenerateRun 打 POST /generate/runs 并透传 run_id/task_id/seed', async () => {
    const post = jest.spyOn(apiClient, 'post').mockResolvedValue({
      data: { run_id: 205, task_id: 980, seed: 42 },
    })

    await expect(submitGenerateRun(RUN_INPUT)).resolves.toEqual({
      run_id: 205,
      task_id: 980,
      seed: 42,
    })
    expect(post).toHaveBeenCalledWith('/generate/runs', RUN_INPUT)
  })

  it('submitGenerateRun：后端没返回 run_id（null/0）时抛中文错误，避免跳 /generate/undefined', async () => {
    const post = jest
      .spyOn(apiClient, 'post')
      .mockResolvedValueOnce({ data: null })
      .mockResolvedValueOnce({ data: { run_id: 0 } })

    await expect(submitGenerateRun(RUN_INPUT)).rejects.toThrow(
      '提交失败：后端没有返回批次 id',
    )
    await expect(submitGenerateRun(RUN_INPUT)).rejects.toThrow(
      '提交失败：后端没有返回批次 id',
    )
    expect(post).toHaveBeenCalledTimes(2)
  })
})
