/**
 * 任务列表（TaskList）的按钮矩阵测试。
 *
 * 数据来自真实 `UnifiedTask` 形状，断言「某个 status/source 的行会显示哪些按钮」。
 * 这类测试锁的是**用户能看到什么**：按钮该有的没有 → 任务没法停；不该有的有 →
 * 点了拿到后端 400。
 *
 * 与 `taskRowActions` 用例的分工：那边测纯函数（含与后端白名单的逐条对齐），
 * 这边测组件内联的渲染条件（终态/paused 的「删除任务」按钮是组件单独判的，
 * 不走 taskRowActions.canDelete）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ArcoVue, { Popconfirm } from '@arco-design/web-vue'

vi.mock('@/api/aiModelStats', () => ({
  fetchModelStats: vi.fn().mockResolvedValue([]),
  overallAvgMs: () => null,
}))

import TaskList from '../TaskList.vue'
import { isTaskTerminalStatus, type UnifiedTask } from '@/types/task'

function queueTask(over: Partial<UnifiedTask> = {}): UnifiedTask {
  return {
    key: 'q1',
    source: 'queue',
    id: 1,
    type: 'batch_analyze',
    status: 'running',
    progress: 10,
    total: 100,
    done: 10,
    error: null,
    result: null,
    created_at: '2026-10-21T10:00:00',
    updated_at: '2026-10-21T10:01:00',
    ...over,
  } as UnifiedTask
}

function scraperTask(over: Partial<UnifiedTask> = {}): UnifiedTask {
  return {
    ...queueTask(),
    key: 's1',
    source: 'scraper',
    id: 2,
    type: 'scraper',
    status: 'running',
    ...over,
  } as UnifiedTask
}

function mountList(tasks: UnifiedTask[]) {
  return mount(TaskList, {
    props: { tasks, loading: false },
    global: { plugins: [ArcoVue] },
  })
}

/** 表格里所有按钮的文案（Arco 表格渲染后按 DOM 取）。 */
function buttonTexts(wrapper: ReturnType<typeof mountList>): string[] {
  return wrapper
    .findAll('button')
    .map((b) => b.text().trim())
    .filter(Boolean)
}

describe('TaskList 按钮矩阵', () => {
  beforeEach(() => vi.clearAllMocks())

  it('运行中 + 可取消类型：暂停/取消/删除任务三个按钮都在', async () => {
    // 「删除任务」在运行中也显示是有意的：僵尸任务（worker 崩溃/停电）只能靠心跳
    // 超时后删除，正常执行中的会被后端 400 拒绝（popconfirm 文案已说明）。
    const wrapper = mountList([queueTask({ status: 'running', type: 'batch_analyze' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toEqual(expect.arrayContaining(['暂停', '取消', '删除任务']))
  })

  it('运行中 + 不可取消类型：没有「取消」，但有「删除任务」（僵尸任务由后端心跳裁决）', async () => {
    const wrapper = mountList([queueTask({ status: 'running', type: 'batch_delete' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).not.toContain('取消')
    expect(texts).toContain('删除任务')
  })

  it('已暂停：既有「恢复」也有「删除任务」', async () => {
    const wrapper = mountList([queueTask({ status: 'paused' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toContain('恢复')
    expect(texts).toContain('删除任务')
  })

  it('已暂停且 claimed_by 非空（暂停收尾中）：显示提示，禁用「恢复」与「删除任务」，取消仍可用', async () => {
    const wrapper = mountList([queueTask({ status: 'paused', claimed_by: 'worker-1' })])
    await flushPromises()

    expect(wrapper.text()).toContain('暂停收尾中…')
    const findByText = (text: string) =>
      wrapper.findAll('button').find((b) => b.text().trim() === text)!
    expect(findByText('恢复').attributes('disabled')).toBeDefined()
    expect(findByText('删除任务').attributes('disabled')).toBeDefined()
    // 取消仍可用（后端 paused 可直接取消）
    expect(findByText('取消').attributes('disabled')).toBeUndefined()
  })

  it('终态（success/failed/cancelled）：只有「删除任务」，没有取消/恢复', async () => {
    for (const status of ['success', 'failed', 'cancelled']) {
      const wrapper = mountList([queueTask({ status })])
      await flushPromises()

      const texts = buttonTexts(wrapper)
      expect(texts, status).toContain('删除任务')
      expect(texts, status).not.toContain('取消')
      expect(texts, status).not.toContain('恢复')
    }
  })

  it('pending：出现「删除」入口（对 pending 任务，取消即物理删除）', async () => {
    const wrapper = mountList([queueTask({ status: 'pending' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toContain('删除')
    expect(texts).not.toContain('取消')
    expect(texts).not.toContain('删除任务')
  })

  it('出图任务运行中：可取消但不可暂停（image_gen 只在取消白名单）', async () => {
    const wrapper = mountList([queueTask({ status: 'running', type: 'image_gen' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toContain('取消')
    expect(texts).not.toContain('暂停')
  })

  it('应用分析结果（apply_analysis）运行中：可取消（已应用素材仍可回滚）、不可暂停', async () => {
    const wrapper = mountList([queueTask({ type: 'apply_analysis', status: 'running' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toContain('取消')
    expect(texts).not.toContain('暂停')
    // 运行中仍显示「删除任务」：仅当执行进程已停止（心跳超时）时后端才允许删
    expect(texts).toContain('删除任务')
  })

  it('采集任务：显示「删除」（采集专用接口），不显示队列的「删除任务」', async () => {
    const wrapper = mountList([scraperTask({ status: 'running' })])
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toContain('删除')
    expect(texts).not.toContain('删除任务')
  })

  it('空列表不报错', async () => {
    const wrapper = mountList([])
    await flushPromises()

    expect(wrapper.text()).toContain('暂无数据')
  })

  it('终态任务总数为 0 时也显示「完成数 / 总数」，不再显示破折号', async () => {
    const wrapper = mountList([queueTask({ status: 'success', total: 0, done: 0 })])
    await flushPromises()

    expect(wrapper.text()).toContain('0 / 0')
  })

  it('f2 任务显示「完成数 / 总数」两个数', async () => {
    const wrapper = mountList([
      queueTask({ type: 'f2_import', status: 'success', total: 883, done: 883 }),
    ])
    await flushPromises()

    expect(wrapper.text()).toContain('883 / 883')
  })

  it('canCompareAnalysis 为真时显示「对比/推荐」并 emit compare-analysis（与「查看结果」并存）', async () => {
    const row = queueTask({ id: 11, type: 'multi_analyze', status: 'success' })
    const wrapper = mount(TaskList, {
      props: {
        tasks: [row],
        loading: false,
        canViewResults: () => true,
        canCompareAnalysis: (t: UnifiedTask) =>
          t.source === 'queue' && t.type === 'multi_analyze' && isTaskTerminalStatus(t.status),
      },
      global: { plugins: [ArcoVue] },
    })
    await flushPromises()

    const texts = buttonTexts(wrapper)
    expect(texts).toContain('对比/推荐')
    expect(texts).toContain('查看结果')
    expect(texts).toContain('删除任务')

    const btn = wrapper.findAll('button').find((b) => b.text().trim() === '对比/推荐')!
    await btn.trigger('click')
    expect(wrapper.emitted('compare-analysis')).toHaveLength(1)
    expect(wrapper.emitted('compare-analysis')?.[0]?.[0]).toMatchObject({
      id: 11,
      type: 'multi_analyze',
      status: 'success',
    })
  })

  it('未提供 canCompareAnalysis 或返回 false 时不显示「对比/推荐」；运行中组合任务由调用方禁用入口', async () => {
    const plain = mountList([queueTask({ id: 11, type: 'multi_analyze', status: 'success' })])
    await flushPromises()
    expect(buttonTexts(plain)).not.toContain('对比/推荐')

    const running = mount(TaskList, {
      props: {
        tasks: [queueTask({ id: 12, type: 'multi_analyze', status: 'running' })],
        loading: false,
        canCompareAnalysis: (t: UnifiedTask) =>
          t.source === 'queue' && t.type === 'multi_analyze' && isTaskTerminalStatus(t.status),
      },
      global: { plugins: [ArcoVue] },
    })
    await flushPromises()
    expect(buttonTexts(running)).not.toContain('对比/推荐')
  })

  it('运行中取消确认文案：apply_analysis 按应用/回滚用专用文案，其它类型保持原文案', async () => {
    const wrapper = mountList([
      queueTask({
        id: 21,
        type: 'apply_analysis',
        status: 'running',
        title: '应用分析结果',
        applyMode: 'apply',
      }),
      queueTask({
        id: 22,
        type: 'apply_analysis',
        status: 'running',
        title: '回滚分析结果',
        applyMode: 'rollback',
      }),
      queueTask({ id: 23, type: 'batch_analyze', status: 'running' }),
    ])
    await flushPromises()

    const contents = wrapper
      .findAllComponents(Popconfirm)
      .map((p) => String(p.props('content') ?? ''))
    expect(
      contents.some(
        (c) =>
          c.includes('已应用的素材可以用快照回滚') &&
          c.includes('未应用的素材不会进入快照') &&
          c.includes('取消后重跑不会自动跳过已应用项'),
      ),
    ).toBe(true)
    expect(
      contents.some((c) => c.includes('已恢复的状态会保留') && c.includes('从头恢复快照内素材')),
    ).toBe(true)
    // 普通任务仍用通用文案
    expect(contents).toContain('确定取消该任务？已下载的文件与已入库的素材都会保留，重跑自动跳过。')
  })
})
