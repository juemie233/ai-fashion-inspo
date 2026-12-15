/**
 * 人物 store（`usePersonsStore`）**补缺用例**：并发去重、过期错误、筛选透传与保存分流。
 *
 * 既有测试覆盖了基础加载、kind 分流、单次过期响应覆盖与两级排序；本文件补：
 *
 * 1. 非强制 load 在加载中直接返回（列表页滚动/筛选连点不会叠加请求）；
 * 2. 强制 load 的**过期错误**不能污染新列表，过期请求的 finally 也不能提前复位 loading；
 * 3. 加载失败要保留旧数据并清空已有错误（重试成功）；
 * 4. 模特/博主各自的默认 grouped、source/rating_min 筛选透传；
 * 5. save 按 id 分流 create/update；setPage 强制刷新；同 kind 复用同一 store 实例。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const apiMocks = vi.hoisted(() => ({
  bloggerFetch: vi.fn(),
  bloggerCreate: vi.fn(),
  bloggerUpdate: vi.fn(),
  modelFetch: vi.fn(),
  modelCreate: vi.fn(),
  modelUpdate: vi.fn(),
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: {
    fetchList: apiMocks.bloggerFetch,
    create: apiMocks.bloggerCreate,
    update: apiMocks.bloggerUpdate,
  },
  modelsApi: {
    fetchList: apiMocks.modelFetch,
    create: apiMocks.modelCreate,
    update: apiMocks.modelUpdate,
  },
}))

import { usePersonsStore } from '@/stores/persons'

function person(id: number, name: string) {
  return { id, name, platform: 'other', inspiration_count: 0 }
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

async function flush() {
  for (let i = 0; i < 4; i += 1) await Promise.resolve()
}

describe('persons store 补缺', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('非强制 load：加载中重复调用直接返回，不叠加第二次请求', async () => {
    const pending = deferred<{ items: unknown[]; total: number }>()
    apiMocks.bloggerFetch.mockReturnValueOnce(pending.promise)
    const store = usePersonsStore('blogger')

    const first = store.load()
    // 加载中：第二次非强制 load 应被去重
    await store.load()
    expect(apiMocks.bloggerFetch).toHaveBeenCalledTimes(1)
    expect(store.loading).toBe(true)

    pending.resolve({ items: [person(1, '博主甲')], total: 1 })
    await first
    expect(store.persons.map((p) => p.name)).toEqual(['博主甲'])
    expect(store.loading).toBe(false)
  })

  it('强制 load 并发：旧响应后到不覆盖新数据，旧 finally 也不提前复位 loading', async () => {
    const oldReq = deferred<{ items: unknown[]; total: number }>()
    const newReq = deferred<{ items: unknown[]; total: number }>()
    apiMocks.bloggerFetch.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise)
    const store = usePersonsStore('blogger')

    const p1 = store.load(true)
    const p2 = store.load(true)

    // 旧请求先结束：数据被丢弃，但新请求仍在途，loading 不能被它复位
    oldReq.resolve({ items: [person(1, '过期结果')], total: 9 })
    await flush()
    expect(store.persons).toEqual([])
    expect(store.loading).toBe(true)

    newReq.resolve({ items: [person(2, '最新结果')], total: 1 })
    await p2
    await p1

    expect(store.persons.map((p) => p.name)).toEqual(['最新结果'])
    expect(store.total).toBe(1)
    expect(store.loading).toBe(false)
  })

  it('过期请求失败：不写入错误，也不清空已有列表', async () => {
    const oldReq = deferred<{ items: unknown[]; total: number }>()
    const newReq = deferred<{ items: unknown[]; total: number }>()
    apiMocks.bloggerFetch.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise)
    const store = usePersonsStore('blogger')

    const p1 = store.load(true)
    const p2 = store.load(true)
    oldReq.reject(new Error('旧请求网络错误'))
    await flush()

    expect(store.error).toBeNull()
    expect(store.loading).toBe(true)

    newReq.resolve({ items: [person(3, '正常结果')], total: 1 })
    await p2
    await p1

    expect(store.error).toBeNull()
    expect(store.persons.map((p) => p.name)).toEqual(['正常结果'])
  })

  it('加载失败保留旧数据并设置错误；重试成功后清空错误', async () => {
    apiMocks.bloggerFetch
      .mockResolvedValueOnce({ items: [person(1, '旧数据')], total: 1 })
      .mockRejectedValueOnce(new Error('500'))
      .mockResolvedValueOnce({ items: [person(2, '新数据')], total: 1 })
    const store = usePersonsStore('blogger')

    await store.load(true)
    await store.load(true)
    expect(store.error).toContain('加载人物列表失败')
    // 失败不能把已有列表清掉，否则页面闪成空态
    expect(store.persons.map((p) => p.name)).toEqual(['旧数据'])

    await store.load(true)
    expect(store.error).toBeNull()
    expect(store.persons.map((p) => p.name)).toEqual(['新数据'])
  })

  it('博主默认 grouped=true、模特默认 grouped=false；空筛选项传 undefined', async () => {
    apiMocks.bloggerFetch.mockResolvedValue({ items: [], total: 0 })
    apiMocks.modelFetch.mockResolvedValue({ items: [], total: 0 })

    const blogger = usePersonsStore('blogger')
    await blogger.load(true)
    expect(apiMocks.bloggerFetch).toHaveBeenCalledWith({
      page: 1,
      size: 20,
      search: undefined,
      platform: undefined,
      source: undefined,
      sort: 'count',
      order: 'desc',
      rating_min: undefined,
      grouped: true,
    })

    const model = usePersonsStore('model')
    await model.load(true)
    expect(apiMocks.modelFetch).toHaveBeenCalledWith(
      expect.objectContaining({ grouped: false, rating_min: undefined }),
    )
  })

  it('source / ratingMin / 搜索 / 平台 / 两级排序全部透传给 API', async () => {
    apiMocks.bloggerFetch.mockResolvedValue({ items: [], total: 0 })
    const store = usePersonsStore('blogger')
    store.search = '法式'
    store.platform = 'xiaohongshu'
    store.source = 'auto_collect'
    store.ratingMin = 4.5
    store.sort = 'rating'
    store.order = 'asc'
    store.sort2 = 'count'
    store.order2 = 'asc'

    await store.load(true)

    expect(apiMocks.bloggerFetch).toHaveBeenLastCalledWith({
      page: 1,
      size: 20,
      search: '法式',
      platform: 'xiaohongshu',
      source: 'auto_collect',
      sort: 'rating',
      order: 'asc',
      sort2: 'count',
      order2: 'asc',
      rating_min: 4.5,
      grouped: true,
    })
  })

  it('setPage 写入页码并强制刷新（即便当前在加载中）', async () => {
    const first = deferred<{ items: unknown[]; total: number }>()
    apiMocks.bloggerFetch
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({ items: [person(9, '第三页')], total: 50 })
    const store = usePersonsStore('blogger')

    const p1 = store.load() // 首次请求挂起
    await store.setPage(3)

    expect(store.page).toBe(3)
    expect(apiMocks.bloggerFetch).toHaveBeenLastCalledWith(expect.objectContaining({ page: 3 }))
    expect(store.persons.map((p) => p.name)).toEqual(['第三页'])

    first.resolve({ items: [person(1, '旧第一页')], total: 1 })
    await p1
    // 第一页的迟到响应不能覆盖第三页
    expect(store.persons.map((p) => p.name)).toEqual(['第三页'])
  })

  it('save：无 id 走 create，有 id 走 update，并原样返回接口结果', async () => {
    apiMocks.bloggerCreate.mockResolvedValue({ id: 11, name: '新博主' })
    apiMocks.bloggerUpdate.mockResolvedValue({ id: 11, name: '改后博主' })
    const store = usePersonsStore('blogger')
    const body = { name: '新博主', platform: 'other' } as never

    await expect(store.save(null, body)).resolves.toEqual({ id: 11, name: '新博主' })
    expect(apiMocks.bloggerCreate).toHaveBeenCalledWith(body)
    expect(apiMocks.bloggerUpdate).not.toHaveBeenCalled()

    await expect(store.save(11, body)).resolves.toEqual({ id: 11, name: '改后博主' })
    expect(apiMocks.bloggerUpdate).toHaveBeenCalledWith(11, body)
  })

  it('同 kind 复用同一 store 实例，不同 kind 状态互不影响', async () => {
    apiMocks.bloggerFetch.mockResolvedValue({ items: [person(1, '博主')], total: 1 })
    apiMocks.modelFetch.mockResolvedValue({ items: [person(2, '模特')], total: 1 })

    const a = usePersonsStore('blogger')
    const b = usePersonsStore('blogger')
    expect(a).toBe(b)

    await a.load(true)
    expect(b.persons).toHaveLength(1)
    // 模特 store 不被博主数据污染
    const model = usePersonsStore('model')
    expect(model.persons).toEqual([])
    await model.load(true)
    expect(a.persons.map((p) => p.name)).toEqual(['博主'])
  })
})
