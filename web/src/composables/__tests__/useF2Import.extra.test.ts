/**
 * F2 一键获取（`useF2Import`）**补缺用例**：收藏夹链路诊断、点赞翻页条数、并发保护与竞态。
 *
 * 既有测试覆盖了状态/清单读取、提交参数与自动获取设置；本文件补 12-11 新增的：
 *
 * - `repairCollects`：检测/修复收藏夹扫描链路（区分 Cookie 失效与确实无收藏夹），
 *   含进行中防重复与失败提示；
 * - `setLikeMaxCounts`：保存点赞翻页条数（收窄翻页范围），含并发保护与失败回退；
 * - `setLikeUser` / `setAuto` / `loadAuthors` / `scanCollects` 的并发保护与
 *   「静默刷新失败保留旧数据」等边界。
 */

import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { Message } from '@arco-design/web-vue'
import { useF2Import, __resetF2ImportStateForTests, type F2AutoStatus } from '../useF2Import'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

const AUTO: F2AutoStatus = {
  enabled: false,
  mode: 'post',
  interval_hours: 24,
  skip_live: false,
  available: true,
  reason: '可增量下载',
  like_available: false,
  like_reason: '未配置',
  collection_unsupported: false,
  authors: 21,
  last_task_at: null,
  next_due_at: null,
  running_task_id: null,
  running: null,
}

const BASE_STATUS = {
  available: true,
  reason: '可增量下载',
  authors: 21,
  unknown_authors: [],
  f2_dir: 'C:/f2',
  root: 'C:/f2/post',
  like_root: 'C:/f2/like',
  collect_root: 'C:/f2/collect',
  like_user: '',
  like_available: false,
  like_reason: '未配置',
  collect_available: false,
  collect_reason: '未配置',
  profiles_available: false,
  profiles_reason: '未检测到 f2',
  like_max_counts: 200,
  fetch_since_days: 14,
  auto: AUTO,
}

/** 每次返回全新对象：composable 会就地更新 status.auto，共享常量会串味 */
function makeStatus(auto: Partial<F2AutoStatus> = {}, extra: Partial<typeof BASE_STATUS> = {}) {
  return { ...BASE_STATUS, ...extra, auto: { ...AUTO, ...auto } }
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

const DIAGNOSIS = {
  state: 'cookie_expired',
  ok: false,
  cookie_source: 'conf/app.yaml',
  cookie_len: 12,
  cookie_fields: 1,
  has_sessionid: false,
  folders_count: 0,
  issues: ['Cookie 已过期'],
  next_steps: ['重新登录 f2'],
}

describe('useF2Import 补缺', () => {
  let warnSpy: MockInstance
  let errorSpy: MockInstance
  let successSpy: MockInstance

  beforeEach(() => {
    vi.clearAllMocks()
    __resetF2ImportStateForTests()
    warnSpy = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    errorSpy = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    successSpy = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('repairCollects 收藏夹链路诊断', () => {
    it('成功：POST 修复接口并原样返回诊断结果；收集期间 collectRepairing 为 true', async () => {
      const pending = deferred<{ data: typeof DIAGNOSIS }>()
      mocks.post.mockReturnValueOnce(pending.promise)
      const { repairCollects, collectRepairing } = useF2Import()

      const promise = repairCollects()
      expect(collectRepairing.value).toBe(true)

      pending.resolve({ data: DIAGNOSIS })
      const result = await promise

      expect(collectRepairing.value).toBe(false)
      expect(mocks.post).toHaveBeenCalledWith('/scraper/f2-collects/repair')
      expect(result).toEqual(DIAGNOSIS)
      expect(result?.state).toBe('cookie_expired')
      expect(result?.next_steps).toContain('重新登录 f2')
    })

    it('进行中重复点击被拦截：返回 null 且不重复请求', async () => {
      const pending = deferred<{ data: typeof DIAGNOSIS }>()
      mocks.post.mockReturnValueOnce(pending.promise)
      const { repairCollects, collectRepairing } = useF2Import()

      const first = repairCollects()
      const second = await repairCollects()
      expect(second).toBeNull()
      expect(mocks.post).toHaveBeenCalledTimes(1)

      pending.resolve({ data: DIAGNOSIS })
      await first
      expect(collectRepairing.value).toBe(false)
      // 结束后可再次诊断
      mocks.post.mockResolvedValueOnce({ data: { ...DIAGNOSIS, state: 'ok', ok: true } })
      const third = await repairCollects()
      expect(third?.state).toBe('ok')
      expect(mocks.post).toHaveBeenCalledTimes(2)
    })

    it('失败：透出后端文案并返回 null，loading 复位（可重试）', async () => {
      mocks.post.mockRejectedValueOnce({ response: { data: { detail: 'f2 未安装' } } })
      const { repairCollects, collectRepairing } = useF2Import()

      const result = await repairCollects()

      expect(result).toBeNull()
      expect(errorSpy).toHaveBeenCalledWith('f2 未安装')
      expect(collectRepairing.value).toBe(false)
    })

    it('失败且无后端文案：回退「收藏夹检测失败」', async () => {
      mocks.post.mockRejectedValueOnce(null)
      const { repairCollects } = useF2Import()

      expect(await repairCollects()).toBeNull()
      expect(errorSpy).toHaveBeenCalledWith('收藏夹检测失败')
    })
  })

  describe('setLikeMaxCounts 点赞翻页条数', () => {
    it('成功：PUT 参数（含 persist）、回写 like_max_counts，并返回 true', async () => {
      mocks.get.mockResolvedValueOnce({ data: makeStatus() })
      mocks.put.mockResolvedValueOnce({
        data: { message: '已保存点赞翻页条数', like_max_counts: 50 },
      })
      const { loadStatus, setLikeMaxCounts, status, likeMaxSaving } = useF2Import()
      await loadStatus()

      const ok = await setLikeMaxCounts(50)

      expect(ok).toBe(true)
      expect(mocks.put).toHaveBeenCalledWith('/scraper/f2-like-max-counts', null, {
        params: { max_counts: 50, persist: true },
      })
      expect(status.value?.like_max_counts).toBe(50)
      expect(successSpy).toHaveBeenCalledWith('已保存点赞翻页条数')
      expect(likeMaxSaving.value).toBe(false)
    })

    it('persist=false 时透传；回包无 message 时回退「已保存」；status 为空也不崩', async () => {
      mocks.put.mockResolvedValueOnce({ data: { message: '', like_max_counts: 0 } })
      const { setLikeMaxCounts, status } = useF2Import()

      const ok = await setLikeMaxCounts(0, false)

      expect(ok).toBe(true)
      expect(mocks.put).toHaveBeenCalledWith('/scraper/f2-like-max-counts', null, {
        params: { max_counts: 0, persist: false },
      })
      expect(successSpy).toHaveBeenCalledWith('已保存')
      expect(status.value).toBeNull()
    })

    it('失败：透出后端文案并返回 false，不改本地旧值', async () => {
      mocks.get.mockResolvedValueOnce({ data: makeStatus() })
      mocks.put.mockRejectedValueOnce({ response: { data: { detail: '参数越界' } } })
      const { loadStatus, setLikeMaxCounts, status } = useF2Import()
      await loadStatus()

      const ok = await setLikeMaxCounts(999)

      expect(ok).toBe(false)
      expect(errorSpy).toHaveBeenCalledWith('参数越界')
      expect(status.value?.like_max_counts).toBe(200)
    })

    it('保存进行中重复调用被拦截：返回 false 且不重复请求', async () => {
      const pending = deferred<{ data: { message: string; like_max_counts: number } }>()
      mocks.put.mockReturnValueOnce(pending.promise)
      const { setLikeMaxCounts, likeMaxSaving } = useF2Import()

      const first = setLikeMaxCounts(30)
      expect(likeMaxSaving.value).toBe(true)
      const second = await setLikeMaxCounts(40)
      expect(second).toBe(false)
      expect(mocks.put).toHaveBeenCalledTimes(1)

      pending.resolve({ data: { message: '', like_max_counts: 30 } })
      await first
      expect(likeMaxSaving.value).toBe(false)
    })
  })

  describe('其他并发保护与静默刷新', () => {
    it('setLikeUser 进行中重复调用被拦截', async () => {
      const pending = deferred<{ data: { message: string; like_user: string } }>()
      mocks.put.mockReturnValueOnce(pending.promise)
      const { setLikeUser, likeUserSaving } = useF2Import()

      const first = setLikeUser('MS4w')
      expect(likeUserSaving.value).toBe(true)
      expect(await setLikeUser('MS4w2')).toBe(false)
      expect(mocks.put).toHaveBeenCalledTimes(1)

      mocks.get.mockResolvedValueOnce({ data: makeStatus() })
      pending.resolve({ data: { message: '', like_user: 'https://www.douyin.com/user/MS4w' } })
      await first
      expect(likeUserSaving.value).toBe(false)
      expect(successSpy).toHaveBeenCalledWith('已保存')
    })

    it('setLikeUser 首次加载失败（status=null）也回读状态补齐可用性', async () => {
      mocks.put.mockResolvedValueOnce({
        data: { message: '已保存', like_user: 'https://www.douyin.com/user/MS4w' },
      })
      mocks.get.mockResolvedValueOnce({
        data: makeStatus(
          {},
          { like_available: true, like_user: 'https://www.douyin.com/user/MS4w' },
        ),
      })
      const { setLikeUser, status } = useF2Import()
      expect(status.value).toBeNull()

      const ok = await setLikeUser('MS4w')

      expect(ok).toBe(true)
      expect(mocks.get).toHaveBeenCalledWith('/scraper/f2-status')
      expect(status.value?.like_available).toBe(true)
    })

    it('setAuto 进行中重复调用被拦截', async () => {
      const pending = deferred<{ data: { message: string; auto: F2AutoStatus } }>()
      mocks.put.mockReturnValueOnce(pending.promise)
      const { setAuto, autoSaving } = useF2Import()

      const first = setAuto({ enabled: true })
      expect(autoSaving.value).toBe(true)
      expect(await setAuto({ enabled: false })).toBe(false)
      expect(mocks.put).toHaveBeenCalledTimes(1)

      pending.resolve({ data: { message: '已开启', auto: { ...AUTO, enabled: true } } })
      await first
      expect(autoSaving.value).toBe(false)
    })

    it('loadAuthors 并发：旧响应不覆盖新清单', async () => {
      const oldReq = deferred<{ data: Record<string, unknown> }>()
      const newReq = deferred<{ data: Record<string, unknown> }>()
      mocks.get.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise)
      const { loadAuthors, f2Authors } = useF2Import()

      const p1 = loadAuthors()
      const p2 = loadAuthors()
      newReq.resolve({ data: { registered: [{ nickname: '新清单' }], unknown: [] } })
      await p2
      oldReq.resolve({ data: { registered: [{ nickname: '旧清单' }], unknown: [] } })
      await p1

      expect(f2Authors.value?.registered[0].nickname).toBe('新清单')
      const { authorsLoading } = useF2Import()
      expect(authorsLoading.value).toBe(false)
    })

    it('loadAuthors 静默失败：保留旧清单且不弹 toast', async () => {
      mocks.get
        .mockResolvedValueOnce({ data: { registered: [{ nickname: '旧清单' }], unknown: [] } })
        .mockRejectedValueOnce(new Error('网络抖动'))
      const { loadAuthors, f2Authors } = useF2Import()
      await loadAuthors()
      const before = f2Authors.value

      await loadAuthors({ silent: true })

      expect(f2Authors.value).toBe(before)
      expect(warnSpy).not.toHaveBeenCalled()
      expect(f2Authors.value?.registered[0].nickname).toBe('旧清单')
    })

    it('scanCollects 并发：旧请求迟到不覆盖新清单、也不复位 scanning', async () => {
      const oldReq = deferred<{ data: Record<string, unknown> }>()
      const newReq = deferred<{ data: Record<string, unknown> }>()
      mocks.get.mockReturnValueOnce(oldReq.promise).mockReturnValueOnce(newReq.promise)
      const { scanCollects, collectFolders, collectScanning } = useF2Import()

      const p1 = scanCollects()
      const p2 = scanCollects()
      newReq.resolve({
        data: {
          folders: [{ id: '222', name: '新夹', total: 2 }],
          total_folders: 1,
          total_works: 2,
        },
      })
      await p2
      expect(collectFolders.value?.folders[0].name).toBe('新夹')
      expect(collectScanning.value).toBe(false)

      oldReq.resolve({
        data: {
          folders: [{ id: '111', name: '旧夹', total: 9 }],
          total_folders: 1,
          total_works: 9,
        },
      })
      // 旧响应被忽略：仍返回当前缓存的新清单
      const staleResult = await p1
      expect(staleResult?.folders[0].name).toBe('新夹')
      expect(collectFolders.value?.folders[0].name).toBe('新夹')
      expect(collectScanning.value).toBe(false)
    })

    it('scanCollects 过期请求失败被忽略：不清空新清单、不弹错误', async () => {
      const oldReq = deferred<{ data: Record<string, unknown> }>()
      mocks.get.mockReturnValueOnce(oldReq.promise).mockResolvedValueOnce({
        data: {
          folders: [{ id: '222', name: '新夹', total: 2 }],
          total_folders: 1,
          total_works: 2,
        },
      })
      const { scanCollects, collectFolders } = useF2Import()

      const p1 = scanCollects()
      await scanCollects()
      oldReq.reject(new Error('旧请求失败'))
      await p1

      expect(errorSpy).not.toHaveBeenCalled()
      expect(collectFolders.value?.folders[0].name).toBe('新夹')
    })

    it('submit 提示文案按入口区分：全部收藏 / 我的喜欢', async () => {
      mocks.post.mockResolvedValue({ data: { task_id: 7, message: '已提交' } })
      const { submit } = useF2Import()

      await submit({ fetch: true, mode: 'collection', allow_all_collect: true })
      expect(successSpy).toHaveBeenLastCalledWith('已提交「一键下载全部收藏」任务，进度见任务中心')

      await submit({ fetch: true, mode: 'like' })
      expect(successSpy).toHaveBeenLastCalledWith('已提交「采集我的喜欢」任务，进度见任务中心')
    })
  })
})
