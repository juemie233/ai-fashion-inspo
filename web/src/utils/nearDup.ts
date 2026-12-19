/** 近似重复组决策的纯函数：按用户选择计算应删除的素材 ID（与组件解耦，便于单测）。 */

import type { NearDuplicateFile, NearDuplicateGroup, NearDuplicateResult } from '@/api/admin'
import { getFileUrl } from '@/api/inspirations'

/** 用户对某近似重复组的保留决策 */
export type DupDecision = 'keep-left' | 'keep-right' | 'skip' | 'delete-both'

/**
 * 计算某组在给定决策下应删除的素材 ID 列表。
 *
 * - keep-left：保留组内第一张（左图），删除其余全部
 * - keep-right：保留组内第二张（右图），删除其余全部（含左图）
 * - skip：都保留，删除列表为空
 * - delete-both：两张都不满意，删除当前对比的前两张（组内其余暂不处理）
 *
 * @param group 近似重复组（files 至少 2 张，顺序为评分降序）
 * @param decision 保留决策
 * @returns 应删除的素材 ID 列表
 */
export function collectIdsToDelete(group: NearDuplicateGroup, decision: DupDecision): string[] {
  const files = group.files ?? []
  if (decision === 'skip') {
    return []
  }
  if (decision === 'keep-left') {
    return files.slice(1).map((f) => f.id)
  }
  if (decision === 'delete-both') {
    return files.slice(0, 2).map((f) => f.id)
  }
  // keep-right：保留第二张，删除其余（含第一张）
  const rightId = files[1]?.id
  return files.filter((f) => f.id !== rightId).map((f) => f.id)
}

/** 按「指定保留哪一张」计算待删 ID（支持组内任意一张，不只前两张）。 */
export function collectIdsToDeleteByKeeper(group: NearDuplicateGroup, keeperId: string): string[] {
  return (group.files ?? []).filter((f) => f.id !== keeperId).map((f) => f.id)
}

/**
 * 提交删除后按删除决定就地更新候选组：剔除已提交删除的素材，组内不足 2 张的整组丢弃。
 *
 * 为什么不在提交后**立刻重扫**：删除是后台任务，提交瞬间素材还在库里，重扫会把刚处理过的
 * 组原样再查出来，于是弹窗又自动打开、进度还退回第 1 组——用户刚做完选择就被弹回选择页。
 * 就地更新让列表立刻反映决定；库里真实状态在任务跑完后由用户再扫一次确认。
 *
 * @param groups 当前候选组
 * @param deletedIds 已提交删除的素材 ID
 * @returns 更新后的候选组（只保留仍有 ≥2 张的组）
 */
export function dropSubmittedFiles(
  groups: NearDuplicateGroup[],
  deletedIds: ReadonlySet<string>,
): NearDuplicateGroup[] {
  if (deletedIds.size === 0) {
    return groups
  }
  return groups
    .map((group) => ({
      ...group,
      files: (group.files ?? []).filter((f) => !deletedIds.has(f.id)),
    }))
    .filter((group) => group.files.length >= 2)
}

/**
 * 扫描范围文案：区分「随机抽样」「全库扫描」「缓存未就绪只扫了已缓存部分」三种口径。
 *
 * 为什么要单独判定第三种：扫描接口只做**限时**补算，大库首扫时缓存可能只有一半，
 * 此时把结果说成「随机扫描 N / M 张」会误导（它不是抽样，是缓存没补齐），
 * 说成「全库扫描」更是谎报覆盖率。
 *
 * @param result 扫描结果（scanned/cached_total/missing/truncated）
 * @param limit 本次请求的 limit（0 = 全库）
 * @returns 中文范围描述
 */
export function nearDupScopeLabel(
  result: Pick<NearDuplicateResult, 'scanned' | 'total' | 'truncated' | 'missing'>,
  limit: number,
): string {
  if (result.missing > 0) {
    return `已扫描已缓存的 ${result.scanned} 张（哈希缓存还差 ${result.missing} 张未补齐）`
  }
  if (limit > 0 || result.truncated) {
    return `随机扫描 ${result.scanned} / ${result.total} 张`
  }
  return `全库扫描 ${result.scanned} 张`
}

/** 组的稳定键：keeper_id + 组内文件 id 排序串（重扫/重排后仍指向同一组）。 */
export function nearDupGroupKey(group: NearDuplicateGroup): string {
  const ids = group.files.map((file) => file.id).sort()
  return `${group.keeper_id}:${ids.join(',')}`
}

/** 决策的中文名（用于「本组已选：…」提示）。 */
export function nearDupDecisionLabel(decision: DupDecision): string {
  if (decision === 'keep-left') return '保留左边'
  if (decision === 'keep-right') return '保留右边'
  return '都保留（跳过本组）'
}

/** 缩略图地址。 */
export function nearDupFileUrl(file: NearDuplicateFile): string {
  return getFileUrl(file.thumbnail_path || file.file_path)
}

/** 缩略图条带辅助信息：宽×高 · 标签数 · 评分。 */
export function nearDupDisplayFileMeta(file: NearDuplicateFile): string {
  const extra = file as NearDuplicateFile & {
    width?: unknown
    height?: unknown
    tags?: unknown
    tag_count?: unknown
    rating?: unknown
  }
  const width = typeof extra.width === 'number' ? extra.width : null
  const height = typeof extra.height === 'number' ? extra.height : null
  const dimensions = width !== null && height !== null ? `${width}×${height}` : '--'
  const tagCount = Array.isArray(extra.tags)
    ? extra.tags.length
    : typeof extra.tag_count === 'number'
      ? extra.tag_count
      : null
  const tags = tagCount !== null ? `${tagCount} 个标签` : '--'
  const rating = typeof extra.rating === 'number' ? `${extra.rating} 星` : '--'
  return `${dimensions} · ${tags} · ${rating}`
}

/** 键盘事件是否发生在输入控件内。 */
export function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable
}

/** 上传时间展示：MM-DD HH:mm（无时间返回 '-'）。 */
export function formatNearDupTime(iso: string | null): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '-'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 收藏标记展示。 */
export function favoriteLabel(file: NearDuplicateFile): string {
  return file.is_favorite ? '★ 已收藏' : ''
}
