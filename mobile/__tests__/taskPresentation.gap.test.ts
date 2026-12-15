/** 任务展示规则（补缺）：无计数阶段、部分结果字段缺失、非法时间与空状态文案。
 *
 * 既有 `taskPresentation.test.ts` 覆盖常规阶段/摘要/时间格式；这里补它没打到的分支：
 * 有阶段但无计数的运行中任务、摘要字段部分缺失/为 0、f2 结果缺 import 字段、
 * 非法时间的展示兜底与带时区偏移的时间解析。
 */

import {
  describeStage,
  formatRunDuration,
  formatRunTime,
  parseServerTime,
  runStatusLabel,
  summarizeTaskResult,
} from '../utils/taskPresentation'
import type { TaskItem, TaskRun } from '../services/api'

function task(over: Partial<TaskItem> = {}): TaskItem {
  return {
    id: 1,
    type: 'batch_analyze',
    status: 'running',
    progress: 0,
    total: 0,
    done: 0,
    created_at: '2026-12-11T00:00:00Z',
    updated_at: '2026-12-11T00:00:00Z',
    ...over,
  } as TaskItem
}

function run(start: string, end: string | null): TaskRun {
  return {
    id: 1,
    task_id: 1,
    task_type: 'batch_analyze',
    attempt: 0,
    started_at: start,
    finished_at: end,
    item_count: 0,
    total_count: 0,
    status: 'success',
  } as TaskRun
}

describe('describeStage 边界', () => {
  it('有阶段但没有总数时只显示阶段名，不拼「第 x/0」', () => {
    expect(
      describeStage(task({ status: 'running', result: { stage: 'analyze' } })),
    ).toBe('分析中')
  })

  it('没有阶段且没有总数 → 只显示「处理中」', () => {
    expect(describeStage(task({ status: 'running', total: 0, done: 0 }))).toBe('处理中')
  })
})

describe('summarizeTaskResult 字段缺失与零值', () => {
  it('向量回填只给部分字段：缺的字段不展示，0 也照常展示', () => {
    expect(
      summarizeTaskResult(
        task({ type: 'vector_backfill', status: 'success', result: { image_done: 5 } }),
      ),
    ).toBe('图像向量 5')

    expect(
      summarizeTaskResult(
        task({
          type: 'vector_backfill',
          status: 'success',
          result: { text_done: 0, text_failed: 0, text_skipped: 2 },
        }),
      ),
    ).toBe('文本向量 0 · 跳过 2')
  })

  it('质量审核展示 pending/failed；去掉不认识的字段', () => {
    expect(
      summarizeTaskResult(
        task({
          type: 'quality_check',
          status: 'success',
          result: { approved: 9, pending: 0, failed: 2, unknown_field: 100 },
        }),
      ),
    ).toBe('通过 9 · 未判定 0 · 失败 2')
  })

  it('去重/批量分析/删除：只有部分字段时按实际有的展示', () => {
    expect(
      summarizeTaskResult(
        task({ type: 'deduplicate', status: 'success', result: { groups_processed: 3 } }),
      ),
    ).toBe('处理 3 组')
    expect(
      summarizeTaskResult(
        task({ type: 'batch_analyze', status: 'success', result: { done: 0 } }),
      ),
    ).toBe('完成 0 张')
    expect(
      summarizeTaskResult(
        task({ type: 'batch_delete', status: 'success', result: { deleted_count: 0 } }),
      ),
    ).toBe('删除 0 个素材')
  })

  it('f2 入库：正常数量给出「入库 N」；缺 import 字段或数量非数字时返回空串', () => {
    expect(
      summarizeTaskResult(
        task({ type: 'f2_import', status: 'success', result: { import: { imported: 3 } } }),
      ),
    ).toBe('入库 3')
    expect(
      summarizeTaskResult(task({ type: 'f2_import', status: 'success', result: {} })),
    ).toBe('')
    expect(
      summarizeTaskResult(
        task({ type: 'f2_import', status: 'success', result: { import: { imported: '3' } } }),
      ),
    ).toBe('')
  })
})

describe('时间解析与展示兜底', () => {
  it('带时区偏移的时间按偏移解析；非法时间返回 null', () => {
    expect(parseServerTime('2026-10-24T08:00:00+08:00')?.toISOString()).toBe(
      '2026-10-24T00:00:00.000Z',
    )
    expect(parseServerTime('2026-13-45T99:99:99Z')).toBeNull()
    expect(parseServerTime('')).toBeNull()
  })

  it('formatRunTime 对空/非法时间返回占位符「—」', () => {
    expect(formatRunTime(null)).toBe('—')
    expect(formatRunTime('not-a-date')).toBe('—')
  })

  it('formatRunDuration：开始时间非法返回空串；结束早于开始按 0 秒处理', () => {
    expect(formatRunDuration(run('not-a-date', '2026-10-24T00:00:42Z'))).toBe('')
    expect(formatRunDuration(run('2026-10-24T00:01:00Z', '2026-10-24T00:00:00Z'))).toBe('0 秒')
  })
})

describe('runStatusLabel 兜底', () => {
  it('空状态返回「未知」，未知状态原样返回', () => {
    expect(runStatusLabel('')).toBe('未知')
    expect(runStatusLabel('weird')).toBe('weird')
  })
})
