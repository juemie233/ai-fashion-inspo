/**
 * taskPresentation 纯函数单测：任务结果文案汇总与两类任务归一化。
 *
 * 这些逻辑此前内联在 useTaskCenter 中，只能通过 mock axios + 实例化 composable
 * 间接覆盖；抽出为纯函数后，直接给原始对象断言即可，无需任何 mock。
 */

import { describe, expect, it } from 'vitest'
import {
  CANCELABLE_TASK_TYPES,
  GPU_EXCLUSIVE_TASK_TYPES,
  PAUSABLE_TASK_TYPES,
  cancelTaskConfirmText,
  describeRunningTask,
  formatKeywords,
  isCancelableTaskType,
  isGpuExclusiveTaskType,
  isPausedSettling,
  isPausableTaskType,
  normalizeQueueTask,
  normalizeScraperTask,
  parseMaxCount,
  summarizeResult,
  taskRowActions,
  type QueueTask,
  type ScraperTaskRaw,
} from './taskPresentation'

function makeQueueTask(over: Partial<QueueTask> = {}): QueueTask {
  return {
    id: 5,
    type: 'batch_analyze',
    status: 'pending',
    progress: 0,
    total: 10,
    done: 0,
    result: null,
    error: null,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...over,
  }
}

function makeScraperTask(over: Partial<ScraperTaskRaw> = {}): ScraperTaskRaw {
  return {
    id: 3,
    platform: 'xiaohongshu',
    status: 'pending',
    config: null,
    items_found: 0,
    items_added: 0,
    error: null,
    started_at: null,
    finished_at: null,
    created_at: '2026-01-01T00:00:00Z',
    ...over,
  }
}

describe('summarizeResult', () => {
  it('错误优先于 result 展示', () => {
    expect(summarizeResult('batch_analyze', { done: 5 }, '失败了')).toBe('失败了')
  })

  it('空/非对象 result 返回空串', () => {
    expect(summarizeResult('batch_analyze', null, null)).toBe('')
  })

  it('deduplicate 拼接删除数/释放空间/处理组数', () => {
    const text = summarizeResult(
      'deduplicate',
      { files_deleted: 4, freed_bytes: 2048, groups_processed: 3 },
      null,
    )
    expect(text).toContain('删除 4 个文件')
    expect(text).toContain('处理 3 组')
    // 2048 字节经 formatSize 渲染
    expect(text).toMatch(/释放\s/)
  })

  it('batch_delete 拼接删除数与释放空间', () => {
    expect(summarizeResult('batch_delete', { deleted_count: 2, freed_bytes: 0 }, null)).toBe(
      '删除 2 个素材 · 释放 0 B',
    )
  })

  it('batch_analyze 使用真实 result 的 success_count / failed_count（不再读 done）', () => {
    expect(summarizeResult('batch_analyze', { success_count: 8, failed_count: 2 }, null)).toBe(
      '成功 8 · 失败 2',
    )
  })

  it('batch_analyze 展示 auto_deleted / unavailable（有值时）', () => {
    expect(
      summarizeResult(
        'batch_analyze',
        { success_count: 5, failed_count: 1, auto_deleted: 3, unavailable: 2 },
        null,
      ),
    ).toBe('成功 5 · 失败 1 · 自动删除无穿搭内容 3 张 · 不可用 2')
    // 0 不占版面
    expect(
      summarizeResult(
        'batch_analyze',
        { success_count: 5, failed_count: 0, auto_deleted: 0, unavailable: 0 },
        null,
      ),
    ).toBe('成功 5 · 失败 0')
  })

  it('batch_analyze 旧数据（只有 done）仍兜底为「完成 N 张」', () => {
    expect(summarizeResult('batch_analyze', { done: 8 }, null)).toBe('完成 8 张')
  })

  it('multi_analyze 展示成功/失败数，含 unavailable / skipped 可选', () => {
    expect(
      summarizeResult(
        'multi_analyze',
        { success_count: 6, failed_count: 1, unavailable: 2, skipped: 3 },
        null,
      ),
    ).toBe('成功 6 · 失败 1 · 不可用 2 · 跳过 3')
    expect(summarizeResult('multi_analyze', { success_count: 4, failed_count: 0 }, null)).toBe(
      '成功 4 · 失败 0',
    )
  })

  it('apply_analysis 应用模式：显示「应用 X 个素材 · 失败 Y · 跳过 Z」', () => {
    expect(
      summarizeResult(
        'apply_analysis',
        { mode: 'apply', applied_count: 8, failed_count: 1, skipped_count: 2 },
        null,
      ),
    ).toBe('应用 8 个素材 · 失败 1 · 跳过 2')
    // 失败/跳过为 0 也展示（口径与 §6 一致）
    expect(
      summarizeResult(
        'apply_analysis',
        { mode: 'apply', applied_count: 9, failed_count: 0, skipped_count: 0 },
        null,
      ),
    ).toBe('应用 9 个素材 · 失败 0 · 跳过 0')
  })

  it('apply_analysis 回滚模式：显示「回滚 X 个素材 · 失败 Y · 跳过 Z」', () => {
    expect(
      summarizeResult(
        'apply_analysis',
        { mode: 'rollback', restored_count: 7, failed_count: 0, skipped_count: 1 },
        null,
      ),
    ).toBe('回滚 7 个素材 · 失败 0 · 跳过 1')
  })

  it('apply_analysis 计数缺失时给出动作兜底文案（不显示空白）', () => {
    expect(summarizeResult('apply_analysis', { mode: 'apply' }, null)).toBe('应用完成')
    expect(summarizeResult('apply_analysis', { mode: 'rollback' }, null)).toBe('回滚完成')
  })

  it('quality_check 拼接各计数，缺失字段跳过', () => {
    const text = summarizeResult('quality_check', { approved: 10, rejected: 2, failed: 1 }, null)
    expect(text).toContain('通过 10')
    expect(text).toContain('拒绝 2')
    expect(text).toContain('失败 1')
    expect(text).not.toContain('未判定')
  })

  it('未知类型返回空串', () => {
    expect(summarizeResult('some_new_type', { foo: 1 }, null)).toBe('')
  })

  it('vector_backfill 拼接向量入库与跳过统计', () => {
    const text = summarizeResult(
      'vector_backfill',
      { image_done: 120, text_done: 118, image_skipped: 0, text_skipped: 2 },
      null,
    )
    expect(text).toBe('图像向量 120 · 文本向量 118 · 跳过 2')
  })

  it('vector_backfill 文本嵌入失败要显式展示（不再并进「跳过」）', () => {
    // 文本嵌入超时（Ollama 被其它 AI 任务抢占）过去被算成「跳过」，任务显示成功
    // 却缺一片文本向量；现在必须是可见的失败数 + 已登记待重试
    const text = summarizeResult(
      'vector_backfill',
      { image_done: 50, text_done: 30, text_failed: 20, text_skipped: 0, image_skipped: 0 },
      null,
    )
    expect(text).toContain('文本失败 20（已登记待重试）')
    expect(text).not.toContain('跳过')
  })

  it('enrich_blogger_profile 拼接补全/抖音明细，ID 回填单独列出', () => {
    const text = summarizeResult(
      'enrich_blogger_profile',
      { updated: 12, skipped: 5, failed: 0, douyin_updated: 9, douyin_ids_filled: 7 },
      null,
    )
    expect(text).toBe('补全 12 · 抖音 IP 属地 9 · 抖音 ID 回填 7 · 跳过 5 · 失败 0')
  })

  it('enrich_blogger_profile：抖音 ID 回填为 0 时不占版面', () => {
    const text = summarizeResult(
      'enrich_blogger_profile',
      { updated: 0, skipped: 2, failed: 0, douyin_updated: 0, douyin_ids_filled: 0 },
      null,
    )
    expect(text).toBe('补全 0 · 跳过 2 · 失败 0')
  })

  it('blogger_avatar_fill 只报补上/跳过/失败三个数', () => {
    const text = summarizeResult(
      'blogger_avatar_fill',
      { updated: 380, skipped: 6, failed: 2 },
      null,
    )
    expect(text).toBe('补全 380 · 跳过 6 · 失败 2')
  })

  it('douyin_follow_sync 汇报关注列表与三类结果', () => {
    const text = summarizeResult(
      'douyin_follow_sync',
      { following_total: 120, followed: 8, not_followed: 110, unknown: 2 },
      null,
    )
    expect(text).toBe('关注列表 120 · 已关注 8 · 未关注 110 · 无法判断 2')
  })

  it('spider_xhs_fetch 汇报笔记/入库/跳过/失败统计', () => {
    const text = summarizeResult(
      'spider_xhs_fetch',
      { notes_found: 5, imported: 8, skipped_duplicate: 1, skipped_seen: 2, failed: 1 },
      null,
    )
    expect(text).toBe('笔记 5 · 入库 8 · 内容重复 1 · 已见 2 · 失败 1')
  })

  it('spider_xhs_fetch 评论模式汇报评论数', () => {
    const text = summarizeResult(
      'spider_xhs_fetch',
      { mode: 'comments', notes_found: 0, imported: 0, comments_count: 12 },
      null,
    )
    expect(text).toBe('笔记 0 · 入库 0 · 评论 12')
  })

  it('spider_xhs_fetch 无统计字段时回退采集完成', () => {
    expect(summarizeResult('spider_xhs_fetch', {}, null)).toBe('采集完成')
  })

  it('xhs_follow_sync 汇报关注列表与博主登记结果', () => {
    const text = summarizeResult(
      'xhs_follow_sync',
      { following_total: 15, created: 3, updated: 2, skipped: 1 },
      null,
    )
    expect(text).toBe('关注 15 · 新增 3 · 补全 2 · 跳过 1')
  })

  it('f2_import 入库量与计划量一致时只显示入库数', () => {
    const text = summarizeResult(
      'f2_import',
      { plan: { files: 12, skipped: { '已在库（内容相同）': 300 } }, import: { imported: 12 } },
      null,
    )
    expect(text).toBe('入库 12')
  })

  it('f2_import 有失败时补出计划量（完成态不再说「待入库」）', () => {
    const text = summarizeResult(
      'f2_import',
      { plan: { files: 12 }, import: { imported: 10, failed: 2 } },
      null,
    )
    expect(text).toBe('入库 10 · 计划 12')
  })

  it('f2_import 垃圾桶计数优先读结构化字段 trash_skipped', () => {
    const text = summarizeResult(
      'f2_import',
      {
        plan: { files: 0, trash_skipped: 3, skipped: {} },
        import: { imported: 0 },
      },
      null,
    )
    expect(text).toContain('已在垃圾桶 3')
  })

  it('f2_import 旧任务结果回退解析中文跳过原因', () => {
    const legacy = summarizeResult(
      'f2_import',
      {
        plan: { files: 0, skipped: { '已在垃圾桶（不重新导入）': 2 } },
        import: { imported: 0 },
      },
      null,
    )
    expect(legacy).toContain('已在垃圾桶 2')
  })

  it('f2_import 垃圾桶计数为 0 时不展示', () => {
    const none = summarizeResult(
      'f2_import',
      { plan: { files: 5, trash_skipped: 0, skipped: {} }, import: { imported: 5 } },
      null,
    )
    expect(none).not.toContain('垃圾桶')
  })

  it('f2_import 点赞入口（fetch_mode=like）标出「我的喜欢」', () => {
    const text = summarizeResult(
      'f2_import',
      { fetch_mode: 'like', plan: { files: 7 }, import: { imported: 7 } },
      null,
    )
    expect(text).toBe('我的喜欢 · 入库 7')
  })

  it('f2_import 报告自动登记的来源作者博主数（为 0 时不占版面）', () => {
    const withBloggers = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'like',
        plan: { files: 7 },
        import: { imported: 7 },
        bloggers: { created: 12, linked: 7 },
      },
      null,
    )
    expect(withBloggers).toBe('我的喜欢 · 入库 7 · 新登记博主 12')

    const none = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'like',
        plan: { files: 7 },
        import: { imported: 7 },
        bloggers: { created: 0, linked: 0, reused: 3 },
      },
      null,
    )
    expect(none).not.toContain('博主')
  })

  it('f2_import 报告跨模式重复合并（like ↔ collection 硬链接省下的空间）', () => {
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'collection',
        fetch: { merge: { linked: 95, saved_bytes: 45.2 * 1024 * 1024 } },
        plan: { files: 300 },
        import: { imported: 300 },
      },
      null,
    )
    expect(text).toContain('我的收藏')
    expect(text).toContain('合并跨模式重复 95 个')
    expect(text).toContain('省 45.2 MB')
  })

  it('没有合并到重复时不占版面（绝大多数运行）', () => {
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'like',
        fetch: { merge: { linked: 0, saved_bytes: 0, conflict: 0, failed: 0 } },
        plan: { files: 7 },
        import: { imported: 7 },
      },
      null,
    )
    expect(text).toBe('我的喜欢 · 入库 7')
  })

  it('result.notices 要展示出来（后端软失败提示不能静默）', () => {
    // 后端把「任务成功但有话要说」写进 result.notices：范围挡掉多少文件、批次清单写失败、
    // 归位失败…。为什么不写 error：worker 成功时会把 error 清成 None（实测），用户看不到。
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'collection',
        plan: { files: 12, scoped_out: 2613 },
        import: { imported: 12 },
        notices: ['未勾选的收藏夹跳过 2613 个文件'],
      },
      null,
    )
    expect(text).toContain('⚠ 未勾选的收藏夹跳过 2613 个文件')
  })

  it('「先扫描、后下载」报本次只下了哪几个收藏夹', () => {
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'collection',
        fetch: {
          collect: {
            folders: [
              { id: '111', name: '秘书OL', total: 96, works: 90 },
              { id: '333', name: '长黑高', total: 268, works: 20 },
            ],
            missing_folders: [],
          },
        },
        plan: { files: 110 },
        import: { imported: 110 },
      },
      null,
    )
    expect(text).toContain('按收藏夹下载 2 个夹 · 110 件')
  })

  it('勾选的夹已被删除时在结果里点出来', () => {
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'collection',
        fetch: {
          collect: {
            folders: [{ id: '111', name: '秘书OL', total: 1, works: 1 }],
            missing_folders: ['999'],
          },
        },
        plan: { files: 1 },
        import: { imported: 1 },
      },
      null,
    )
    expect(text).toContain('1 个夹已不存在')
  })

  it('报告下载前省下的重复下载（已在库跳过 / 复用已有文件）', () => {
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'collection',
        fetch: {
          collect: {
            folders: [{ id: '111', name: '秘书OL', total: 96, works: 96, skipped_existing: 40 }],
            skipped_existing: 40,
            prelinked: 12,
            missing_folders: [],
          },
        },
        plan: { files: 56 },
        import: { imported: 56 },
      },
      null,
    )
    expect(text).toContain('已在库跳过 40 件')
    expect(text).toContain('复用已有文件 12 个')
  })

  it('没有跳过任何作品时不占版面', () => {
    const text = summarizeResult(
      'f2_import',
      {
        fetch_mode: 'collection',
        fetch: {
          collect: {
            folders: [{ id: '111', name: '秘书OL', total: 3, works: 3, skipped_existing: 0 }],
            skipped_existing: 0,
            prelinked: 0,
            missing_folders: [],
          },
        },
        plan: { files: 3 },
        import: { imported: 3 },
      },
      null,
    )
    expect(text).toBe('我的收藏 · 入库 3 · 按收藏夹下载 1 个夹 · 3 件')
  })
})

describe('describeRunningTask', () => {
  it('f2 下载阶段：说明**正在跑**第几个作者（done 是已完成数，所以要 +1）', () => {
    // done 只在作者跑完才 +1：done=3 表示前 3 个已完成、正在跑第 4 个。
    // 曾直接显示 done/N，于是第一个作者期间是「第 0/1 个作者」（2026-10-01 用户报的）
    const text = describeRunningTask('f2_import', { stage: 'download' }, 'running', 3, 21)
    expect(text).toContain('第 4/21 个作者')
    expect(text).toContain('翻页')
  })

  it('f2 入库阶段：按文件计数，不再说作者', () => {
    const text = describeRunningTask('f2_import', { stage: 'import' }, 'running', 512, 11936)
    expect(text).toContain('第 512/11936 个文件')
    expect(text).not.toContain('作者')
  })

  it('排队/暂停有各自说明，暂停时强调产物保留', () => {
    expect(describeRunningTask('f2_import', null, 'pending', 0, 0)).toContain('排队')
    expect(describeRunningTask('f2_import', { stage: 'download' }, 'paused', 1, 21)).toContain(
      '保留',
    )
  })

  it('质量审核/批量分析暂停时也有说明（不能只有 f2 才有暂停文案）', () => {
    const text = describeRunningTask('quality_check', { stage: 'import' }, 'paused', 20, 100)
    expect(text).toContain('已暂停')
    expect(text).toContain('不重复')
    expect(describeRunningTask('batch_analyze', null, 'paused', 1, 2)).toContain('已暂停')
  })

  it('非 f2 任务或缺少阶段标记时不编造文案', () => {
    expect(describeRunningTask('batch_analyze', { stage: 'download' }, 'running', 1, 2)).toBe('')
    expect(describeRunningTask('f2_import', {}, 'running', 1, 2)).toBe('')
  })

  it('点赞入口（fetch_mode=like）的下载阶段说明全量翻页', () => {
    const text = describeRunningTask(
      'f2_import',
      { stage: 'download', fetch_mode: 'like' },
      'running',
      0,
      1,
    )
    expect(text).toContain('我的喜欢')
    expect(text).toContain('全量翻页')
    // 全量时进度条会因「无新文件」停在 0，文案要提前说明，别让用户以为卡死
    expect(text).toContain('进度条会停在 0')
  })

  it('点赞增量模式（like_max_counts>0）改说「只翻最近 N 条」', () => {
    const text = describeRunningTask(
      'f2_import',
      { stage: 'download', fetch_mode: 'like', like_max_counts: 150 },
      'running',
      0,
      0,
    )
    expect(text).toContain('增量：只翻最近 150 条点赞')
    expect(text).not.toContain('全量翻页')
  })

  it('like_max_counts=0 仍按全量口径描述（显式 0 与缺省一致）', () => {
    const text = describeRunningTask(
      'f2_import',
      { stage: 'download', fetch_mode: 'like', like_max_counts: 0 },
      'running',
      0,
      0,
    )
    expect(text).toContain('全量翻页')
  })

  it('点赞下载期把实时文件数写进文案（点赞总数未知，靠它判断在下载）', () => {
    const text = describeRunningTask(
      'f2_import',
      {
        stage: 'download',
        fetch_mode: 'like',
        download_progress: { files: 3517, bytes: 2048, added: 3163 },
      },
      'running',
      0,
      0,
    )
    expect(text).toContain('本次新增 3163 个文件')
    expect(text).toContain('目录内共 3517 个')
    expect(text).toContain('我的喜欢')
  })

  it('发布模式下载期：显示**正在跑**的作者（done+1）与已落盘文件数', () => {
    // done 只在作者跑完才 +1，所以第一个作者期间是 done=0/total=1：
    // 直接显示 done/N 会说成「第 0/1 个作者」（2026-10-01 用户报的那个 bug）
    const first = describeRunningTask(
      'f2_import',
      {
        stage: 'download',
        fetch_mode: 'post',
        download_progress: {
          files: 2145,
          bytes: 1024,
          added: 380,
          author_index: 1,
          author_total: 1,
          author: '唐思瑶ya',
        },
      },
      'running',
      0,
      1,
    )
    expect(first).toContain('第 1/1 个作者')
    expect(first).not.toContain('第 0/')
    expect(first).toContain('唐思瑶ya')
    expect(first).toContain('本次新增 380 个文件')
    expect(first).toContain('目录内共 2145 个')

    // 第 3 个作者正在跑（前两个已完成）→ 第 3/5
    const third = describeRunningTask(
      'f2_import',
      { stage: 'download', fetch_mode: 'post' },
      'running',
      2,
      5,
    )
    expect(third).toContain('第 3/5 个作者')
  })

  it('发布模式下载期没有实时统计时，至少不出现「第 0/N 个作者」', () => {
    const text = describeRunningTask(
      'f2_import',
      { stage: 'download', fetch_mode: 'post' },
      'running',
      0,
      1,
    )
    expect(text).toContain('第 1/1 个作者')
  })

  it('扫描与去重阶段单独说明（别让界面停在「下载中」）', () => {
    const text = describeRunningTask('f2_import', { stage: 'scan' }, 'running', 1, 1)
    expect(text).toContain('扫描与去重')
    expect(text).not.toContain('下载中')
  })

  it('入库后的博主登记阶段单独说明', () => {
    const text = describeRunningTask('f2_import', { stage: 'blogger' }, 'running', 1, 1)
    expect(text).toContain('登记来源作者博主')
    expect(text).toContain('不进下载白名单')
  })

  it('按收藏夹下载：用夹的真分母报进度（而不是按耗时估的软进度）', () => {
    const text = describeRunningTask(
      'f2_import',
      {
        stage: 'download',
        fetch_mode: 'collection',
        collect_progress: {
          works: 120,
          total_works: 1755,
          current: '长黑高',
          folders: [{ id: '111', name: '秘书OL', total: 96, works: 96 }],
        },
      },
      'running',
      1,
      31,
    )
    expect(text).toContain('只下勾选的收藏夹')
    expect(text).toContain('正在下载收藏夹「长黑高」')
    expect(text).toContain('已完成 1 个夹')
    expect(text).toContain('已处理 120/1755 件')
  })

  it('还没枚举到分母时也给得出「在取夹内清单」（不回落成平铺文案）', () => {
    const text = describeRunningTask(
      'f2_import',
      {
        stage: 'download',
        fetch_mode: 'collection',
        collect_progress: { works: 0, total_works: 0, current: '', folders: [] },
      },
      'running',
      0,
      3,
    )
    expect(text).toContain('正在逐夹列举作品')
  })
})

describe('normalizeQueueTask', () => {
  it('运行中的 f2 任务在「任务」列显示阶段说明而不是空白', () => {
    const t = normalizeQueueTask(
      makeQueueTask({
        type: 'f2_import',
        status: 'running',
        progress: 7,
        done: 4,
        total: 21,
        result: { stage: 'download', fetch: true },
      }),
    )
    expect(t.status).toBe('running')
    // done=4（已完成 4 个）→ 正在跑第 5 个；下文口径同 describeRunningTask 的下载阶段
    expect(t.detail).toContain('第 5/21 个作者')
  })

  it('pending 任务不标记 finished_at，target 取 total', () => {
    const t = normalizeQueueTask(makeQueueTask({ status: 'pending' }))
    expect(t.source).toBe('queue')
    expect(t.finished_at).toBeNull()
    expect(t.target).toBe(10)
    expect(t.title).toBeTruthy()
  })

  it('success 任务 finished_at 取 updated_at，并汇总 result 文案', () => {
    const t = normalizeQueueTask(
      makeQueueTask({
        status: 'completed',
        result: { done: 8 },
        updated_at: '2026-02-02T00:00:00Z',
      }),
    )
    expect(t.status).toBe('success')
    expect(t.finished_at).toBe('2026-02-02T00:00:00Z')
    expect(t.detail).toBe('完成 8 张')
  })

  it('success 任务使用真实 result 时展示成功/失败/自动删除', () => {
    const t = normalizeQueueTask(
      makeQueueTask({
        status: 'success',
        result: { success_count: 10, failed_count: 1, auto_deleted: 2, unavailable: 1 },
      }),
    )
    expect(t.detail).toBe('成功 10 · 失败 1 · 自动删除无穿搭内容 2 张 · 不可用 1')
  })

  it('claimed_by 原样带出（paused 且非空用于显示「暂停收尾中…」）', () => {
    const queue = normalizeQueueTask(makeQueueTask({ status: 'paused', claimed_by: 'worker-1' }))
    expect(queue.claimed_by).toBe('worker-1')
    expect(normalizeQueueTask(makeQueueTask({ status: 'pending' })).claimed_by).toBeNull()
  })

  it('f2 成功但 result 未回传时，用 done 兜底显示入库数', () => {
    const t = normalizeQueueTask(
      makeQueueTask({
        type: 'f2_import',
        status: 'success',
        done: 883,
        total: 883,
        result: null,
      }),
    )
    expect(t.detail).toBe('入库 883')
  })

  it('apply_analysis 标题按 mode 区分：应用分析结果 / 回滚分析结果', () => {
    const applied = normalizeQueueTask(
      makeQueueTask({
        type: 'apply_analysis',
        status: 'success',
        result: { mode: 'apply', applied_count: 9, failed_count: 0, skipped_count: 1 },
      }),
    )
    expect(applied.title).toBe('应用分析结果')
    expect(applied.detail).toBe('应用 9 个素材 · 失败 0 · 跳过 1')
    expect(applied.applyMode).toBe('apply')

    const rollback = normalizeQueueTask(
      makeQueueTask({
        type: 'apply_analysis',
        status: 'running',
        result: { mode: 'rollback' },
      }),
    )
    expect(rollback.title).toBe('回滚分析结果')
    expect(rollback.applyMode).toBe('rollback')
  })

  it('apply_analysis 运行中不编造阶段文案（标题/状态足够表达）', () => {
    const t = normalizeQueueTask(
      makeQueueTask({ type: 'apply_analysis', status: 'running', result: { mode: 'apply' } }),
    )
    expect(t.title).toBe('应用分析结果')
    expect(t.detail).toBe('')
  })

  it('非 apply_analysis 任务不设置 applyMode（保持既有别名/类型）', () => {
    expect(normalizeQueueTask(makeQueueTask({ type: 'batch_analyze' })).applyMode).toBeUndefined()
    expect(
      normalizeQueueTask(makeQueueTask({ type: 'f2_import', result: { fetch_mode: 'like' } }))
        .applyMode,
    ).toBeUndefined()
  })
})

describe('cancelTaskConfirmText（取消二次确认文案）', () => {
  it('apply_analysis 应用任务：说明快照回滚、未应用项不入快照、重跑不自动跳过', () => {
    const text = cancelTaskConfirmText({ type: 'apply_analysis', applyMode: 'apply' })
    expect(text).toContain('已应用的素材可以用快照回滚')
    expect(text).toContain('未应用的素材不会进入快照')
    expect(text).toContain('取消后重跑不会自动跳过已应用项')
  })

  it('apply_analysis 回滚任务：说明已恢复状态保留、可重试回滚从头恢复', () => {
    const text = cancelTaskConfirmText({ type: 'apply_analysis', applyMode: 'rollback' })
    expect(text).toContain('已恢复的状态会保留')
    expect(text).toContain('从头恢复快照内素材')
    expect(text).toContain('未恢复的素材不受影响')
  })

  it('apply_analysis 缺 applyMode 时按应用文案兜底（不误用通用文案）', () => {
    const text = cancelTaskConfirmText({ type: 'apply_analysis' })
    expect(text).toContain('已应用的素材可以用快照回滚')
  })

  it('apply_analysis 缺 applyMode 时也能按标题/摘要识别回滚任务', () => {
    expect(cancelTaskConfirmText({ type: 'apply_analysis', title: '回滚分析结果' })).toContain(
      '已恢复的状态会保留',
    )
    expect(
      cancelTaskConfirmText({ type: 'apply_analysis', detail: '回滚 9 个素材 · 失败 0' }),
    ).toContain('已恢复的状态会保留')
  })

  it('其它任务类型保持原有通用文案', () => {
    expect(cancelTaskConfirmText({ type: 'batch_analyze' })).toBe(
      '确定取消该任务？已下载的文件与已入库的素材都会保留，重跑自动跳过。',
    )
    expect(cancelTaskConfirmText({ type: 'f2_import', applyMode: undefined })).toBe(
      '确定取消该任务？已下载的文件与已入库的素材都会保留，重跑自动跳过。',
    )
  })
})

describe('normalizeScraperTask', () => {
  it('解析关键词与 max_count，平台名转中文', () => {
    const t = normalizeScraperTask(
      makeScraperTask({
        platform: 'xiaohongshu',
        config: JSON.stringify({ keywords: ['JK', '穿搭'], max_count: 50 }),
        items_found: 50,
        items_added: 20,
      }),
    )
    expect(t.source).toBe('scraper')
    expect(t.type).toBe('scraper')
    expect(t.target).toBe(50)
    expect(t.total).toBe(50)
    expect(t.done).toBe(20)
    expect(t.title).toContain('采集')
    expect(t.detail).toContain('关键词：JK、穿搭')
  })

  it('脏 config 不抛错，max_count 回退 0、关键词为空', () => {
    const t = normalizeScraperTask(makeScraperTask({ config: '{not json' }))
    expect(t.target).toBe(0)
    expect(t.detail).toBe('')
  })

  it('错误信息进入 detail', () => {
    const t = normalizeScraperTask(makeScraperTask({ error: '风控拦截' }))
    expect(t.detail).toContain('风控拦截')
    expect(t.claimed_by).toBeNull()
  })
})

describe('isPausedSettling（暂停收尾判定）', () => {
  it('只有 paused 且 claimed_by 非空才算暂停收尾中', () => {
    expect(isPausedSettling('paused', 'worker-1')).toBe(true)
    expect(isPausedSettling('paused', null)).toBe(false)
    expect(isPausedSettling('paused', '')).toBe(false)
    expect(isPausedSettling('running', 'worker-1')).toBe(false)
    expect(isPausedSettling('success', 'worker-1')).toBe(false)
  })
})

describe('formatKeywords / parseMaxCount', () => {
  it('formatKeywords 为空时返回空串', () => {
    expect(formatKeywords(null)).toBe('')
    expect(formatKeywords('{}')).toBe('')
  })

  it('parseMaxCount 对非数字/缺失返回 0', () => {
    expect(parseMaxCount(null)).toBe(0)
    expect(parseMaxCount('{"max_count":"x"}')).toBe(0)
  })
})

describe('isPausableTaskType（批量/组合分析、标签网络分析、质量审核、f2 一键获取、向量回填可暂停）', () => {
  it('六类任务返回 true', () => {
    expect(isPausableTaskType('tag_network_analyze')).toBe(true)
    expect(isPausableTaskType('batch_analyze')).toBe(true)
    expect(isPausableTaskType('multi_analyze')).toBe(true)
    // 质量审核与批量分析同一套「批次边界停」语义：已判定的写了 quality_status 与审核日志
    expect(isPausableTaskType('quality_check')).toBe(true)
    expect(isPausableTaskType('f2_import')).toBe(true)
    // 向量回填：每 _PROGRESS_EVERY 条一个检查点，暂停后已算向量落盘、恢复从断点续算
    expect(isPausableTaskType('vector_backfill')).toBe(true)
  })

  it('其他任务类型返回 false', () => {
    expect(isPausableTaskType('face_scan')).toBe(false)
    expect(isPausableTaskType('deduplicate')).toBe(false)
    expect(isPausableTaskType('')).toBe(false)
  })
})

describe('可暂停/可取消白名单内容锁定（与后端 app/routers/tasks.py 人工对齐）', () => {
  it('可暂停清单与后端一致', () => {
    // 后端 tests/test_tasks.py::test_whitelists_match_frontend_contract 锁同一份内容：
    // 任何一侧新增/删除类型都会让另一侧用例变红，避免「界面有按钮后端 400」
    expect([...PAUSABLE_TASK_TYPES].sort()).toEqual(
      [
        'batch_analyze',
        'f2_import',
        'multi_analyze',
        'quality_check',
        'tag_network_analyze',
        // 向量回填：执行器每个进度检查点读一次状态，暂停/取消都能停下并保留已算向量
        'vector_backfill',
      ].sort(),
    )
  })

  it('可取消清单与后端一致（含质量审核与批量/组合分析）', () => {
    expect([...CANCELABLE_TASK_TYPES].sort()).toEqual(
      [
        'batch_analyze',
        'face_match',
        'face_scan',
        'image_gen',
        'garment_extract',
        'f2_import',
        'multi_analyze',
        'quality_check',
        'tag_network_analyze',
        'vector_backfill',
        // 应用/回滚分析结果（apply_analysis）：逐条检查取消，已应用项留在快照中可回滚
        'apply_analysis',
      ].sort(),
    )
  })
})

describe('isCancelableTaskType（运行中可取消：与后端白名单对齐）', () => {
  it('f2 一键获取素材运行中可取消（执行器有停止逻辑，入口不能缺）', () => {
    expect(isCancelableTaskType('f2_import')).toBe(true)
  })

  it('人脸扫描/匹配与标签网络分析同样可取消', () => {
    expect(isCancelableTaskType('face_scan')).toBe(true)
    expect(isCancelableTaskType('face_match')).toBe(true)
    expect(isCancelableTaskType('tag_network_analyze')).toBe(true)
  })

  it('批量/组合分析与质量审核同样可取消（后端白名单一直允许，此前前端漏了 → 界面缺按钮）', () => {
    expect(isCancelableTaskType('batch_analyze')).toBe(true)
    expect(isCancelableTaskType('multi_analyze')).toBe(true)
    expect(isCancelableTaskType('quality_check')).toBe(true)
  })

  it('向量回填可取消（点「取消」后最多再处理一个检查点的量就停）', () => {
    expect(isCancelableTaskType('vector_backfill')).toBe(true)
  })

  it('应用/回滚分析结果（apply_analysis）可取消：取消后已应用素材仍可回滚', () => {
    expect(isCancelableTaskType('apply_analysis')).toBe(true)
  })

  it('不在白名单内的类型返回 false', () => {
    expect(isCancelableTaskType('deduplicate')).toBe(false)
    expect(isCancelableTaskType('')).toBe(false)
  })
})

describe('重负载互斥组（与后端 app/worker.py 人工对齐）', () => {
  it('清单内容与后端 GPU_EXCLUSIVE_TASK_TYPES 一致', () => {
    // 后端 tests/test_task_queue_priority.py::test_gpu_exclusive_group_covers_named_types
    // 锁同一份内容：任何一侧增删都会让对方用例变红
    expect([...GPU_EXCLUSIVE_TASK_TYPES].sort()).toEqual(
      [
        'batch_analyze',
        'face_match',
        'face_scan',
        'image_gen',
        'garment_extract',
        'multi_analyze',
        'quality_check',
        'vector_backfill',
      ].sort(),
    )
  })

  it('不吃 GPU 的类型不在组内（否则它们会陪着一起等）', () => {
    expect(isGpuExclusiveTaskType('f2_import')).toBe(false)
    expect(isGpuExclusiveTaskType('batch_delete')).toBe(false)
    expect(isGpuExclusiveTaskType('deduplicate')).toBe(false)
  })

  it('排队中的重负载任务说明「在等其它重负载任务」，而不是空白', () => {
    const text = describeRunningTask('quality_check', null, 'pending', 0, 0)
    expect(text).toContain('互斥')
    // 不吃 GPU 的任务不该套用这句（否则是假信息）
    expect(describeRunningTask('batch_delete', null, 'pending', 0, 0)).toBe('')
  })
})

describe('taskRowActions（任务列表按钮矩阵，与后端接收矩阵同口径）', () => {
  it('运行中：可暂停类型给「暂停」，可取消类型给「取消」', () => {
    expect(taskRowActions('running', 'vector_backfill', 'queue')).toEqual({
      canPause: true,
      canResume: false,
      canCancel: true,
      canDelete: false,
    })
    // 可取消但不可暂停（人脸扫描）：只有取消，没有暂停
    expect(taskRowActions('running', 'face_scan', 'queue')).toEqual({
      canPause: false,
      canResume: false,
      canCancel: true,
      canDelete: false,
    })
  })

  it('已暂停：可暂停类型给「恢复」+「取消」', () => {
    expect(taskRowActions('paused', 'vector_backfill', 'queue')).toEqual({
      canPause: false,
      canResume: true,
      canCancel: true,
      canDelete: false,
    })
  })

  it('已暂停但不是可暂停类型：不给取消（后端只对可暂停类型接受 paused→cancelled）', () => {
    // face_scan/face_match 可取消但不可暂停——它们的 paused 行若显示「取消」，点了必然 400
    expect(taskRowActions('paused', 'face_scan', 'queue')).toEqual({
      canPause: false,
      canResume: false,
      canCancel: false,
      canDelete: false,
    })
  })

  it('排队中：只给「删除」', () => {
    expect(taskRowActions('pending', 'quality_check', 'queue')).toEqual({
      canPause: false,
      canResume: false,
      canCancel: false,
      canDelete: true,
    })
  })

  it('采集任务不显示取消/删除到队列接口（source=scraper）', () => {
    const actions = taskRowActions('running', 'face_scan', 'scraper')
    expect(actions.canCancel).toBe(false)
    expect(actions.canDelete).toBe(false)
  })

  it('终态任务不给任何动作', () => {
    for (const status of ['success', 'failed', 'cancelled']) {
      expect(taskRowActions(status, 'vector_backfill', 'queue')).toEqual({
        canPause: false,
        canResume: false,
        canCancel: false,
        canDelete: false,
      })
    }
  })
})
