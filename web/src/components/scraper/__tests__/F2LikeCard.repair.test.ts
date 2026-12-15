/**
 * 采集我的列表（`F2LikeCard`）的「检测并修复」收藏夹链路：12-11 新增。
 *
 * 按钮调用 `repairCollects()` 后按诊断结果给反馈：
 * - 链路正常（ok）→ 成功提示「检测到 N 个收藏夹」；
 * - 有问题 → 警告提示 issues + next_steps（两者都拼进去）；
 * - 无问题描述 → 回退「未知问题」；无 next_steps 时不留多余分隔符；
 * - 接口失败（repairCollects 返回 null）→ 不重复提示（错误已由 composable 弹过）。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue, { Message } from '@arco-design/web-vue'
import { __resetF2ImportStateForTests } from '@/composables/useF2Import'
import F2LikeCard from '../F2LikeCard.vue'

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: mocks }))

function makeStatus(over: Record<string, unknown> = {}) {
  return {
    available: true,
    reason: '',
    authors: 0,
    unknown_authors: [],
    f2_dir: 'C:/f2',
    root: 'C:/f2/Download/douyin/post',
    like_root: 'C:/f2/Download/douyin/like',
    like_user: 'https://www.douyin.com/user/MS4wLjABAAAAme',
    like_available: true,
    like_reason: '',
    collect_root: 'C:/f2/Download/douyin/collection',
    collect_available: true,
    collect_reason: '',
    like_max_counts: 200,
    fetch_since_days: 14,
    auto: {
      enabled: false,
      interval_hours: 24,
      skip_live: false,
      available: true,
      reason: '',
      authors: 0,
      last_task_at: null,
      next_due_at: null,
      running_task_id: null,
      running: null,
    },
    ...over,
  }
}

async function mountCard() {
  mocks.get.mockImplementation((url: string) =>
    Promise.resolve({
      data:
        url === '/scraper/f2-collects'
          ? { folders: [], total_folders: 0, total_works: 0, cookie_source: 'conf/app.yaml' }
          : makeStatus(),
    }),
  )
  // 「检测并修复」入口只在收藏模式渲染（收藏夹链路属于收藏模式）
  const wrapper = mount(F2LikeCard, {
    props: { mode: 'collection' },
    global: { plugins: [ArcoVue], stubs: { F2CookieRefresh: true } },
  })
  await flushPromises()
  return wrapper
}

async function clickRepair(wrapper: Awaited<ReturnType<typeof mountCard>>) {
  const button = wrapper.findAll('button').find((b) => b.text().includes('检测并修复'))
  expect(button, '卡片应提供「检测并修复」按钮').toBeTruthy()
  await button!.trigger('click')
  await flushPromises()
}

describe('F2LikeCard 收藏夹链路检测与修复', () => {
  let successSpy: ReturnType<typeof vi.spyOn>
  let warningSpy: ReturnType<typeof vi.spyOn>
  let errorSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    vi.clearAllMocks()
    __resetF2ImportStateForTests()
    localStorage.clear()
    successSpy = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    warningSpy = vi.spyOn(Message, 'warning').mockImplementation((() => {}) as never)
    errorSpy = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('链路正常：POST 修复接口并提示检测到的收藏夹数量', async () => {
    mocks.post.mockResolvedValueOnce({
      data: {
        ok: true,
        state: 'ok',
        folders_count: 5,
        issues: [],
        next_steps: [],
        cookie_source: 'conf/app.yaml',
        cookie_len: 100,
        cookie_fields: 10,
        has_sessionid: true,
      },
    })
    const wrapper = await mountCard()

    await clickRepair(wrapper)

    expect(mocks.post).toHaveBeenCalledWith('/scraper/f2-collects/repair')
    expect(successSpy).toHaveBeenCalledWith('收藏夹接口正常：检测到 5 个收藏夹')
    expect(warningSpy).not.toHaveBeenCalled()
  })

  it('存在问题：警告同时带 issues 与 next_steps（提示去重新登录 f2）', async () => {
    mocks.post.mockResolvedValueOnce({
      data: {
        ok: false,
        state: 'cookie_expired',
        folders_count: 0,
        issues: ['Cookie 已过期', '缺少 sessionid'],
        next_steps: ['重新登录 f2', '重新获取 Cookie'],
        cookie_source: 'conf/app.yaml',
        cookie_len: 12,
        cookie_fields: 1,
        has_sessionid: false,
      },
    })
    const wrapper = await mountCard()

    await clickRepair(wrapper)

    expect(warningSpy).toHaveBeenCalledWith(
      '收藏夹检测发现问题：Cookie 已过期；缺少 sessionid；重新登录 f2；重新获取 Cookie',
    )
    expect(successSpy).not.toHaveBeenCalled()
  })

  it('issues 与 next_steps 都为空：回退「未知问题」且不拼多余分隔符', async () => {
    mocks.post.mockResolvedValueOnce({
      data: {
        ok: false,
        state: 'unknown',
        folders_count: 0,
        issues: [],
        next_steps: [],
        cookie_source: '',
        cookie_len: 0,
        cookie_fields: 0,
        has_sessionid: false,
      },
    })
    const wrapper = await mountCard()

    await clickRepair(wrapper)

    expect(warningSpy).toHaveBeenCalledWith('收藏夹检测发现问题：未知问题')
  })

  it('检测接口失败：composable 已提示错误，卡片不再重复弹成功/警告', async () => {
    mocks.post.mockRejectedValueOnce({ response: { data: { detail: 'f2 未安装' } } })
    const wrapper = await mountCard()

    await clickRepair(wrapper)

    expect(errorSpy).toHaveBeenCalledWith('f2 未安装')
    expect(successSpy).not.toHaveBeenCalledWith(expect.stringContaining('收藏夹接口正常'))
    expect(warningSpy).not.toHaveBeenCalled()
  })
})
