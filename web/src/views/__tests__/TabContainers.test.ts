/* eslint-disable vue/one-component-per-file -- 单文件内聚任务列表/对比弹窗替身组件 */
/**
 * 三个「Tab 容器页」的编排测试：人物管理 / AI 模型管理 / 任务管理。
 *
 * 前两个都是纯容器（62 行）：Tab + URL 持久化 + 挂载时拉数据。看起来没什么可测，
 * 但它们各有一处**会让用户困惑**的语义：
 * - Tab 写进 URL 时，默认 Tab 不写（保持地址干净），但**其它 query 必须保留**——
 *   列表页的页码/搜索条件就挂在同一个 URL 上，丢了就等于「切个 tab 筛选全没了」；
 * - 非法 tab 值要回退到默认页，而不是渲染空白。
 *
 * 任务管理页额外负责「拉数据 + 轮询 + 停止轮询」，漏了停止就是定时器泄漏
 * （页面离开后还在打接口）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import ArcoVue from '@arco-design/web-vue'
import type { UnifiedTask } from '@/types/task'

const mocks = vi.hoisted(() => ({
  routeQuery: {} as Record<string, string>,
  routerReplace: vi.fn(),
  routerPush: vi.fn(),
  refreshModels: vi.fn(),
  loadTasks: vi.fn().mockResolvedValue(undefined),
  startPoll: vi.fn(),
  stopPoll: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: mocks.routeQuery }),
  useRouter: () => ({ replace: mocks.routerReplace, push: mocks.routerPush }),
}))

vi.mock('@/stores/aiModels', async () => {
  const { ref: r } = await import('vue')
  return {
    useAiModelsStore: () => ({
      models: r([]),
      activeModel: r(''),
      loading: r(false),
      refreshModels: mocks.refreshModels,
    }),
  }
})

vi.mock('@/composables/useTaskCenter', async () => {
  const { ref: r } = await import('vue')
  return {
    TASK_CENTER_PAGE_SIZE: 20,
    useTaskCenter: () => ({
      loading: r(false),
      statusFilter: r(''),
      typeFilter: r(''),
      page: r(1),
      retrying: r(false),
      total: r(0),
      pageItems: r([]),
      hasActive: r(false),
      hasFailedScraper: r(false),
      loadTasks: mocks.loadTasks,
      onFilterChange: vi.fn(),
      cancelTask: vi.fn(),
      deleteTask: vi.fn(),
      pauseTask: vi.fn(),
      resumeTask: vi.fn(),
      retryFailedScraper: vi.fn(),
      startPoll: mocks.startPoll,
      stopPoll: mocks.stopPoll,
    }),
  }
})

import PersonView from '../PersonView.vue'
import ModelManageView from '../ModelManageView.vue'
import TaskManageView from '../TaskManageView.vue'

const PERSON_STUBS = { PersonListSection: true }
const MODEL_STUBS = {
  ModelListPanel: true,
  AnalysisPanel: true,
  SettingsPanel: true,
  QualityPanel: true,
  ReviewPanel: true,
}
const TASK_STUBS = {
  TaskList: true,
  BackupStatusCard: true,
  AnalysisTaskCompareModal: true,
}

/** 任务列表替身：暴露 canCompareAnalysis 供断言，并允许手动触发 compare-analysis */
const TaskListStub = defineComponent({
  name: 'TaskList',
  props: {
    tasks: { type: Array, default: () => [] },
    loading: { type: Boolean, default: false },
    canCompareAnalysis: { type: Function, default: undefined },
    canViewResults: { type: Function, default: undefined },
  },
  emits: ['cancel', 'delete', 'pause', 'resume', 'results', 'compare-analysis'],
  render() {
    return h('div', { class: 'task-list-stub' })
  },
})

/** 对比弹窗替身：记录 visible/taskId，避免测试里发真实请求/轮询 */
const CompareModalStub = defineComponent({
  name: 'AnalysisTaskCompareModal',
  props: {
    visible: { type: Boolean, default: false },
    taskId: { type: Number, default: null },
  },
  emits: ['update:visible', 'applied', 'rolled-back'],
  render() {
    return h('div', { class: 'compare-modal-stub' })
  },
})

/** 组合分析任务行（只需满足 TaskManageView 判定用到的字段） */
function unifiedTask(over: Partial<UnifiedTask> = {}): UnifiedTask {
  return {
    id: 12,
    source: 'queue',
    type: 'multi_analyze',
    platform: '',
    status: 'success',
    progress: 100,
    total: 20,
    done: 20,
    target: 20,
    started_at: null,
    title: '组合分析',
    detail: '',
    error: null,
    created_at: '2026-12-15T10:00:00Z',
    finished_at: '2026-12-15T10:05:00Z',
    claimed_by: null,
    ...over,
  }
}

function mountPerson() {
  return mount(PersonView, {
    global: { plugins: [ArcoVue, createPinia()], stubs: PERSON_STUBS },
  })
}

function mountModels() {
  return mount(ModelManageView, {
    global: { plugins: [ArcoVue, createPinia()], stubs: MODEL_STUBS },
  })
}

function mountTasks() {
  return mount(TaskManageView, {
    global: { plugins: [ArcoVue, createPinia()], stubs: TASK_STUBS },
  })
}

describe('PersonView：博主 / 模特双 Tab', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mocks.routeQuery = {}
  })

  it('默认展示穿搭博主', async () => {
    const wrapper = mountPerson()
    await flushPromises()

    const vm = wrapper.vm as unknown as { activeKind: string }
    expect(vm.activeKind).toBe('blogger')
    expect(wrapper.findComponent({ name: 'PersonListSection' }).props('kind')).toBe('blogger')
  })

  it('从 URL 恢复模特 Tab（刷新/从详情返回后保持）', async () => {
    mocks.routeQuery = { kind: 'model' }
    const wrapper = mountPerson()
    await flushPromises()

    const vm = wrapper.vm as unknown as { activeKind: string }
    expect(vm.activeKind).toBe('model')
    expect(wrapper.findComponent({ name: 'PersonListSection' }).props('kind')).toBe('model')
  })

  it('非法 kind 回退到博主（不渲染空白）', async () => {
    mocks.routeQuery = { kind: '乱写的' }
    const wrapper = mountPerson()
    await flushPromises()

    const vm = wrapper.vm as unknown as { activeKind: string }
    expect(vm.activeKind).toBe('blogger')
  })

  it('切 Tab 时把 kind 写进 URL，并保留其它 query', async () => {
    mocks.routeQuery = { q: '张三', page: '2' }
    const wrapper = mountPerson()
    await flushPromises()

    const vm = wrapper.vm as unknown as { activeKind: string }
    vm.activeKind = 'model'
    await flushPromises()

    expect(mocks.routerReplace).toHaveBeenCalledWith({
      path: '/persons',
      query: expect.objectContaining({ kind: 'model', q: '张三', page: '2' }),
    })
  })

  it('「人脸库扫描」按钮跳到扫描页', async () => {
    const wrapper = mountPerson()
    await flushPromises()

    const btn = wrapper.findAll('button').find((b) => b.text().includes('人脸库扫描'))
    expect(btn, '应有扫描入口按钮').toBeTruthy()
    await btn!.trigger('click')

    expect(mocks.routerPush).toHaveBeenCalledWith('/face-scan')
  })
})

describe('ModelManageView：五个面板 Tab', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mocks.routeQuery = {}
  })

  it('挂载时拉取模型列表', async () => {
    mountModels()
    await flushPromises()
    expect(mocks.refreshModels).toHaveBeenCalled()
  })

  it('默认展示「模型列表」页，且不把 tab 写进 URL', async () => {
    const wrapper = mountModels()
    await flushPromises()

    const vm = wrapper.vm as unknown as { activeTab: string }
    expect(vm.activeTab).toBe('models')
    expect(mocks.routerReplace).not.toHaveBeenCalled() // 没切换就不写 URL
  })

  it('从 URL 恢复页签；非法值回退 models', async () => {
    mocks.routeQuery = { tab: 'quality' }
    let wrapper = mountModels()
    await flushPromises()
    expect((wrapper.vm as unknown as { activeTab: string }).activeTab).toBe('quality')
    wrapper.unmount()

    mocks.routeQuery = { tab: '不存在' }
    wrapper = mountModels()
    await flushPromises()
    expect((wrapper.vm as unknown as { activeTab: string }).activeTab).toBe('models')
  })

  it('「参数调优」页签保持原名与原 URL（?tab=settings），仍挂载 SettingsPanel 容器', async () => {
    mocks.routeQuery = { tab: 'settings' }
    const wrapper = mountModels()
    await flushPromises()

    expect((wrapper.vm as unknown as { activeTab: string }).activeTab).toBe('settings')
    const tabTitles = wrapper.findAll('.arco-tabs-tab').map((t) => t.text().trim())
    expect(tabTitles).toContain('参数调优')
    expect(wrapper.findComponent({ name: 'SettingsPanel' }).exists()).toBe(true)
  })

  it('切到非默认页写 tab，切回默认页删 tab 但保留其它 query', async () => {
    mocks.routeQuery = { model: 'qwen3-vl:8b' }
    const wrapper = mountModels()
    await flushPromises()

    const vm = wrapper.vm as unknown as { activeTab: string }
    vm.activeTab = 'queue'
    await flushPromises()
    expect(mocks.routerReplace).toHaveBeenCalledWith({
      query: expect.objectContaining({ tab: 'queue', model: 'qwen3-vl:8b' }),
    })

    mocks.routerReplace.mockClear()
    vm.activeTab = 'models'
    await flushPromises()
    const query = mocks.routerReplace.mock.calls.at(-1)?.[0]?.query ?? {}
    expect(query.tab).toBeUndefined()
    expect(query.model).toBe('qwen3-vl:8b')
  })

  it('隐藏 tab 懒加载：标签分析面板在切到「标签分析」前不挂载（不请求、不轮询）', async () => {
    const mounted = vi.fn()
    const { defineComponent, h } = await import('vue')
    const wrapper = mount(ModelManageView, {
      global: {
        plugins: [ArcoVue, createPinia()],
        stubs: {
          ...MODEL_STUBS,
          AnalysisPanel: defineComponent({
            name: 'AnalysisPanel',
            setup() {
              mounted()
              return () => h('div', 'analysis-panel-mounted')
            },
          }),
        },
      },
    })
    await flushPromises()
    // 默认在模型管理 tab：标签分析面板不挂载
    expect(mounted).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('analysis-panel-mounted')

    ;(wrapper.vm as unknown as { activeTab: string }).activeTab = 'queue'
    await flushPromises()
    expect(mounted).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('analysis-panel-mounted')

    // 切走后卸载：隐藏 tab 不再持有轮询/请求
    ;(wrapper.vm as unknown as { activeTab: string }).activeTab = 'models'
    await flushPromises()
    expect(wrapper.text()).not.toContain('analysis-panel-mounted')
  })
})

describe('TaskManageView：拉取 + 轮询生命周期', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    mocks.routeQuery = {}
  })

  it('挂载时加载任务并启动轮询', async () => {
    mountTasks()
    await flushPromises()

    expect(mocks.loadTasks).toHaveBeenCalled()
    expect(mocks.startPoll).toHaveBeenCalled() // 有活动任务时要能实时更新
  })

  it('离开页面停止轮询（否则页面关了还在打接口）', async () => {
    const wrapper = mountTasks()
    await flushPromises()

    wrapper.unmount()

    expect(mocks.stopPoll).toHaveBeenCalled()
  })

  it('类型筛选选项与任务类型映射表同源（新增类型不会漏配）', async () => {
    const wrapper = mountTasks()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      typeOptions: { label: string; value: string }[]
    }
    expect(vm.typeOptions[0]).toEqual({ label: '全部类型', value: '' })
    // 至少覆盖到常见类型，且都是非空中文标签
    const values = vm.typeOptions.slice(1).map((o) => o.value)
    expect(values).toContain('batch_analyze')
    expect(values).toContain('multi_analyze')
    expect(values).toContain('apply_analysis')
    expect(values).toContain('phash_backfill')
    expect(values).toContain('image_gen')
    for (const option of vm.typeOptions.slice(1)) {
      expect(option.label).toBeTruthy()
    }
  })

  it('状态筛选选项包含排队/运行/成功/失败', async () => {
    const wrapper = mountTasks()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      statusOptions: { label: string; value: string }[]
    }
    const values = vm.statusOptions.map((o) => o.value)
    expect(values).toEqual(expect.arrayContaining(['', 'pending', 'running', 'success', 'failed']))
  })

  it('can-compare-analysis：仅 queue 的 multi_analyze 终态返回 true（failed/cancelled 也允许）', async () => {
    const wrapper = mount(TaskManageView, {
      global: {
        plugins: [ArcoVue, createPinia()],
        stubs: {
          TaskList: TaskListStub,
          BackupStatusCard: true,
          AnalysisTaskCompareModal: CompareModalStub,
        },
      },
    })
    await flushPromises()

    const canCompare = wrapper.findComponent(TaskListStub).props('canCompareAnalysis') as (
      t: UnifiedTask,
    ) => boolean
    expect(typeof canCompare).toBe('function')
    // 终态组合分析任务均可查看（failed/cancelled 可能无日志，由弹窗提示）
    expect(canCompare(unifiedTask({ status: 'success' }))).toBe(true)
    expect(canCompare(unifiedTask({ status: 'failed' }))).toBe(true)
    expect(canCompare(unifiedTask({ status: 'cancelled' }))).toBe(true)
    // 运行中/已暂停/排队中不可查看
    expect(canCompare(unifiedTask({ status: 'running' }))).toBe(false)
    expect(canCompare(unifiedTask({ status: 'paused' }))).toBe(false)
    expect(canCompare(unifiedTask({ status: 'pending' }))).toBe(false)
    // 其它类型 / 采集来源不可查看
    expect(canCompare(unifiedTask({ type: 'batch_analyze' }))).toBe(false)
    expect(canCompare(unifiedTask({ source: 'scraper', type: 'scraper' }))).toBe(false)
  })

  it('点击「对比/推荐」打开弹窗并传 taskId；应用/回滚成功后重新加载任务列表', async () => {
    const wrapper = mount(TaskManageView, {
      global: {
        plugins: [ArcoVue, createPinia()],
        stubs: {
          TaskList: TaskListStub,
          BackupStatusCard: true,
          AnalysisTaskCompareModal: CompareModalStub,
        },
      },
    })
    await flushPromises()

    const modal = wrapper.findComponent(CompareModalStub)
    expect(modal.props('visible')).toBe(false)
    expect(modal.props('taskId')).toBeNull()

    wrapper.findComponent(TaskListStub).vm.$emit('compare-analysis', unifiedTask({ id: 12 }))
    await flushPromises()
    expect(modal.props('visible')).toBe(true)
    expect(modal.props('taskId')).toBe(12)

    mocks.loadTasks.mockClear()
    modal.vm.$emit('applied', {
      sourceTaskId: 12,
      applyTaskId: 21,
      count: 9,
      failedCount: 0,
      skippedCount: 1,
    })
    await flushPromises()
    expect(mocks.loadTasks).toHaveBeenCalledTimes(1)

    modal.vm.$emit('rolled-back', {
      sourceTaskId: 12,
      rollbackTaskId: 25,
      count: 9,
      failedCount: 0,
      skippedCount: 0,
    })
    await flushPromises()
    expect(mocks.loadTasks).toHaveBeenCalledTimes(2)
  })
})
