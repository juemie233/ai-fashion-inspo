/* eslint-disable vue/one-component-per-file -- 单文件内聚最小桩组件（任务卡/待审核 Tab），便于断言透传 props */

/**
 * 人脸扫描页（`FaceScanView`）**补缺用例**：12-11 新增的编排层行为。
 *
 * 既有测试只覆盖了 tab/URL 与基础聚合加载；本文件锁住 12-11 之后新增/修改的：
 * - 首屏先启动两个轮询再串行加载（卸载时晚到的 start 不会泄漏定时器）；
 * - 首屏加载聚类 tab 独立人物候选，且 refreshAll 同步刷新聚类分组；
 * - 任务轮询回调：非 busy 不发请求；busy 时静默刷新任务、同步聚类任务，
 *   聚类从 running/pending 落到终态时补刷分组；刷新失败不弹 toast；
 * - 「取消任务」只对 scan/match 可取消（仅聚类运行时 cancelable=false）；
 * - 聚合列表末页越界（items 空但 total 变小）回退最后一页重拉；
 * - 子服务复检的三种结果（可用 / 仍离线带原因 / 状态未知）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import ArcoVue, { Tabs } from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  fetchFaceScanResults: vi.fn(),
  fetchFaceScanTask: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
  routerReplace: vi.fn(),
  routeQuery: {} as Record<string, string>,
  loadDetail: vi.fn(),
  loadUnmatched: vi.fn(),
  loadAssignOptions: vi.fn(),
  loadFaceService: vi.fn(),
  loadClusterTask: vi.fn(),
  loadClusterGroups: vi.fn(),
  loadClusterAssignOptions: vi.fn(),
  pollOptions: [] as Array<{ intervalMs: number; callback: () => unknown }>,
  pollStart: vi.fn(),
  pollStop: vi.fn(),
  order: [] as string[],
  faceServiceStatus: null as unknown as {
    value: { reachable?: boolean; message?: string } | null
  },
  faceServiceOffline: null as unknown as { value: boolean },
  clusterTask: null as unknown as { value: { id: number; status: string } | null },
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.routeQuery }),
  useRouter: () => ({ replace: mocks.routerReplace, push: vi.fn() }),
}))

vi.mock('@/api/faceScan', () => ({
  fetchFaceScanResults: mocks.fetchFaceScanResults,
  fetchFaceScanTask: mocks.fetchFaceScanTask,
  startFaceScan: vi.fn(),
  runFaceMatch: vi.fn(),
  fetchFaceClusterTask: vi.fn(),
  startFaceCluster: vi.fn(),
  fetchFaceClusterGroups: vi.fn(),
  fetchFaceClusterDetections: vi.fn(),
  confirmFaceScan: vi.fn(),
  fetchFaceRegisterPlan: vi.fn().mockResolvedValue({
    items: [],
    summary: {
      total: 0,
      with_candidates: 0,
      no_candidates: 0,
      min_cluster_size: 3,
      min_det_score: 0.5,
    },
  }),
  registerFaceBatch: vi.fn(),
  ignoreFaceClusterGroup: vi.fn(),
  createFaceClusterPerson: vi.fn(),
}))

vi.mock('@/api/persons', () => ({
  bloggersApi: { fetchList: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
  modelsApi: { fetchList: vi.fn().mockResolvedValue({ items: [], total: 0 }) },
}))

vi.mock('@/composables/useFaceServiceStatus', async () => {
  const { ref: r } = await import('vue')
  mocks.faceServiceStatus = r(null)
  mocks.faceServiceOffline = r(false)
  return {
    useFaceServiceStatus: () => ({
      status: mocks.faceServiceStatus,
      offline: mocks.faceServiceOffline,
      load: mocks.loadFaceService,
    }),
  }
})

vi.mock('@/composables/usePolling', () => ({
  usePolling: (opts: { intervalMs: number; callback: () => unknown }) => {
    mocks.pollOptions.push(opts)
    return { start: mocks.pollStart, stop: mocks.pollStop }
  },
}))

vi.mock('@/composables/useFaceScanActions', () => ({
  useFaceScanActions: () => ({ startScan: vi.fn(), cancelTask: vi.fn(), startMatch: vi.fn() }),
}))

vi.mock('@/composables/useFaceDetailPanel', async () => {
  const { ref: r } = await import('vue')
  return {
    useFaceDetailPanel: () => ({
      detailKey: r(''),
      detailItems: r([]),
      detailPage: r(1),
      detailTotal: r(0),
      detailLoading: r(false),
      detailChecked: r(new Set<number>()),
      detailActionBusy: r(false),
      toggleDetail: vi.fn(),
      loadDetail: mocks.loadDetail,
      actOnPerson: vi.fn(),
      actOnChecked: vi.fn(),
    }),
  }
})

vi.mock('@/composables/useFaceUnmatchedAssign', async () => {
  const { ref: r } = await import('vue')
  return {
    useFaceUnmatchedAssign: () => ({
      unmatchedItems: r([]),
      unmatchedPage: r(1),
      unmatchedTotal: r(0),
      unmatchedLoading: r(false),
      unmatchedChecked: r(new Set<number>()),
      assignKind: r('blogger'),
      assignPersonId: r(null),
      assignOptions: r([]),
      assignLoading: r(false),
      assigning: r(false),
      loadUnmatched: mocks.loadUnmatched,
      loadAssignOptions: mocks.loadAssignOptions,
      assignUnmatched: vi.fn(),
    }),
  }
})

vi.mock('@/composables/useFaceClusterGroups', async () => {
  const { ref: r } = await import('vue')
  mocks.clusterTask = r(null)
  return {
    useFaceClusterGroups: () => ({
      clusterTask: mocks.clusterTask,
      clusterGroups: r([]),
      clusterTotal: r(0),
      clusterPage: r(1),
      clusterLoading: r(false),
      clustering: r(false),
      expandedGroupId: r(null),
      groupDetailItems: r([]),
      groupDetailTotal: r(0),
      groupDetailPage: r(1),
      groupDetailLoading: r(false),
      groupChecked: r(new Set<number>()),
      groupActionBusy: r(false),
      clusterAssignKind: r('blogger'),
      clusterAssignPersonId: r(null),
      clusterAssignOptions: r([]),
      clusterAssignLoading: r(false),
      loadClusterAssignOptions: mocks.loadClusterAssignOptions,
      loadClusterTask: mocks.loadClusterTask,
      startCluster: vi.fn(),
      loadClusterGroups: mocks.loadClusterGroups,
      toggleGroupDetail: vi.fn(),
      loadGroupDetail: vi.fn(),
      assignGroup: vi.fn(),
      assignCheckedGroup: vi.fn(),
      selectAllGroup: vi.fn(),
      clearGroupChecked: vi.fn(),
    }),
  }
})

vi.mock('@/utils/openInspiration', () => ({ openInspiration: vi.fn() }))

vi.mock('@arco-design/web-vue', async () => {
  const actual =
    await vi.importActual<typeof import('@arco-design/web-vue')>('@arco-design/web-vue')
  return {
    ...actual,
    Message: {
      error: mocks.error,
      success: mocks.success,
      warning: mocks.warning,
      info: mocks.info,
    },
  }
})

import FaceScanView from '../FaceScanView.vue'

/** 任务卡桩：把 busy / cancelable 透出为 data 属性，便于断言取消按钮态 */
const taskCardStub = defineComponent({
  name: 'FaceScanTaskCard',
  props: {
    cancelable: { type: Boolean, default: false },
    busy: { type: Boolean, default: false },
  },
  setup(props) {
    return () =>
      h('div', {
        class: 'task-card-stub',
        'data-cancelable': String(props.cancelable),
        'data-busy': String(props.busy),
      })
  },
})

/** 待审核 Tab 桩：暴露分页 props，并可向上抛 page-change 模拟翻页 */
const pendingTabStub = defineComponent({
  name: 'FacePendingTab',
  props: {
    persons: { type: Array, default: () => [] },
    page: { type: Number, default: 1 },
    total: { type: Number, default: 0 },
  },
  emits: ['page-change'],
  setup() {
    return () => h('div', { class: 'pending-tab-stub' })
  },
})

function mountView() {
  return mount(FaceScanView, {
    global: {
      plugins: [ArcoVue, createPinia()],
      stubs: {
        FacePendingTab: pendingTabStub,
        FaceConfirmedTab: true,
        FaceUnmatchedTab: true,
        FaceClusterTab: true,
        FaceRegisterTab: true,
        FaceScanTaskCard: taskCardStub,
        StatusTag: true,
      },
    },
  })
}

function taskPollCallback(): () => Promise<void> {
  const opts = mocks.pollOptions.find((o) => o.intervalMs === 3000)
  expect(opts, '应注册 3s 的任务状态轮询').toBeTruthy()
  return opts!.callback as () => Promise<void>
}

function faceServicePollCallback(): () => void {
  const opts = mocks.pollOptions.find((o) => o.intervalMs === 15000)
  expect(opts, '应注册 15s 的子服务复检轮询').toBeTruthy()
  return opts!.callback as () => void
}

describe('FaceScanView 补缺：编排、轮询与取消态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    mocks.routeQuery = {}
    mocks.pollOptions.length = 0
    mocks.order.length = 0
    mocks.fetchFaceScanResults.mockReset().mockResolvedValue({ items: [], total: 0 })
    mocks.fetchFaceScanTask.mockReset().mockResolvedValue({ scan_task: null, match_task: null })
    mocks.error.mockReset()
    mocks.success.mockReset()
    mocks.warning.mockReset()
    mocks.info.mockReset()
    mocks.loadDetail.mockReset().mockResolvedValue(undefined)
    mocks.loadUnmatched.mockReset().mockResolvedValue(undefined)
    mocks.loadAssignOptions.mockReset().mockResolvedValue(undefined)
    mocks.loadFaceService.mockReset().mockResolvedValue(undefined)
    mocks.loadClusterTask.mockReset().mockResolvedValue(undefined)
    mocks.loadClusterGroups.mockReset().mockResolvedValue(undefined)
    mocks.loadClusterAssignOptions.mockReset().mockResolvedValue(undefined)
    mocks.pollStart.mockReset()
    // 默认：子服务离线（展示复检提示条，不影响其他断言）
    mocks.faceServiceStatus!.value = { reachable: false, message: '未探测到人脸服务' }
    mocks.faceServiceOffline!.value = true
    mocks.clusterTask!.value = null
  })

  it('首屏：先启动两个轮询，再串行加载；聚类候选在最后加载', async () => {
    mocks.pollStart.mockImplementation(() => mocks.order.push('pollStart'))
    mocks.loadFaceService.mockImplementation(async () => {
      mocks.order.push('faceService')
    })
    mocks.loadUnmatched.mockImplementation(async () => {
      mocks.order.push('unmatched')
    })
    mocks.loadClusterTask.mockImplementation(async () => {
      mocks.order.push('clusterTask')
    })
    mocks.loadClusterGroups.mockImplementation(async () => {
      mocks.order.push('clusterGroups')
    })
    mocks.loadAssignOptions.mockImplementation(async () => {
      mocks.order.push('assignOptions')
    })
    mocks.loadClusterAssignOptions.mockImplementation(async () => {
      mocks.order.push('clusterAssign')
    })

    const wrapper = mountView()
    await flushPromises()

    // 轮询定时器先于任何首屏请求启动（卸载时 usePolling 的 unmounted 保护才生效）
    expect(mocks.pollStart).toHaveBeenCalledTimes(2)
    expect(mocks.order[0]).toBe('pollStart')
    expect(mocks.order[1]).toBe('pollStart')
    expect(mocks.order.indexOf('faceService')).toBeGreaterThan(1)
    // 聚类 tab 的独立人物候选在首屏末尾才加载
    expect(mocks.order.indexOf('clusterAssign')).toBeGreaterThan(
      mocks.order.indexOf('assignOptions'),
    )
    // refreshAll 现在会同时刷新聚类分组
    expect(mocks.order.indexOf('clusterGroups')).toBeGreaterThan(mocks.order.indexOf('unmatched'))
    expect(mocks.loadClusterGroups).toHaveBeenCalled()
    wrapper.unmount()
  })

  it('切换结果 Tab 触发 refreshAll：同时刷新聚合/未匹配/聚类任务/聚类分组', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchFaceScanResults.mockClear()
    mocks.loadUnmatched.mockClear()
    mocks.loadClusterTask.mockClear()
    mocks.loadClusterGroups.mockClear()

    wrapper.findComponent(Tabs).vm.$emit('change', 'unmatched')
    await flushPromises()

    expect(mocks.fetchFaceScanResults).toHaveBeenCalledTimes(2)
    expect(mocks.loadUnmatched).toHaveBeenCalledTimes(1)
    expect(mocks.loadClusterTask).toHaveBeenCalledTimes(1)
    expect(mocks.loadClusterGroups).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('任务轮询：没有运行中任务时不发任何请求', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchFaceScanTask.mockClear()
    mocks.loadClusterTask.mockClear()
    mocks.loadClusterGroups.mockClear()

    await taskPollCallback()()

    expect(mocks.fetchFaceScanTask).not.toHaveBeenCalled()
    expect(mocks.loadClusterTask).not.toHaveBeenCalled()
    expect(mocks.loadClusterGroups).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('任务轮询：扫描运行中 → 静默刷新任务状态并同步聚类任务', async () => {
    mocks.fetchFaceScanTask.mockResolvedValue({
      scan_task: { id: 7, status: 'running' },
      match_task: null,
    })
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchFaceScanTask.mockClear()
    mocks.loadClusterTask.mockClear()
    mocks.loadClusterGroups.mockClear()
    mocks.loadClusterTask.mockImplementation(async () => {
      mocks.clusterTask!.value = { id: 9, status: 'success' }
    })

    await taskPollCallback()()

    expect(mocks.fetchFaceScanTask).toHaveBeenCalledTimes(1)
    expect(mocks.loadClusterTask).toHaveBeenCalledTimes(1)
    // 聚类原本不在运行中：结束后无需补刷分组
    expect(mocks.loadClusterGroups).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('任务轮询：聚类从运行中转为终态时补刷分组；仍在运行则不刷', async () => {
    mocks.fetchFaceScanTask.mockResolvedValue({
      scan_task: { id: 7, status: 'running' },
      match_task: null,
    })
    mocks.clusterTask!.value = { id: 9, status: 'running' }
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchFaceScanTask.mockClear()
    mocks.loadClusterTask.mockClear()
    mocks.loadClusterGroups.mockClear()

    // 第一次：聚类仍在跑 → 不刷分组
    mocks.loadClusterTask.mockImplementation(async () => {
      mocks.clusterTask!.value = { id: 9, status: 'running' }
    })
    await taskPollCallback()()
    expect(mocks.loadClusterGroups).not.toHaveBeenCalled()

    // 第二次：聚类完成 → 补刷分组
    mocks.loadClusterTask.mockImplementation(async () => {
      mocks.clusterTask!.value = { id: 9, status: 'success' }
    })
    await taskPollCallback()()
    expect(mocks.loadClusterGroups).toHaveBeenCalledTimes(1)
    expect(mocks.fetchFaceScanTask).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('任务轮询：状态刷新失败静默（不弹错误提示），仍继续同步聚类任务', async () => {
    mocks.fetchFaceScanTask.mockResolvedValue({
      scan_task: { id: 7, status: 'running' },
      match_task: null,
    })
    const wrapper = mountView()
    await flushPromises()
    mocks.loadClusterTask.mockClear()
    mocks.fetchFaceScanTask.mockRejectedValueOnce(new Error('轮询网络抖动'))

    await taskPollCallback()()

    expect(mocks.error).not.toHaveBeenCalled()
    expect(mocks.loadClusterTask).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('取消态：仅聚类运行时 cancelable=false 但 busy=true；扫描运行时可取消', async () => {
    // 仅聚类运行中
    mocks.clusterTask!.value = { id: 9, status: 'running' }
    const onlyCluster = mountView()
    await flushPromises()
    const card1 = onlyCluster.find('.task-card-stub')
    expect(card1.attributes('data-busy')).toBe('true')
    expect(card1.attributes('data-cancelable')).toBe('false')
    onlyCluster.unmount()

    // 扫描运行中（聚类不在跑）
    mocks.clusterTask!.value = null
    mocks.fetchFaceScanTask.mockResolvedValue({
      scan_task: { id: 7, status: 'pending' },
      match_task: null,
    })
    const withScan = mountView()
    await flushPromises()
    const card2 = withScan.find('.task-card-stub')
    expect(card2.attributes('data-busy')).toBe('true')
    expect(card2.attributes('data-cancelable')).toBe('true')
    withScan.unmount()
  })

  it('子服务自动复检：离线时发请求、在线时不发请求', async () => {
    mocks.faceServiceOffline!.value = true
    const wrapper = mountView()
    await flushPromises()
    mocks.loadFaceService.mockClear()

    faceServicePollCallback()()
    expect(mocks.loadFaceService).toHaveBeenCalledTimes(1)

    mocks.faceServiceOffline!.value = false
    faceServicePollCallback()()
    expect(mocks.loadFaceService).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})

describe('FaceScanView 补缺：聚合分页回退与子服务复检结果', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    mocks.routeQuery = {}
    mocks.pollOptions.length = 0
    mocks.fetchFaceScanResults.mockReset().mockResolvedValue({ items: [], total: 0 })
    mocks.fetchFaceScanTask.mockReset().mockResolvedValue({ scan_task: null, match_task: null })
    mocks.error.mockReset()
    mocks.success.mockReset()
    mocks.warning.mockReset()
    mocks.info.mockReset()
    mocks.loadDetail.mockReset().mockResolvedValue(undefined)
    mocks.loadUnmatched.mockReset().mockResolvedValue(undefined)
    mocks.loadAssignOptions.mockReset().mockResolvedValue(undefined)
    mocks.loadFaceService.mockReset().mockResolvedValue(undefined)
    mocks.loadClusterTask.mockReset().mockResolvedValue(undefined)
    mocks.loadClusterGroups.mockReset().mockResolvedValue(undefined)
    mocks.loadClusterAssignOptions.mockReset().mockResolvedValue(undefined)
    mocks.pollStart.mockReset()
    mocks.faceServiceStatus!.value = { reachable: false, message: '未探测到人脸服务' }
    mocks.faceServiceOffline!.value = true
    mocks.clusterTask!.value = null
  })

  it('待审核末页越界（items 空但 total 变小）：回退到最后一页重拉并更新分页', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchFaceScanResults.mockImplementation(
      async (params: { status: string; page: number }) => {
        if (params.status === 'pending' && params.page === 3) return { items: [], total: 60 }
        if (params.status === 'pending' && params.page === 2) {
          return { items: [{ person_type: 'blogger', person_id: 8 }], total: 60 }
        }
        return { items: [], total: 0 }
      },
    )
    mocks.fetchFaceScanResults.mockClear()

    const pendingTab = wrapper.findComponent({ name: 'FacePendingTab' })
    pendingTab.vm.$emit('page-change', 3)
    await flushPromises()

    const pendingPages = mocks.fetchFaceScanResults.mock.calls
      .map((c) => c[0] as { status: string; page: number })
      .filter((p) => p.status === 'pending')
      .map((p) => p.page)
    // 先请求越界的第 3 页，发现为空后按 ceil(60 / 50) = 2 回退重拉第 2 页
    expect(pendingPages).toEqual([3, 2])
    const tab = wrapper.findComponent({ name: 'FacePendingTab' })
    expect(tab.props('page')).toBe(2)
    expect(tab.props('total')).toBe(60)
    expect(tab.props('persons')).toHaveLength(1)
    wrapper.unmount()
  })

  it('待审核空页且 total=0：不回退（避免空库时反复请求）', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.fetchFaceScanResults.mockClear()

    wrapper.findComponent({ name: 'FacePendingTab' }).vm.$emit('page-change', 3)
    await flushPromises()

    const pendingPages = mocks.fetchFaceScanResults.mock.calls
      .map((c) => c[0] as { status: string; page: number })
      .filter((p) => p.status === 'pending')
      .map((p) => p.page)
    expect(pendingPages).toEqual([3])
    expect(wrapper.findComponent({ name: 'FacePendingTab' }).props('page')).toBe(3)
    wrapper.unmount()
  })

  it('复检成功：子服务可达时提示已可用并解除离线态', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.loadFaceService.mockImplementation(async () => {
      mocks.faceServiceStatus!.value = { reachable: true }
      mocks.faceServiceOffline!.value = false
    })

    const retry = wrapper.findAll('button').find((b) => b.text().includes('重新检测'))!
    await retry.trigger('click')
    await flushPromises()

    expect(mocks.success).toHaveBeenCalledWith('人脸识别子服务已可用')
    expect(mocks.warning).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('复检仍离线：提示子服务返回的原因（没有原因时回退固定文案）', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.loadFaceService.mockImplementation(async () => {
      mocks.faceServiceStatus!.value = { reachable: false, message: '端口未监听' }
      mocks.faceServiceOffline!.value = true
    })

    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('重新检测'))!
      .trigger('click')
    await flushPromises()
    expect(mocks.warning).toHaveBeenCalledWith('端口未监听')

    // 后端未给原因：回退固定文案
    mocks.warning.mockClear()
    mocks.loadFaceService.mockImplementation(async () => {
      mocks.faceServiceStatus!.value = { reachable: false, message: '' }
      mocks.faceServiceOffline!.value = true
    })
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('重新检测'))!
      .trigger('click')
    await flushPromises()
    expect(mocks.warning).toHaveBeenCalledWith('仍未探测到人脸识别子服务')
    wrapper.unmount()
  })

  it('复检状态未知（非可达也非离线）：提示稍后重试，不再误报已可用', async () => {
    const wrapper = mountView()
    await flushPromises()
    mocks.loadFaceService.mockImplementation(async () => {
      mocks.faceServiceStatus!.value = { reachable: false, message: '网络超时' }
      mocks.faceServiceOffline!.value = false
    })

    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('重新检测'))!
      .trigger('click')
    await flushPromises()

    expect(mocks.warning).toHaveBeenCalledWith(
      '暂时无法确认人脸识别子服务状态，请检查网络或稍后重试',
    )
    expect(mocks.success).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
