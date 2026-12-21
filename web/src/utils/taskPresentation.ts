/**
 * 任务展示纯函数：把后端任务队列 / 采集任务的原始数据归一化为 UnifiedTask，
 * 并把任务 result 汇总成直观的完成文案。
 *
 * 这是 deep module：interface 只暴露 summarizeResult / describeRunningTask /
 * compareUnifiedTasks / normalizeQueueTask / normalizeScraperTask，内部封装了各类任务的
 * 结果拼装、运行中阶段文案、状态归一化、平台与关键词展示、max_count 解析等规则。
 * 纯数据 → 数据，不接触 apiClient、路由或全局状态，因此可用一个普通对象入参
 * 在 vitest 中断言，无需 mock HTTP。
 *
 * useTaskCenter 只负责加载/筛选/分页/轮询/操作，展示规则集中在此复用。
 */

import type { TaskTypeContract, UnifiedTask } from '@/types/task'
import { TASK_TYPE_LABELS, SCRAPER_PLATFORM_LABELS, normalizeTaskStatus } from '@/utils/taskLabel'
import { formatSize } from '@/utils/format'
import { parseKeywords as parseKeywordsList } from '@/utils/scraperKeywords'

/** 任务队列原始条目（/api/tasks 返回项） */
export interface QueueTask {
  id: number
  type: string
  status: string
  progress: number
  total: number
  done: number
  result: Record<string, unknown> | null
  error: string | null
  created_at: string
  updated_at: string
  /** 认领执行器标识：paused 且非空表示执行器仍在暂停收尾（恢复/删除会 409） */
  claimed_by?: string | null
}

/**
 * 任务列表排序：运行中 → 排队中（created_at 正序，先入队先展示）→ 已暂停 →
 * 其余终态（后三者按 created_at 倒序，最新在前）。
 *
 * 与后端 `/api/tasks` 与 `/api/tasks/unified` 的排序口径一致；双端一致才不会
 * 出现「翻页时顺序跳变」。同时间用 id 兜底，队列条目优先于采集任务。
 *
 * 纯函数：入参是已归一化的任务，可在 vitest 里直接断言，无需 mock HTTP。
 */
export function compareUnifiedTasks(a: UnifiedTask, b: UnifiedTask): number {
  const rank = (status: string): number => {
    if (status === 'running') return 0
    if (status === 'pending') return 1
    if (status === 'paused') return 2
    return 3
  }
  const rankDiff = rank(a.status) - rank(b.status)
  if (rankDiff !== 0) return rankDiff
  const ta = new Date(a.created_at).getTime() || 0
  const tb = new Date(b.created_at).getTime() || 0
  if (a.status === 'pending') {
    if (ta !== tb) return ta - tb
    if (a.id !== b.id) return a.id - b.id
  } else {
    if (ta !== tb) return tb - ta
    if (a.id !== b.id) return b.id - a.id
  }
  if (a.source !== b.source) return a.source === 'queue' ? -1 : 1
  return 0
}

/** 支持「运行中暂停 / 已暂停恢复」的任务类型（与后端 _PAUSABLE_RUNNING_TYPES 对齐）：
 * - tag_network_analyze：标签网络分析（断点续算）
 * - batch_analyze / multi_analyze：AI 标签分析的批量/组合分析（worker 执行，
 *   暂停后恢复按「已成功跳过」幂等续算）
 * - quality_check：质量审核（同样按批次边界停；已判定的素材写了 quality_status
 *   与审核日志，恢复时只查剩下的 pending）
 * - f2_import：一键获取素材（已下载文件与已入库素材保留，恢复按内容判重续算）
 *
 * ⚠ 这份清单与后端 `app/routers/tasks.py` 的白名单靠人工对齐（跨语言无法共用常量），
 * 两侧都有用例锁内容——改一处必须同步另一处。
 */
export const PAUSABLE_TASK_TYPES = [
  'tag_network_analyze',
  'batch_analyze',
  'multi_analyze',
  'quality_check',
  'f2_import',
  'vector_backfill',
] as const

/** 支持「运行中取消」的任务类型（与后端 _CANCELABLE_RUNNING_TYPES 对齐）：
 * - face_scan / face_match：人脸扫描与匹配（增量语义，重跑自动跳过已扫部分）
 * - tag_network_analyze：标签网络分析（断点续算）
 * - f2_import：一键获取素材（取消后已下载文件与已入库素材保留）
 * - batch_analyze / multi_analyze：AI 标签分析的批量/组合分析（每批检查一次，
 *   已写入的分析日志与标签保留）
 * - apply_analysis：组合分析结果的批量应用/回滚（逐条检查取消，已应用项留在快照中，
 *   取消后仍可回滚；max_retries=0，避免自动重试破坏快照语义）
 * - quality_check：质量审核（每批检查一次，已判定的 quality_status 与审核日志保留）
 * - garment_extract：服饰单品提取（逐件与等显存期间检查取消，已出候选保留）
 * - vector_backfill：向量回填（每个进度检查点检查一次：已写入 LanceDB 的向量保留，
 *   剩余素材下次「一键向量化」或重新攒批时自动补上）
 *
 * ⚠ 这份清单与后端 `app/routers/tasks.py` 的白名单靠人工对齐（跨语言无法共用常量），
 * 两侧都有用例锁内容——改一处必须同步另一处，否则界面不显示按钮或后端直接 400。
 */
export const CANCELABLE_TASK_TYPES = [
  'face_scan',
  'face_match',
  'tag_network_analyze',
  'f2_import',
  'batch_analyze',
  'multi_analyze',
  'apply_analysis',
  'quality_check',
  'vector_backfill',
  'image_gen',
  'garment_extract',
] as const

/** 重负载任务类型（组内全局串行）：与后端 app/worker.py 的 GPU_EXCLUSIVE_TASK_TYPES 对齐。
 *
 * 组内任务都吃同一份稀缺资源（CLIP 图像编码 / VLM 视觉推理 / 人脸推理；face_match
 * 是整批 numpy 但同样打满 CPU 与数据库），后端认领时保证组内不并发。
 * 前端只需要它来解释「排队中」：被互斥挡住的排队不是故障，也不是 worker 没起来。
 *
 * ⚠ 与后端靠人工对齐（跨语言无法共用常量），两侧都有用例锁内容——改一处必须同步
 * 另一处（后端 tests/test_task_queue_priority.py，前端本文件所在目录的用例）。
 */
export const GPU_EXCLUSIVE_TASK_TYPES = [
  'vector_backfill',
  'quality_check',
  'batch_analyze',
  'multi_analyze',
  'face_scan',
  'face_match',
  // ComfyUI 出图 / 服饰单品提取：与 Ollama 抢同一块显存（后端 worker.py 同步维护）
  'image_gen',
  'garment_extract',
] as const

/** 后端契约覆盖层：启动时拉取 /api/tasks/types；失败时保留上面的内置默认值。 */
let pausableTypes: ReadonlySet<string> = new Set(PAUSABLE_TASK_TYPES)
let cancelableTypes: ReadonlySet<string> = new Set(CANCELABLE_TASK_TYPES)
let gpuExclusiveTypes: ReadonlySet<string> = new Set(GPU_EXCLUSIVE_TASK_TYPES)

/** 应用后端任务类型契约（数组为空也视为有效覆盖，便于后端下线某类动作）。 */
export function applyTaskTypeContract(contract: TaskTypeContract): void {
  pausableTypes = new Set(contract.pausable)
  cancelableTypes = new Set(contract.cancelable)
  gpuExclusiveTypes = new Set(contract.gpu_exclusive)
}

/** 判断任务类型是否支持暂停/恢复（任务列表与批量任务卡片的按钮显示统一走这里） */
export function isPausableTaskType(type: string): boolean {
  return pausableTypes.has(type)
}

/** 判断任务类型是否支持运行中取消（任务列表的取消按钮显示走这里） */
export function isCancelableTaskType(type: string): boolean {
  return cancelableTypes.has(type)
}

/** 判断任务类型是否属重负载互斥组（排队文案据此解释「为什么还没开始」） */
export function isGpuExclusiveTaskType(type: string): boolean {
  return gpuExclusiveTypes.has(type)
}

/** 任务行可执行的动作（任务列表「操作」列按钮的唯一判据） */
export interface TaskRowActions {
  /** 运行中且可暂停 → 显示「暂停」 */
  canPause: boolean
  /** 已暂停且可暂停 → 显示「恢复」 */
  canResume: boolean
  /** 可取消：运行中看可取消白名单；已暂停看**可暂停**白名单；采集任务不走这里 */
  canCancel: boolean
  /** 排队中 → 显示「删除」（队列任务物理删除，采集任务仅标记 cancelled） */
  canDelete: boolean
}

/**
 * 汇总一行的可用动作，与后端 app/routers/tasks.py 的接收矩阵严格同口径：
 * - `running` + 可暂停 → 可暂停；`running` + 可取消 → 可取消
 * - `paused` + 可暂停 → 可恢复；`paused` + **可暂停** → 可取消
 *   （后端只对可暂停类型接受 paused→cancelled：`face_scan`/`face_match` 可取消但
 *   不可暂停，它们的 paused 行不能显示「取消」，否则点了必然 400）
 * - `pending` → 可删除
 *
 * 为什么收敛成一个纯函数：原先四个条件分散在 TaskList.vue 的 render 函数里，
 * 既容易与后端漂移，又没法测——`a-table` 在测试环境未注册，行内 render 根本
 * 挂不出来（组件级用例覆盖不到）。这里是唯一判据，用例直接断言它。
 */
export function taskRowActions(
  status: string,
  type: string,
  source: UnifiedTask['source'],
): TaskRowActions {
  const pausable = isPausableTaskType(type)
  return {
    canPause: status === 'running' && pausable,
    canResume: status === 'paused' && pausable,
    canCancel:
      source === 'queue' &&
      ((status === 'running' && isCancelableTaskType(type)) || (status === 'paused' && pausable)),
    canDelete: status === 'pending',
  }
}

/**
 * 任务是否处于「暂停收尾中」：状态已 paused，但执行器尚未在批次边界退出
 * （claimed_by 非空）。此时后端恢复/删除会返回 409，界面要给出提示并禁用这两个操作。
 */
export function isPausedSettling(status: string, claimedBy?: string | null): boolean {
  return status === 'paused' && Boolean(claimedBy)
}

/**
 * 任务列表「取消」二次确认文案。
 *
 * `apply_analysis` 应用/回滚共用类型，取消语义与普通任务不同：
 * - apply：已应用素材可用快照回滚，未应用项不进入快照；取消后重跑不会自动跳过已应用项；
 * - rollback：已恢复状态保留，可重试回滚从头恢复快照内素材；
 * 其它类型保持原有通用文案（f2 下载/入库产物保留、重跑跳过）。
 */
export function cancelTaskConfirmText(
  task: Pick<UnifiedTask, 'type' | 'applyMode'> & Partial<Pick<UnifiedTask, 'title' | 'detail'>>,
): string {
  if (task.type === 'apply_analysis') {
    // applyMode 由 normalizeQueueTask 从 result.mode 带出；旧数据/手工构造行再按标题/摘要兜底识别回滚
    const isRollback =
      task.applyMode === 'rollback' ||
      task.title === '回滚分析结果' ||
      (typeof task.detail === 'string' && task.detail.startsWith('回滚'))
    if (isRollback) {
      return '确定取消该回滚任务？已恢复的状态会保留；可稍后重新发起回滚，从头恢复快照内素材（未恢复的素材不受影响）。'
    }
    return '确定取消该应用任务？已应用的素材可以用快照回滚，未应用的素材不会进入快照；取消后重跑不会自动跳过已应用项。'
  }
  return '确定取消该任务？已下载的文件与已入库的素材都会保留，重跑自动跳过。'
}

/** 采集任务原始条目（/api/scraper/tasks 返回项） */
export interface ScraperTaskRaw {
  id: number
  platform: string
  status: string
  config: string | null
  items_found: number
  items_added: number
  error: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
}

/**
 * 根据任务 result 生成直观的完成统计（成功任务的「干成了什么」）。
 *
 * @param type 任务类型
 * @param result 后端返回的 result 对象
 * @param error 错误信息（优先展示）
 */
export function summarizeResult(
  type: string,
  result: Record<string, unknown> | null,
  error: string | null,
): string {
  if (error) return error
  if (!result || typeof result !== 'object') return ''
  const r = result as Record<string, unknown>
  switch (type) {
    case 'vector_backfill':
      // 向量回填：展示图像/文本向量入库与跳过统计，替代抽象的「N/N」。
      // text_failed 单独列出：文本嵌入失败（Ollama 被其它 AI 任务抢占而超时）过去被
      // 并进「跳过」，任务显示成功却缺一片向量；现在它是失败数，必须让用户看见。
      return [
        r.image_done != null ? `图像向量 ${r.image_done}` : '',
        r.text_done != null ? `文本向量 ${r.text_done}` : '',
        r.text_failed ? `文本失败 ${r.text_failed}（已登记待重试）` : '',
        r.image_skipped || r.text_skipped
          ? `跳过 ${(Number(r.image_skipped) || 0) + (Number(r.text_skipped) || 0)}`
          : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'deduplicate':
      return [
        r.files_deleted != null ? `删除 ${r.files_deleted} 个文件` : '',
        r.freed_bytes != null ? `释放 ${formatSize(Number(r.freed_bytes))}` : '',
        r.groups_processed != null ? `处理 ${r.groups_processed} 组` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'batch_delete':
      return [
        r.deleted_count != null ? `删除 ${r.deleted_count} 个素材` : '',
        r.freed_bytes != null ? `释放 ${formatSize(Number(r.freed_bytes))}` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'batch_analyze': {
      // 真实 result 以 success_count/failed_count 为准；done 仅用于旧数据兜底。
      // auto_deleted/unavailable 是批量分析特有的数据语义：前者表示被模型判定
      // 「无穿搭内容」并物理删除的图片数（不进垃圾桶、不可恢复），必须让用户看见。
      const success = r.success_count
      const failed = r.failed_count
      if (success != null || failed != null) {
        return [
          success != null ? `成功 ${success}` : '',
          failed != null ? `失败 ${failed}` : '',
          Number(r.auto_deleted) > 0 ? `自动删除无穿搭内容 ${r.auto_deleted} 张` : '',
          Number(r.unavailable) > 0 ? `不可用 ${r.unavailable}` : '',
        ]
          .filter(Boolean)
          .join(' · ')
      }
      return r.done != null ? `完成 ${r.done} 张` : ''
    }
    case 'multi_analyze':
      // 组合分析：每个组合项独立计数（success_count/failed_count），
      // 可选展示 unavailable（分析源不可用）/ skipped（不存在或类型不支持）。
      return [
        r.success_count != null ? `成功 ${r.success_count}` : '',
        r.failed_count != null ? `失败 ${r.failed_count}` : '',
        Number(r.unavailable) > 0 ? `不可用 ${r.unavailable}` : '',
        Number(r.skipped) > 0 ? `跳过 ${r.skipped}` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'apply_analysis': {
      // 应用/回滚共用任务类型：按 result.mode 区分动作与计数键（apply 用 applied_count，
      // rollback 用 restored_count）。失败/跳过为 0 也展示（与 §6 摘要口径一致），
      // 字段缺失才省略；result 尚未落计数时给「应用完成/回滚完成」兜底，避免任务行空白。
      const rollback = r.mode === 'rollback'
      const verb = rollback ? '回滚' : '应用'
      const doneCount = rollback ? r.restored_count : r.applied_count
      const parts = [
        doneCount != null ? `${verb} ${doneCount} 个素材` : '',
        r.failed_count != null ? `失败 ${r.failed_count}` : '',
        r.skipped_count != null ? `跳过 ${r.skipped_count}` : '',
      ].filter(Boolean)
      return parts.length > 0 ? parts.join(' · ') : `${verb}完成`
    }
    case 'quality_check':
      return [
        r.approved != null ? `通过 ${r.approved}` : '',
        r.rejected != null ? `拒绝 ${r.rejected}` : '',
        r.pending != null ? `未判定 ${r.pending}` : '',
        r.failed != null ? `失败 ${r.failed}` : '',
        r.ai_generated ? `疑似 AI ${r.ai_generated}` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'enrich_blogger_profile':
      return [
        r.updated != null ? `补全 ${r.updated}` : '',
        // 其中抖音 IP 属地（离线读 f2 用户库）单独说明，否则「补全 N」看不出干了什么
        r.douyin_updated ? `抖音 IP 属地 ${r.douyin_updated}` : '',
        // 其中「按昵称唯一命中补上 sec_user_id」的位数：补不上 ID 就补不了属地，
        // 这一步干了多少要看得见（0 不显示，避免日常噪音）
        r.douyin_ids_filled ? `抖音 ID 回填 ${r.douyin_ids_filled}` : '',
        r.skipped != null ? `跳过 ${r.skipped}` : '',
        r.failed != null ? `失败 ${r.failed}` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'douyin_follow_sync':
      return (
        [
          r.following_total != null ? `关注列表 ${r.following_total}` : '',
          r.followed != null ? `已关注 ${r.followed}` : '',
          r.not_followed != null ? `未关注 ${r.not_followed}` : '',
          r.unknown ? `无法判断 ${r.unknown}` : '',
        ]
          .filter(Boolean)
          .join(' · ') || '同步完成'
      )
    case 'xhs_follow_sync':
      return (
        [
          r.following_total != null ? `关注 ${r.following_total}` : '',
          r.created ? `新增 ${r.created}` : '',
          r.updated ? `补全 ${r.updated}` : '',
          r.skipped ? `跳过 ${r.skipped}` : '',
        ]
          .filter(Boolean)
          .join(' · ') || '同步完成'
      )
    case 'spider_xhs_fetch':
      return (
        [
          r.notes_found != null ? `笔记 ${r.notes_found}` : '',
          r.imported != null ? `入库 ${r.imported}` : '',
          r.comments_count ? `评论 ${r.comments_count}` : '',
          r.skipped_duplicate ? `内容重复 ${r.skipped_duplicate}` : '',
          r.skipped_seen ? `已见 ${r.skipped_seen}` : '',
          r.failed ? `失败 ${r.failed}` : '',
        ]
          .filter(Boolean)
          .join(' · ') || '采集完成'
      )
    case 'blogger_avatar_fill':
      // 头像补全：只报「补上 / 跳过（没有来源）/ 失败」三个数，明细在结果面板
      return [
        r.updated != null ? `补全 ${r.updated}` : '',
        r.skipped != null ? `跳过 ${r.skipped}` : '',
        r.failed != null ? `失败 ${r.failed}` : '',
      ]
        .filter(Boolean)
        .join(' · ')
    case 'f2_import': {
      // f2 一键获取素材：本次入库量 + 导入计划的分层跳过。
      // 「已在垃圾桶」单独列出——它意味着用户主动丢弃过该内容，不会重新导入，
      // 想恢复要去垃圾桶还原（数字为 0 时不展示，避免日常噪音）。
      // 计数优先读结构化字段 plan.trash_skipped（后端跳过原因的中文文案改动
      // 不该让前端静默失效）；旧任务结果没有该字段时回退解析文案。
      const plan = (r.plan || {}) as Record<string, unknown>
      const skipped = (plan.skipped || {}) as Record<string, number>
      const imported = (r.import || {}) as Record<string, unknown>
      // 来源作者博主补登记（「我的喜欢」入库后）：只报新建数，复用/绑定不占版面
      const bloggers = (r.bloggers || {}) as Record<string, unknown>
      const bloggerCreated = Number(bloggers.created ?? 0) || 0
      const importedCount = Number(imported.imported ?? 0) || 0
      const planned = Number(plan.files ?? 0) || 0
      const trash = Number(plan.trash_skipped ?? skipped['已在垃圾桶（不重新导入）'] ?? 0) || 0
      // 后端 result.notices：「任务成功但有话要说」（范围挡掉多少文件、批次清单写失败、
      // 归位失败…）。为什么不走 error 字段：worker 成功时会把 error 清成 None，写在那里
      // 用户永远看不到（实测），所以后端改写成 notices，这里负责展示。
      const notices = Array.isArray(r.notices) ? r.notices.map((n) => `⚠ ${String(n)}`) : []
      return [
        // 「我的列表」入口（点赞/收藏）与博主主页入口同类型，靠 fetch_mode 区分
        r.fetch_mode === 'collection' ? '我的收藏' : r.fetch_mode === 'like' ? '我的喜欢' : '',
        imported.imported != null ? `入库 ${imported.imported}` : '',
        // 计划数与实际入库数一致时不重复展示；不一致（有失败）才补一句计划量
        planned && planned !== importedCount ? `计划 ${planned}` : '',
        trash ? `已在垃圾桶 ${trash}` : '',
        bloggerCreated ? `新登记博主 ${bloggerCreated}` : '',
        // 「先扫描、后下载」：本次只下了哪几个收藏夹（没勾的夹一件都没下）
        collectFolderText(r),
        // 收藏模式：本批素材归位到「抖音入库自动收藏」收藏夹（二级按抖音收藏夹）
        collectText(r),
        // 「我的列表」模式：下载结束后跨模式重复合并（like ↔ collection → 硬链接）
        mergeText(r),
        ...notices,
      ]
        .filter(Boolean)
        .join(' · ')
    }
    default:
      return ''
  }
}

/**
 * f2 **下载期间**的实时统计文案（后端 result.download_progress，三种下载入口共用）。
 *
 * 下载总数事先未知（点赞要翻到底、单个作者内部也没有分母），进度条只能给软进度；
 * 这段文字才是给用户的证据：文件数在涨 = f2 在干活，「本次新增」为 0 = 这一轮没有新作品。
 * 注意全量模式下**零新增时软进度也可能看起来不动**，所以这段文案比进度条更可信。
 */
function downloadProgressText(r: Record<string, unknown>): string {
  const lp = (r.download_progress || {}) as Record<string, unknown>
  const files = Number(lp.files ?? 0) || 0
  if (!files && !Number(lp.added ?? 0)) return ''
  const bytes = Number(lp.bytes ?? 0) || 0
  const added = Number(lp.added ?? 0) || 0
  const size = bytes ? ` / ${formatSize(bytes)}` : ''
  return `本次新增 ${added} 个文件 · 目录内共 ${files} 个${size}`
}

/**
 * 收藏模式的收藏夹归位结果（后端 result.collection）：按抖音收藏夹归位了多少条、
 * 建了几个二级收藏夹。没有该字段（其它模式）时返回空串。
 *
 * 注意**一级恒不装素材**（added/skipped 恒为 0），真正的数字是 attributed（按夹归位）
 * 与 unclassified（没有归属、落进二级「未分类收藏」的条数）。
 */
function collectText(r: Record<string, unknown>): string {
  const c = (r.collection || {}) as Record<string, unknown>
  const name = typeof c.name === 'string' && c.name ? c.name : ''
  if (!name) return ''
  const attributed = Number(c.attributed ?? 0) || 0
  const unclassified = Number(c.unclassified ?? 0) || 0
  const total = attributed + unclassified
  const folders = Number(c.folder_count ?? 0) || 0
  if (!total && !folders) return ''
  const parts = [`「${name}」归位 ${total} 条`]
  if (folders) parts.push(`二级收藏夹 ${folders} 个`)
  if (unclassified) parts.push(`其中未分类 ${unclassified} 条`)
  return parts.join(' · ')
}

/**
 * 跨模式重复合并的结果文案（后端 result.fetch.merge）。
 *
 * 背景：f2 判断「这个作品下过没有」只看**当前模式目录里有没有同名文件**（它没有
 * 下载台账），所以同一作品既被点赞又被收藏时，两个目录各下一份、各存一份。后端在
 * 下载结束后把「同名 + 内容完全相同」的那些合并成硬链接——两个目录里文件都还在
 * （f2 两侧的跳过逻辑继续有效），磁盘只占一份。没合并到东西时不占版面。
 */
function mergeText(r: Record<string, unknown>): string {
  const fetch = (r.fetch || {}) as Record<string, unknown>
  const merge = (fetch.merge || {}) as Record<string, unknown>
  const linked = Number(merge.linked ?? 0) || 0
  if (!linked) return ''
  const saved = Number(merge.saved_bytes ?? 0) || 0
  return `合并跨模式重复 ${linked} 个${saved ? ` · 省 ${formatSize(saved)}` : ''}`
}

/**
 * 「按选中收藏夹下载」的进度文案（后端 result.collect_progress）。
 *
 * 与平铺收藏的区别：分母是真的——各夹 total_number 之和，所以这里能给出
 * 「已处理 n/m 件」与当前夹；平铺模式只能按耗时给软进度（点赞/收藏总数要翻到底才知道）。
 * 没有该字段（平铺模式 / 尚未开始逐夹枚举）时返回空串，回落到原有文案。
 */
function collectProgressText(r: Record<string, unknown>): string {
  // 该字段只由「按选中收藏夹下载」那条链路写入，因此**用字段存在与否**判定走哪条文案：
  // 刚进入下载阶段时各计数还是 0（夹清单要 1~2 秒才回来），此时也该说「逐夹列举作品」，
  // 而不是回落成平铺收藏的文案（用户明明勾了夹，文案却说在翻整个收藏列表）。
  if (r.collect_progress == null) return ''
  const cp = (r.collect_progress || {}) as Record<string, unknown>
  const folders = Array.isArray(cp.folders) ? cp.folders : []
  const works = Number(cp.works ?? 0) || 0
  const totalWorks = Number(cp.total_works ?? 0) || 0
  const current = typeof cp.current === 'string' ? cp.current : ''
  const at = current ? `正在下载收藏夹「${current}」` : '正在逐夹列举作品'
  const doneFolders = `已完成 ${folders.length} 个夹`
  const worksText = totalWorks
    ? `已处理 ${works}/${totalWorks} 件`
    : `已处理 ${works} 件（正在取夹内清单）`
  return `只下勾选的收藏夹：${at} · ${doneFolders} · ${worksText}；已下载过的作品会自动跳过`
}

/**
 * 「按选中收藏夹下载」的完成文案（后端 result.fetch.collect）。
 *
 * 「先扫描、后下载」的那条链路才会写这个字段：这里报「下了几个夹、共处理多少件」，
 * 让用户一眼看到自己勾掉的那些夹确实一件都没下。平铺收藏没有它，返回空串。
 */
function collectFolderText(r: Record<string, unknown>): string {
  const fetch = (r.fetch || {}) as Record<string, unknown>
  const collect = (fetch.collect || {}) as Record<string, unknown>
  const folders = Array.isArray(collect.folders) ? collect.folders : []
  if (!folders.length) return ''
  const works = folders.reduce(
    (sum, f) => sum + (Number((f as Record<string, unknown>).works ?? 0) || 0),
    0,
  )
  const missing = Array.isArray(collect.missing_folders) ? collect.missing_folders.length : 0
  // 下载前的过滤成效：已在库而整件跳过 / 从同类目录预链接（都没产生下载）
  const skipped = Number(collect.skipped_existing ?? 0) || 0
  const prelinked = Number(collect.prelinked ?? 0) || 0
  const saved: string[] = []
  if (skipped) saved.push(`已在库跳过 ${skipped} 件`)
  if (prelinked) saved.push(`复用已有文件 ${prelinked} 个`)
  return [
    `按收藏夹下载 ${folders.length} 个夹 · ${works} 件`,
    missing ? `（${missing} 个夹已不存在）` : '',
    saved.length ? `· ${saved.join(' · ')}` : '',
  ].join('')
}

/**
 * 运行中任务的阶段文案（未结束的任务在「任务」列标题下显示这一行）。
 *
 * 为什么需要：进度条只给百分比，长时间任务（尤其 f2 获取素材）会出现「1% 挂了
 * 好几分钟」的观感，用户无法判断是在正常干活还是卡住了。原 f2 获取素材的下载阶段
 * 逐作者串行且作者历史要翻页，单个作者就可能几分钟——这里把阶段、计数和预期
 * 耗时讲清楚。
 *
 * @param type 任务类型
 * @param result 后端返回的 result（含 stage 阶段标记）
 * @param status 原始状态（pending/running/paused）
 * @param done 已完成计数（下载阶段=作者数，入库阶段=文件数）
 * @param total 总数（与 done 同口径）
 */
export function describeRunningTask(
  type: string,
  result: Record<string, unknown> | null,
  status: string,
  done: number,
  total: number,
): string {
  // 暂停文案对所有可暂停类型都适用（f2 说「产物保留」，其余说「已处理的记入结果、恢复不重复」），
  // 因此放在 f2 专属分支之前——否则质量审核/批量分析暂停后会一行说明都没有
  if (status === 'paused') {
    return type === 'f2_import'
      ? '已暂停：已下载的文件与已入库素材都保留，可继续/重跑'
      : '已暂停：已处理的素材已记入结果，点「继续」从断点接着跑（已处理的不重复）'
  }
  // 重负载任务之间的互斥等待要说清楚：后端组内全局串行，所以「排队中」可能是被
  // 另一个重负载任务挡住，而不是 worker 没起来——不解释会被误判成卡住/故障。
  // 只描述规则本身（不说「当前正有任务在跑」），因此不受任务列表分页影响，永远为真。
  if (status === 'pending' && isGpuExclusiveTaskType(type)) {
    return '排队中：与其它重负载任务（分析 / 审核 / 人脸 / 回填）互斥，待其结束后自动开始'
  }
  if (type !== 'f2_import') return ''
  if (status === 'pending') return '排队中：等待 worker 认领'
  const r = (result || {}) as Record<string, unknown>
  const stage = typeof r.stage === 'string' ? r.stage : ''
  const personalMode = r.fetch_mode === 'like' || r.fetch_mode === 'collection'
  const collectMode = r.fetch_mode === 'collection'
  const listLabel = collectMode ? '我的收藏' : '我的喜欢'
  const listName = collectMode ? '收藏' : '点赞'
  const count = total > 0 ? `第 ${done}/${total} ` : ''
  if (stage === 'download') {
    if (personalMode) {
      // 「先扫描、后下载」（按选中收藏夹）：逐夹枚举作品后交给 f2 下载器，
      // 分母是各夹 total_number 之和（真分母），比平铺模式的软进度可信
      const byFolder = collectProgressText(r)
      if (byFolder) return byFolder
      // 「我的列表」模式：f2 的分页没有「遇到已下载就停」，全量时要空翻到底（每页固定
      // 等一次 timeout）；`like_max_counts>0` 时只翻最近 N 条（列表最新在前），快得多。
      // 注：f2 的点赞/收藏模式**不读 `-i`**，日期窗口在这里无效，能收窄的只有这个条数。
      const live = downloadProgressText(r)
      const maxCounts = Number(r.like_max_counts ?? 0) || 0
      const scope = maxCounts
        ? `增量：只翻最近 ${maxCounts} 条${listName}`
        : '全量翻页（零新增时进度条会停在 0，属正常），首轮可能较慢'
      return `拉取${listLabel}（${listName}）中：${live ? `${live} · ` : ''}${scope}；已下载过的作品会自动跳过`
    }
    // f2 逐个作者跑子进程，每个作者都要把作品列表翻页（每页固定等 timeout 秒），
    // 单作者十几秒到几分钟；已下载过的作品会被跳过，不会重复下载。
    // ⚠️ `done` 只在**作者跑完**后才 +1，所以正在跑的是第 done+1 个——直接显示 done/N
    // 会让第一个作者期间显示「第 0/1 个作者」（2026-10-01 用户报的那个）。
    const live = downloadProgressText(r)
    const current = total > 0 ? Math.min(done + 1, total) : done
    const position = total > 0 ? `第 ${current}/${total} 个作者` : `${done} 个作者`
    const who =
      typeof r.download_progress === 'object' && r.download_progress
        ? String((r.download_progress as Record<string, unknown>).author || '')
        : ''
    return `调 f2 下载中：${position}${who ? `（${who}）` : ''}${live ? ` · ${live}` : ''} · 逐作者翻页，单作者约 10 秒~4 分钟`
  }
  if (stage === 'scan') {
    return '扫描与去重中：统计下载目录里的新作品，大目录需 1~2 分钟，之后才开始入库'
  }
  if (stage === 'import') {
    return `入库中：${count}个文件 · 复制文件并生成缩略图`
  }
  if (stage === 'blogger') {
    // 「我的列表」入库后的补登记：来源作者动辄几百个，这一步要逐个建博主并绑定素材
    return `登记来源作者博主中：把未登记的${listName}作者补建成抖音博主并绑定本批素材（不进下载白名单）`
  }
  if (stage === 'done') {
    return collectMode
      ? '收尾中：写入统计、批次清单并归位到「抖音入库自动收藏」'
      : '收尾中：写入统计与批次清单'
  }
  return ''
}

/** 归一化任务队列条目为统一任务视图模型 */
export function normalizeQueueTask(t: QueueTask): UnifiedTask {
  const status = normalizeTaskStatus(t.status)
  const finished = status === 'success' || status === 'failed' || status === 'cancelled'
  // 抖音三个入口共用 f2_import 类型：点赞/收藏入口在标题上区分开，
  // 否则任务中心/抖音采集历史里几行看起来一模一样
  const personalMode = t.result?.fetch_mode
  const personalTitle =
    personalMode === 'collection' ? '抖音我的收藏' : personalMode === 'like' ? '抖音我的喜欢' : ''
  // 应用/回滚共用 apply_analysis 类型：回滚任务标题显示「回滚分析结果」，
  // 否则显示「应用分析结果」（与 TASK_TYPE_LABELS 同一中文名）
  const applyMode: UnifiedTask['applyMode'] =
    t.type === 'apply_analysis' ? (t.result?.mode === 'rollback' ? 'rollback' : 'apply') : undefined
  const applyTitle = applyMode === 'rollback' ? '回滚分析结果' : ''
  return {
    id: t.id,
    source: 'queue',
    type: t.type,
    platform: '',
    status,
    progress: t.progress,
    total: t.total,
    done: t.done,
    target: t.total,
    started_at: null,
    title: personalTitle || applyTitle || TASK_TYPE_LABELS[t.type] || t.type,
    // 已结束 → 汇总结果；未结束（排队/运行/暂停）→ 说明当前阶段在干什么
    // result 缺失/过大未回传（旧任务无 result_summary）时，f2 任务用 done 兜底，
    // 否则「任务」列左下只剩一个类型标签，看不出这次到底入库了多少。
    detail: finished
      ? summarizeResult(t.type, t.result, t.error || '') ||
        (t.type === 'f2_import' && t.done > 0 ? `入库 ${t.done}` : '')
      : describeRunningTask(t.type, t.result, t.status, t.done, t.total),
    error: t.error,
    created_at: t.created_at,
    finished_at: finished ? t.updated_at : null,
    claimed_by: t.claimed_by ?? null,
    ...(applyMode ? { applyMode } : {}),
  }
}

/** 关键词展示（任务详情）：解析 config 中的关键词，带前缀拼接；无则返回空串 */
export function formatKeywords(config: string | null): string {
  const kw = parseKeywordsList(config)
  return kw.length > 0 ? `关键词：${kw.join('、')}` : ''
}

/** 解析采集任务配置中的目标采集数量 max_count（无则返回 0） */
export function parseMaxCount(config: string | null): number {
  if (!config) return 0
  try {
    const obj = JSON.parse(config) as { max_count?: unknown }
    return typeof obj?.max_count === 'number' ? obj.max_count : 0
  } catch {
    return 0
  }
}

/** 归一化采集任务条目为统一任务视图模型 */
export function normalizeScraperTask(t: ScraperTaskRaw): UnifiedTask {
  const status = normalizeTaskStatus(t.status)
  const platform = SCRAPER_PLATFORM_LABELS[t.platform] || t.platform
  const keywords = formatKeywords(t.config)
  return {
    id: t.id,
    source: 'scraper',
    type: 'scraper',
    platform: t.platform,
    status,
    progress: -1,
    total: t.items_found,
    done: t.items_added,
    target: parseMaxCount(t.config),
    started_at: t.started_at,
    title: `${platform}采集`,
    detail: [keywords, t.error].filter(Boolean).join(' · ') || '',
    error: t.error,
    created_at: t.created_at,
    finished_at: t.finished_at,
    claimed_by: null,
  }
}
