/** 组合分析结果对比：纯展示与状态文案（从 AnalysisTaskCompareModal 抽出）。 */

import type { ApplyPreview, ComboMetrics, LatestApply } from '@/types/analysisReview'

export function formatNumber(value: number | null | undefined, digits: number): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return Number(value).toFixed(digits)
}

export function formatPercent(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${(value * 100).toFixed(1)}%`
}

/** 平均耗时：毫秒 → 秒（null 显示 —） */
export function formatSeconds(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return '—'
  return `${(Number(ms) / 1000).toFixed(1)}s`
}

export function formatWeightPercent(weight: number): string {
  if (!Number.isFinite(weight)) return '—'
  const pct = Math.round(weight * 1000) / 10
  return Number.isInteger(pct) ? String(pct) : pct.toFixed(1)
}

export function comboLabel(row: Pick<ComboMetrics, 'model_name' | 'prompt_label'>): string {
  return `${row.model_name} × ${row.prompt_label || '未命名提示词'}`
}

export function sampleAuthor(sample: {
  inspiration_id: string
  source_author: string | null
}): string {
  if (sample.source_author) return sample.source_author
  return sample.inspiration_id ? `素材 ${sample.inspiration_id.slice(0, 8)}` : '未命名素材'
}

export interface PreviewSkipItem {
  key: 'no_log' | 'failed' | 'deleted' | 'no_tags'
  label: string
  count: number
}

/** 应用预览跳过原因拆解；合计口径与后端 skipped_count 对齐。 */
export function buildPreviewSkipped(preview: ApplyPreview | null): {
  items: PreviewSkipItem[]
  total: number
} {
  if (!preview) return { items: [], total: 0 }
  const noLog = Math.max(0, preview.skipped_no_log_count ?? 0)
  const deleted = Math.max(0, preview.skipped_deleted_count ?? 0)
  const derivedTotal = Math.max(0, (preview.material_count ?? 0) - (preview.applicable_count ?? 0))
  let failed = preview.skipped_failed_count != null ? Math.max(0, preview.skipped_failed_count) : 0
  let noTags =
    preview.skipped_no_tags_count != null ? Math.max(0, preview.skipped_no_tags_count) : 0
  const known = noLog + failed + deleted + noTags
  if (known < derivedTotal) {
    const residual = derivedTotal - known
    if (preview.skipped_failed_count == null) failed += residual
    else noTags += residual
  }
  const items: PreviewSkipItem[] = [
    { key: 'no_log', label: '跳过无日志', count: noLog },
    { key: 'failed', label: '跳过失败', count: failed },
    { key: 'deleted', label: '跳过已删除', count: deleted },
    { key: 'no_tags', label: '跳过无标签', count: noTags },
  ]
  return { items, total: items.reduce((sum, item) => sum + item.count, 0) }
}

const APPLY_STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  running: '应用中',
  success: '已完成',
  failed: '失败',
  cancelled: '已取消',
  rolled_back: '已回滚',
}

export function applyStatusLabel(status: string): string {
  return APPLY_STATUS_LABELS[status] ?? status
}

export function applyStatusColor(status: string): string {
  switch (status) {
    case 'success':
      return 'green'
    case 'failed':
      return 'red'
    case 'cancelled':
      return 'orange'
    case 'rolled_back':
      return 'cyan'
    case 'running':
      return 'arcoblue'
    default:
      return 'gray'
  }
}

/** 上次应用状态的可操作提示。 */
export function applyHintFor(
  latest: LatestApply | null,
  flags: { anyRollbackRunning: boolean; applyRunning: boolean },
): string {
  if (!latest) return ''
  if (latest.status === 'pending' || latest.status === 'running') {
    return '应用任务进行中：关闭弹窗后仍会继续，可在任务中心查看进度或取消。'
  }
  if (latest.status === 'failed') {
    if (latest.can_rollback) {
      return '上次应用失败：已应用的素材仍可回滚，未应用的素材不会进入快照。'
    }
    if (flags.anyRollbackRunning || flags.applyRunning) {
      return '上次应用失败：当前有其它应用/回滚任务进行中，完成后再查看是否可回滚。'
    }
    return '上次应用失败：未应用任何素材（无快照可回滚），可重新选择组合应用。'
  }
  if (latest.status === 'cancelled') {
    if (latest.can_rollback) {
      return '上次应用已取消：已应用的素材仍可回滚，未应用的素材不会进入快照。'
    }
    if (flags.anyRollbackRunning || flags.applyRunning) {
      return '上次应用已取消：当前有其它应用/回滚任务进行中，完成后再查看是否可回滚。'
    }
    return '上次应用已取消或未执行：未应用任何素材（无快照可回滚），可重新选择组合应用。'
  }
  if (latest.applied_count === 0 && latest.can_rollback) {
    return '应用前快照已保存（应用计数尚未落库），仍可回滚。'
  }
  if (
    latest.status === 'success' &&
    !latest.can_rollback &&
    !latest.rolled_back_at &&
    latest.applied_count === 0
  ) {
    return '该批次没有成功应用的素材，无需回滚。'
  }
  return ''
}

/** 回滚状态提示。 */
export function rollbackHintFor(
  latest: LatestApply | null,
  flags: {
    rollbackRunning: boolean
    rollbackFailed: boolean
    rollbackCancelled: boolean
    anyRollbackRunning: boolean
    applyRunning: boolean
  },
): string {
  if (!latest) return ''
  if (flags.rollbackRunning) {
    return '回滚任务执行中：恢复应用前的 AI 标签与主色，关闭弹窗后仍会继续，可在任务中心查看进度或取消。'
  }
  if (flags.rollbackFailed) {
    if (latest.can_rollback) {
      return '上次回滚失败：可重试回滚（回滚只针对快照内素材，已删除素材会跳过）。'
    }
    if (flags.anyRollbackRunning || flags.applyRunning) {
      return '上次回滚失败：当前有其它任务进行中，完成后再重试回滚。'
    }
    return '上次回滚失败：该批次没有可回滚的快照，无法重试。'
  }
  if (flags.rollbackCancelled) {
    return latest.can_rollback ? '上次回滚已取消：可重新发起回滚。' : '上次回滚已取消。'
  }
  if (latest.rolled_back_at) {
    return '已回滚：应用前的 AI 标签与主色已恢复，手动标签保持不变。'
  }
  return ''
}
