/**
 * 出图候选的色情标记（`useImageGen` 的 `pornographic` / `togglePornographic` / `confirm`）。
 *
 * 12-11 新增：本地出图候选可标记为色情图片，确认入库时把文件名随
 * `confirmImport(runId, filenames, pornographicFilenames)` 一起提交，后端据此写
 * `is_pornographic`（素材库只模糊展示与提示，不删除）。本文件锁住：
 *
 * - 标记独立于勾选：只标记不勾选不触发入库；勾选未标记的候选不带第三参；
 * - 只有「勾选且标记」的候选才进 `pornographic_filenames`；
 * - 多姿态合并视图按批次分组提交，各自带各自的色情文件名；
 * - 部分批次失败时只清成功批次的勾选与标记，失败批次保留供重试；
 * - 成功入库 / 新提交 / reset 都会清空旧的色情标记，不串到下一批候选。
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  cancelRun: vi.fn(),
  confirmImport: vi.fn(),
  createRun: vi.fn(),
  discardRun: vi.fn(),
  fetchRun: vi.fn(),
  fetchStatus: vi.fn(),
  listRuns: vi.fn(),
  previewPrompt: vi.fn(),
  regenerateCandidate: vi.fn(),
  retryRun: vi.fn(),
  fetchRunStats: vi.fn(),
  updateRunMeta: vi.fn(),
  polling: { start: vi.fn(), stop: vi.fn() },
}))

vi.mock('@/api/generate', () => mocks)

vi.mock('@/composables/usePolling', () => ({
  usePolling: () => ({ start: mocks.polling.start, stop: mocks.polling.stop }),
}))

import { useImageGen } from '../useImageGen'

function runDetail(runId: number, filenames: string[], overrides: Record<string, unknown> = {}) {
  return {
    run: {
      id: runId,
      kind: 't2i',
      status: 'done',
      prompt: '米色针织',
      negative: null,
      params: { width: 1024, height: 1024 },
      model_key: 'z_image_int8',
      workflow_name: 'z_image_t2i',
      workflow_hash: 'abc',
      total: filenames.length,
      done: filenames.length,
      failed: 0,
      error: null,
      task_id: 3,
      batch_dir: `generated/${runId}`,
      created_at: '2026-01-01T00:00:00Z',
      ...overrides,
    },
    items: filenames.map((filename, idx) => ({
      filename,
      index: idx + 1,
      seed: idx + 1,
      size_bytes: 100,
      imported: false,
      url: `u/${runId}/${filename}`,
    })),
  }
}

const SINGLE_DETAIL = runDetail(7, ['01_seed-1.png', '02_seed-2.png'])

/** 提交一个单批次并返回 composable（候选为 01_seed-1.png / 02_seed-2.png） */
async function submitted() {
  const gen = useImageGen()
  await gen.submit({ prompt: '米色针织' })
  return gen
}

describe('useImageGen 色情标记', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.createRun.mockResolvedValue({
      run_id: 7,
      task_id: 3,
      seed: 1,
      batch_dir: 'generated/7',
      total: 2,
    })
    mocks.confirmImport.mockResolvedValue({ imported: 1, skipped: 0, ids: ['insp-1'] })
    mocks.fetchRun.mockResolvedValue(SINGLE_DETAIL)
    vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    vi.spyOn(Message, 'info').mockImplementation((() => {}) as never)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('togglePornographic：切换标记生成新 Set，不影响勾选集合', async () => {
    const gen = await submitted()
    gen.toggle('01_seed-1.png')
    const before = gen.pornographic.value

    gen.togglePornographic('01_seed-1.png')
    expect(gen.pornographic.value.has('01_seed-1.png')).toBe(true)
    expect(gen.pornographic.value).not.toBe(before) // 换新 Set 保证响应式
    expect([...gen.selected.value]).toEqual(['01_seed-1.png'])

    gen.togglePornographic('01_seed-1.png')
    expect(gen.pornographic.value.size).toBe(0)
    // 取消色情标记不取消勾选
    expect(gen.selected.value.has('01_seed-1.png')).toBe(true)
  })

  it('勾选且标记的候选：入库时把色情文件名作为第三参传入', async () => {
    const gen = await submitted()
    gen.toggle('01_seed-1.png')
    gen.toggle('02_seed-2.png')
    gen.togglePornographic('01_seed-1.png')

    const imported = await gen.confirm()

    expect(imported).toBe(1)
    expect(mocks.confirmImport).toHaveBeenCalledTimes(1)
    expect(mocks.confirmImport).toHaveBeenCalledWith(
      7,
      ['01_seed-1.png', '02_seed-2.png'],
      ['01_seed-1.png'],
    )
  })

  it('勾选未标记的候选（即使别的候选被标记但未勾选）：不带 third 参数', async () => {
    const gen = await submitted()
    gen.toggle('02_seed-2.png')
    // 只标记 01，但 01 未勾选 → 不能把它误传成色情文件
    gen.togglePornographic('01_seed-1.png')

    await gen.confirm()

    expect(mocks.confirmImport).toHaveBeenCalledTimes(1)
    const call = mocks.confirmImport.mock.calls[0]
    expect(call).toEqual([7, ['02_seed-2.png']])
    expect(call).toHaveLength(2)
  })

  it('全选且无任何标记：仍走旧的两参调用（不传空数组）', async () => {
    const gen = await submitted()
    gen.selectAll()

    await gen.confirm()

    expect(mocks.confirmImport).toHaveBeenCalledTimes(1)
    const call = mocks.confirmImport.mock.calls[0]
    expect(call).toEqual([7, ['01_seed-1.png', '02_seed-2.png']])
    expect(call).toHaveLength(2)
  })

  it('只有标记、没有勾选：不入库、不发请求（标记本身不是入库指令）', async () => {
    const gen = await submitted()
    gen.togglePornographic('01_seed-1.png')

    expect(await gen.confirm()).toBe(0)
    expect(mocks.confirmImport).not.toHaveBeenCalled()
    // 标记保留，等用户勾选后仍生效
    expect(gen.pornographic.value.has('01_seed-1.png')).toBe(true)
  })

  it('入库成功后清空勾选与色情标记（不串到下一批候选）', async () => {
    const gen = await submitted()
    gen.toggle('01_seed-1.png')
    gen.togglePornographic('01_seed-1.png')

    await gen.confirm()

    expect(gen.selected.value.size).toBe(0)
    expect(gen.pornographic.value.size).toBe(0)
  })

  it('多姿态合并视图：按批次分组提交，各自带各自的色情文件名', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 99 + seq, task_id: 199 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockImplementation(async (id: number) => {
      if (id === 100) return runDetail(100, ['01.png', '02.png'], { group_id: 'g' })
      return runDetail(101, ['01.png'], { group_id: 'g' })
    })
    mocks.confirmImport
      .mockResolvedValueOnce({ imported: 1, skipped: 0 })
      .mockResolvedValueOnce({ imported: 1, skipped: 0 })
    const gen = useImageGen()

    await gen.submitBatch([
      { prompt: 'x', pose_id: 'p1' },
      { prompt: 'x', pose_id: 'p2' },
    ])
    expect(gen.candidates.value.map((c) => c.select_key)).toEqual([
      '100:01.png',
      '100:02.png',
      '101:01.png',
    ])

    gen.selectAll()
    gen.togglePornographic('100:01.png')
    gen.togglePornographic('101:01.png')

    const imported = await gen.confirm()

    expect(imported).toBe(2)
    expect(mocks.confirmImport).toHaveBeenCalledTimes(2)
    // 批次 100：01 是色情、02 不是
    expect(mocks.confirmImport).toHaveBeenNthCalledWith(1, 100, ['01.png', '02.png'], ['01.png'])
    // 批次 101：唯一一张被标记
    expect(mocks.confirmImport).toHaveBeenNthCalledWith(2, 101, ['01.png'], ['01.png'])
    expect(gen.selected.value.size).toBe(0)
    expect(gen.pornographic.value.size).toBe(0)
  })

  it('部分批次入库失败：只清成功批次的勾选与标记，失败批次保留供重试', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 99 + seq, task_id: 199 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockImplementation(async (id: number) => {
      if (id === 100) return runDetail(100, ['01.png', '02.png'], { group_id: 'g' })
      return runDetail(101, ['01.png'], { group_id: 'g' })
    })
    mocks.confirmImport
      .mockResolvedValueOnce({ imported: 1, skipped: 0 })
      .mockRejectedValueOnce(new Error('磁盘已满'))
    const gen = useImageGen()

    await gen.submitBatch([
      { prompt: 'x', pose_id: 'p1' },
      { prompt: 'x', pose_id: 'p2' },
    ])
    gen.selectAll()
    gen.togglePornographic('100:01.png')
    gen.togglePornographic('100:02.png')
    gen.togglePornographic('101:01.png')

    const imported = await gen.confirm()

    expect(imported).toBe(1)
    // 失败批次 101 的勾选与标记保留
    expect([...gen.selected.value]).toEqual(['101:01.png'])
    expect([...gen.pornographic.value]).toEqual(['101:01.png'])
    // 错误提示说明失败批次与原因
    expect(Message.error).toHaveBeenCalledWith('1 个批次入库失败：磁盘已满')
  })

  it('submitBatch 全部失败：保留用户勾选与标记现场', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 99 + seq, task_id: 199 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockImplementation(async (id: number) =>
      runDetail(id, ['01.png'], { group_id: 'g' }),
    )
    const gen = useImageGen()
    await gen.submitBatch([{ prompt: 'x' }, { prompt: 'x' }])
    gen.selectAll()
    gen.togglePornographic('100:01.png')

    // 下一轮提交全部失败：失败时不清空现场
    mocks.createRun.mockRejectedValue(new Error('方舟限流'))
    const out = await gen.submitBatch([{ prompt: 'y' }, { prompt: 'y' }])

    expect(out).toMatchObject({ succeeded: 0, failed: 2 })
    expect(gen.selected.value.size).toBe(2)
    expect(gen.pornographic.value.has('100:01.png')).toBe(true)
  })

  it('新提交成功 / reset 都会清空旧的色情标记', async () => {
    const gen = await submitted()
    gen.togglePornographic('01_seed-1.png')
    expect(gen.pornographic.value.size).toBe(1)

    gen.reset()
    expect(gen.pornographic.value.size).toBe(0)

    // reset 后重新提交并再标记，再提交新批次：旧标记也要清掉
    mocks.fetchRun.mockResolvedValue(SINGLE_DETAIL)
    await gen.submit({ prompt: 'x' })
    gen.togglePornographic('01_seed-1.png')
    expect(gen.pornographic.value.size).toBe(1)

    mocks.createRun.mockResolvedValueOnce({
      run_id: 8,
      task_id: 4,
      seed: 2,
      batch_dir: 'x',
      total: 1,
    })
    mocks.fetchRun.mockResolvedValueOnce(runDetail(8, ['01.png']))
    await gen.submit({ prompt: 'y' })

    expect(gen.pornographic.value.size).toBe(0)
  })

  it('submit 失败时保留色情标记（用户现场不丢，便于重试）', async () => {
    const gen = await submitted()
    gen.toggle('01_seed-1.png')
    gen.togglePornographic('01_seed-1.png')

    mocks.createRun.mockRejectedValueOnce(new Error('参数校验失败'))
    const out = await gen.submit({ prompt: 'x' })

    expect(out).toBeNull()
    expect(gen.selected.value.has('01_seed-1.png')).toBe(true)
    expect(gen.pornographic.value.has('01_seed-1.png')).toBe(true)
    expect(Message.error).toHaveBeenCalledWith('参数校验失败')
  })
})
