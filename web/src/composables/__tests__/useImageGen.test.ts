/** useImageGen 状态机单测：提交 → 候选勾选 → 确认入库 → 丢弃。
 *
 * 轮询交给 usePolling（另有其测试），这里 mock 掉，保证断言确定。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Message } from '@arco-design/web-vue'

const mocks = vi.hoisted(() => ({
  analyzeReferencePrompt: vi.fn(),
  fetchStatus: vi.fn(),
  createRun: vi.fn(),
  fetchRun: vi.fn(),
  confirmImport: vi.fn(),
  cancelRun: vi.fn(),
  discardRun: vi.fn(),
  previewPrompt: vi.fn(),
  retryRun: vi.fn(),
  regenerateCandidate: vi.fn(),
  listRuns: vi.fn(),
}))

vi.mock('@/api/generate', () => mocks)
vi.mock('@/composables/usePolling', () => ({
  usePolling: () => ({ start: vi.fn(), stop: vi.fn() }),
}))

import { readCachedModelsMeta, useImageGen, writeCachedModelsMeta } from '../useImageGen'

const RUN_DETAIL = {
  run: {
    id: 7,
    kind: 't2i',
    status: 'done',
    prompt: '米色针织',
    negative: null,
    params: { width: 1024, height: 1024, seeds: [11, 12] },
    model_key: 'z_image_int8',
    workflow_name: 'z_image_t2i',
    workflow_hash: 'abc',
    total: 2,
    done: 2,
    failed: 0,
    error: null,
    task_id: 3,
    batch_dir: 'generated/7',
    created_at: '2026-10-21T09:00:00',
  },
  items: [
    { filename: '01_seed-11.png', index: 1, seed: 11, size_bytes: 100, imported: false, url: 'u1' },
    { filename: '02_seed-12.png', index: 2, seed: 12, size_bytes: 100, imported: true, url: 'u2' },
  ],
}

describe('useImageGen', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('submit 成功后记录 runId 与 seed，并拉取详情', async () => {
    mocks.createRun.mockResolvedValue({
      run_id: 7,
      task_id: 3,
      seed: 4242,
      batch_dir: 'generated/7',
      total: 2,
    })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    const id = await gen.submit({ prompt: '米色针织', count: 2 })

    expect(id).toBe(7)
    expect(gen.runId.value).toBe(7)
    expect(gen.lastSeed.value).toBe(4242)
    expect(gen.candidates.value).toHaveLength(2)
    expect(success).toHaveBeenCalled()
    success.mockRestore()
  })

  it('submitBatch 按每个姿态建独立批次，返回成功/失败数', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 100 + seq, task_id: 200 + seq, seed: seq, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const gen = useImageGen()
    const out = await gen.submitBatch([
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p1' },
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p2' },
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p3' },
    ])
    expect(out).toEqual({ succeeded: 3, failed: 0, failures: [] })
    expect(mocks.createRun).toHaveBeenCalledTimes(3)
    expect(gen.runId.value).toBe(103)
    expect(success).toHaveBeenCalled()
    success.mockRestore()
  })

  it('submitBatch 部分失败时保留成功批次并提示失败数', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      if (seq === 2) throw new Error('方舟限流')
      return { run_id: 100 + seq, task_id: 200 + seq, seed: seq, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    const gen = useImageGen()
    const out = await gen.submitBatch([{ prompt: 'x' }, { prompt: 'x' }, { prompt: 'x' }])
    expect(out).toMatchObject({ succeeded: 2, failed: 1 })
    expect(out.failures[0]).toMatchObject({ index: 1, error: '方舟限流' })
    expect(error).toHaveBeenCalled()
    success.mockRestore()
    error.mockRestore()
  })

  it('submit 创建成功但刷新失败：仍返回 runId，不误报「提交失败」', async () => {
    mocks.createRun.mockResolvedValue({
      run_id: 8,
      task_id: 4,
      seed: 1,
      batch_dir: 'x',
      total: 1,
    })
    mocks.fetchRun.mockRejectedValue(new Error('网络抖动'))
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    const gen = useImageGen()

    const id = await gen.submit({ prompt: 'x' })

    expect(id).toBe(8)
    expect(gen.runId.value).toBe(8)
    expect(success).toHaveBeenCalled()
    expect(error).not.toHaveBeenCalled()
    success.mockRestore()
    error.mockRestore()
  })

  it('confirm 部分批次失败：返回已入库数量，不用整体失败抹掉成功批次', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 100 + seq, task_id: 200 + seq, seed: 1, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockImplementation(async (id: number) => ({
      ...RUN_DETAIL,
      run: { ...RUN_DETAIL.run, id, status: 'done', total: 1, done: 1 },
      items: [{ ...RUN_DETAIL.items[0], imported: false, url: `/u/${id}` }],
    }))
    mocks.confirmImport.mockResolvedValueOnce({ imported: 1, skipped: 0, ids: ['i'] })
    mocks.confirmImport.mockRejectedValueOnce(new Error('第二批坏了'))
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)
    const gen = useImageGen()

    await gen.submitBatch([{ prompt: 'x' }, { prompt: 'x' }])
    gen.selectAll()
    const imported = await gen.confirm()

    expect(imported).toBe(1)
    expect(success).toHaveBeenCalled()
    expect(error).toHaveBeenCalled()
    success.mockRestore()
    error.mockRestore()
  })

  it('submitBatch 合并展示多个姿态的候选，并共用同一个 group_id', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 100 + seq, task_id: 200 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockImplementation(async (id: number) => ({
      run: {
        ...RUN_DETAIL.run,
        id,
        status: 'done',
        total: 1,
        done: 1,
        model_key: 'seedream_5_0_flash',
        group_id: 'group',
      },
      items: [
        {
          filename: '01_seed-0.png',
          index: 1,
          seed: 0,
          size_bytes: 1,
          imported: false,
          url: `/u/${id}`,
        },
      ],
      task: null,
    }))
    mocks.confirmImport.mockResolvedValue({ imported: 1, skipped: 0, ids: ['i'] })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const gen = useImageGen()

    await gen.submitBatch([
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p1' },
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p2' },
    ])

    // 同一次提交的 payload 共用 group_id（否则历史里又会被拆成两行）
    const payloads = mocks.createRun.mock.calls.map((call) => call[0] as { group_id?: string })
    expect(payloads[0].group_id).toMatch(/^[a-f0-9]{32}$/)
    expect(payloads[1].group_id).toBe(payloads[0].group_id)

    // 候选区合并展示两个姿态的两张图（底层仍是两个独立批次）
    expect(gen.candidates.value).toHaveLength(2)
    expect(gen.candidates.value.map((item) => item.run_id)).toEqual([101, 102])
    expect(gen.candidates.value.map((item) => item.select_key)).toEqual([
      '101:01_seed-0.png',
      '102:01_seed-0.png',
    ])
    expect(gen.isGroup.value).toBe(true)
    expect(gen.stageText.value).toContain('2 个姿态合并显示')

    // 勾选后确认入库：按底层批次分别调用接口
    gen.selectAll()
    expect(await gen.confirm()).toBe(2)
    expect(mocks.confirmImport).toHaveBeenCalledTimes(2)
    expect(mocks.confirmImport).toHaveBeenCalledWith(101, ['01_seed-0.png'])
    expect(mocks.confirmImport).toHaveBeenCalledWith(102, ['01_seed-0.png'])

    success.mockRestore()
  })

  it('阶段文案覆盖「等待显存」与失败原因（前端要能解释在等什么）', async () => {
    mocks.fetchRun.mockResolvedValue({
      run: { ...RUN_DETAIL.run, status: 'waiting_vram' },
      items: [],
      // 等待秒数来自 task.result（runner 写的是任务侧，不是提交参数快照）
      task: {
        id: 3,
        status: 'running',
        progress: 0,
        result: { stage: 'waiting_vram', waited_seconds: 40, vram_free_gib: 2.3 },
      },
    })
    const gen = useImageGen()
    // 直接注入 detail 的路径：靠 submit 拉取
    mocks.createRun.mockResolvedValue({ run_id: 7, task_id: 3, seed: 1, batch_dir: 'x', total: 1 })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    await gen.submit({ prompt: 'x' })
    expect(gen.stageText.value).toContain('等待显存')
    expect(gen.stageText.value).toContain('40')
    expect(gen.stageText.value).toContain('2.3') // 顺带把空闲显存说出来

    mocks.fetchRun.mockResolvedValue({
      run: { ...RUN_DETAIL.run, status: 'failed', error: '显存不足：请关闭浏览器标签' },
      items: [],
    })
    await gen.submit({ prompt: 'x' })
    expect(gen.stageText.value).toContain('显存不足')
    success.mockRestore()
  })

  it('toggle / selectAll 只勾未入库的候选', async () => {
    mocks.createRun.mockResolvedValue({ run_id: 7, task_id: 3, seed: 1, batch_dir: 'x', total: 2 })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    await gen.submit({ prompt: 'x' })

    gen.toggle('01_seed-11.png')
    expect(gen.selected.value.has('01_seed-11.png')).toBe(true)
    gen.toggle('01_seed-11.png')
    expect(gen.selected.value.size).toBe(0)

    gen.selectAll()
    // 02 已入库 → 不该被选中
    expect([...gen.selected.value]).toEqual(['01_seed-11.png'])
    success.mockRestore()
  })

  it('confirm 把选中的文件名交给后端，并刷新候选状态', async () => {
    mocks.createRun.mockResolvedValue({ run_id: 7, task_id: 3, seed: 1, batch_dir: 'x', total: 2 })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    mocks.confirmImport.mockResolvedValue({ imported: 1, skipped: 0, ids: ['insp-1'] })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    await gen.submit({ prompt: 'x' })
    gen.toggle('01_seed-11.png')

    const imported = await gen.confirm()

    expect(imported).toBe(1)
    expect(mocks.confirmImport).toHaveBeenCalledWith(7, ['01_seed-11.png'])
    expect(success).toHaveBeenCalledWith(expect.stringContaining('已入库 1 张'))
    success.mockRestore()
  })

  it('confirm 在没选中时直接返回 0（不打扰后端）', async () => {
    const gen = useImageGen()
    expect(await gen.confirm()).toBe(0)
    expect(mocks.confirmImport).not.toHaveBeenCalled()
  })

  it('regenerate 对单张换 seed 重出并切到新批次', async () => {
    mocks.createRun.mockResolvedValue({ run_id: 7, task_id: 3, seed: 1, batch_dir: 'x', total: 2 })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    mocks.regenerateCandidate.mockResolvedValue({
      run_id: 9,
      task_id: 4,
      seed: 88888,
      original_seed: 11,
    })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    await gen.submit({ prompt: 'x' })
    const newId = await gen.regenerate(RUN_DETAIL.items[0])

    expect(newId).toBe(9)
    // 单批次不传 group_id（第四个参数为 undefined）
    expect(mocks.regenerateCandidate).toHaveBeenCalledWith(7, '01_seed-11.png', 0, undefined)
    expect(gen.runId.value).toBe(9)
    // 单批次场景保持替换：不残留多姿态分组
    expect(gen.groupRunIds.value).toEqual([])
    expect(gen.isGroup.value).toBe(false)
    expect(gen.lastSeed.value).toBe(88888)
    expect(success).toHaveBeenCalledWith(expect.stringContaining('88888'))
    success.mockRestore()
  })

  it('多姿态合并视图下 regenerate 并入当前分组，不切走整组', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 100 + seq, task_id: 200 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockImplementation(async (id: number) => ({
      run: {
        ...RUN_DETAIL.run,
        id,
        status: 'done',
        total: 1,
        done: 1,
        model_key: 'seedream_5_0_flash',
        group_id: 'group',
      },
      items: [
        {
          filename: '01_seed-0.png',
          index: 1,
          seed: 0,
          size_bytes: 1,
          imported: false,
          url: `/u/${id}`,
        },
      ],
      task: null,
    }))
    mocks.regenerateCandidate.mockResolvedValue({
      run_id: 9,
      task_id: 99,
      seed: null,
      original_seed: 0,
    })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    await gen.submitBatch([
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p1' },
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p2' },
    ])
    expect(gen.groupRunIds.value).toEqual([101, 102])
    // 合成 run 带 merged 标记，视图可区分「组批次」与真实单批
    expect(gen.run.value?.merged).toBe(true)

    const target = gen.candidates.value[0]
    const newId = await gen.regenerate(target)

    expect(mocks.regenerateCandidate).toHaveBeenCalledWith(101, '01_seed-0.png', 0, 'group')
    expect(newId).toBe(9)
    // 新批次追加进当前组，候选区 3 张仍合并展示（而不是只剩新批次 1 张）
    expect(gen.groupRunIds.value).toEqual([101, 102, 9])
    expect(gen.isGroup.value).toBe(true)
    expect(gen.candidates.value).toHaveLength(3)
    expect(gen.candidates.value.map((item) => item.run_id)).toEqual([101, 102, 9])
    expect(gen.runId.value).toBe(9)
    success.mockRestore()
  })

  it('旧数据多姿态组没有 group_id：regenerate 不伪造分组参数', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      return { run_id: 100 + seq, task_id: 200 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    // 旧批次没有 group_id（后端历史数据/旧提交）
    mocks.fetchRun.mockImplementation(async (id: number) => ({
      run: {
        ...RUN_DETAIL.run,
        id,
        status: 'done',
        total: 1,
        done: 1,
      },
      items: [
        {
          filename: '01_seed-0.png',
          index: 1,
          seed: 0,
          size_bytes: 1,
          imported: false,
          url: `/u/${id}`,
        },
      ],
      task: null,
    }))
    mocks.regenerateCandidate.mockResolvedValue({
      run_id: 9,
      task_id: 99,
      seed: null,
      original_seed: 0,
    })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    await gen.submitBatch([
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p1' },
      { prompt: 'x', model_key: 'seedream_5_0_flash', pose_id: 'p2' },
    ])
    const newId = await gen.regenerate(gen.candidates.value[0])

    expect(newId).toBe(9)
    expect(mocks.regenerateCandidate).toHaveBeenCalledWith(101, '01_seed-0.png', 0, undefined)
    // 分组合并语义不变：旧数据也继续并入当前组
    expect(gen.groupRunIds.value).toEqual([101, 102, 9])
    success.mockRestore()
  })

  it('reset 与单批成功动作都会清空旧失败批次提示', async () => {
    mocks.createRun.mockResolvedValue({ run_id: 7, task_id: 3, seed: 1, batch_dir: 'x', total: 2 })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    mocks.retryRun.mockResolvedValue({ run_id: 8, task_id: 4, seed: 2 })
    mocks.regenerateCandidate.mockResolvedValue({
      run_id: 9,
      task_id: 5,
      seed: 3,
      original_seed: 11,
    })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    // reset：旧批次失败提示跨批次清空
    gen.lastBatchFailures.value = [{ index: 0, payload: { prompt: 'x' }, error: '限流' }]
    gen.reset()
    expect(gen.lastBatchFailures.value).toEqual([])

    // 单批 submit 成功
    gen.lastBatchFailures.value = [{ index: 0, payload: { prompt: 'x' }, error: '限流' }]
    await gen.submit({ prompt: 'x' })
    expect(gen.lastBatchFailures.value).toEqual([])

    // retry 成功
    gen.lastBatchFailures.value = [{ index: 0, payload: { prompt: 'x' }, error: '限流' }]
    await gen.retry(7, 2)
    expect(gen.lastBatchFailures.value).toEqual([])

    // regenerate 成功
    gen.lastBatchFailures.value = [{ index: 0, payload: { prompt: 'x' }, error: '限流' }]
    await gen.regenerate(RUN_DETAIL.items[0])
    expect(gen.lastBatchFailures.value).toEqual([])
    success.mockRestore()
  })

  it('submitBatch 失败仅记录不自动重试；retryFailedBatches 只重发失败 payload', async () => {
    let seq = 0
    mocks.createRun.mockImplementation(async () => {
      seq += 1
      if (seq === 2) throw new Error('方舟限流')
      return { run_id: 100 + seq, task_id: 200 + seq, seed: null, batch_dir: 'x', total: 1 }
    })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const error = vi.spyOn(Message, 'error').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    const out = await gen.submitBatch([
      { prompt: 'x', pose_id: 'p1' },
      { prompt: 'x', pose_id: 'p2' },
      { prompt: 'x', pose_id: 'p3' },
    ])
    expect(out.failures).toHaveLength(1)
    expect(gen.lastBatchFailures.value).toHaveLength(1)
    expect(gen.lastBatchFailures.value[0].payload.pose_id).toBe('p2')

    // 用户没点重试前不会自动补发：仍是原来 3 次提交
    await Promise.resolve()
    expect(mocks.createRun).toHaveBeenCalledTimes(3)

    // 手动重试：只有失败 payload（p2）被重发一次
    mocks.createRun.mockClear()
    mocks.createRun.mockResolvedValue({
      run_id: 201,
      task_id: 301,
      seed: null,
      batch_dir: 'x',
      total: 1,
    })
    const retry = await gen.retryFailedBatches()

    expect(mocks.createRun).toHaveBeenCalledTimes(1)
    expect(mocks.createRun.mock.calls[0][0]).toMatchObject({ pose_id: 'p2', prompt: 'x' })
    expect(retry.succeeded).toBe(1)
    // 重试成功后失败列表清空，不再展示旧失败
    expect(gen.lastBatchFailures.value).toEqual([])
    success.mockRestore()
    error.mockRestore()
  })

  it('没有失败批次时 retryFailedBatches 不请求后端', async () => {
    const gen = useImageGen()
    const out = await gen.retryFailedBatches()
    expect(out).toEqual({ succeeded: 0, failed: 0, failures: [] })
    expect(mocks.createRun).not.toHaveBeenCalled()
  })

  it('discard 清空当前批次状态', async () => {
    mocks.createRun.mockResolvedValue({ run_id: 7, task_id: 3, seed: 1, batch_dir: 'x', total: 2 })
    mocks.fetchRun.mockResolvedValue(RUN_DETAIL)
    mocks.discardRun.mockResolvedValue({ removed_files: 2 })
    const success = vi.spyOn(Message, 'success').mockImplementation((() => {}) as never)
    const info = vi.spyOn(Message, 'info').mockImplementation((() => {}) as never)

    const gen = useImageGen()
    await gen.submit({ prompt: 'x' })
    await gen.discard()

    expect(mocks.discardRun).toHaveBeenCalledWith(7)
    expect(gen.run.value).toBeNull()
    expect(gen.runId.value).toBeNull()
    success.mockRestore()
    info.mockRestore()
  })
})

describe('档位目录缓存（探测 4.4 秒，先把档位列出来）', () => {
  const META = {
    qwen_2_1_uc_i2i: {
      label: 'Qwen-Image 2.1 未审查版',
      kind: 'i2i',
      defaults: {},
      uncensored: true,
    },
  }

  beforeEach(() => {
    localStorage.clear()
  })

  it('写入后能原样读出（含未审查标记与文案）', () => {
    writeCachedModelsMeta(META)
    expect(readCachedModelsMeta()).toEqual(META)
  })

  it('缓存形状不对（缺 label/kind）返回 null，不让坏数据喂给档位 UI', () => {
    localStorage.setItem(
      'fashion-inspo:generate:models-meta:v1',
      JSON.stringify({ old_model: { label: 1 } }),
    )
    expect(readCachedModelsMeta()).toBeNull()
  })

  it('没有缓存 / 缓存损坏 / 空目录都返回 null（退回「正在读取」而不是报错）', () => {
    expect(readCachedModelsMeta()).toBeNull()

    localStorage.setItem('fashion-inspo:generate:models-meta:v1', '{不是 json')
    expect(readCachedModelsMeta()).toBeNull()

    localStorage.setItem('fashion-inspo:generate:models-meta:v1', '[1,2]')
    expect(readCachedModelsMeta()).toBeNull()

    writeCachedModelsMeta({})
    expect(readCachedModelsMeta()).toBeNull()
  })
})
