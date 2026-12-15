<script setup lang="ts">
/**
 * 组合分析结果对比 / 推荐 / 批量应用 / 回滚 弹窗。
 *
 * 契约见 docs/features/组合分析结果推荐与批量应用.md §5/§7.3：
 * - 打开时拉 GET /ai/compare/task/{id}，默认选中推荐组合（无推荐/全失败选第一行）；
 * - 选中组合后拉 apply-preview，展示可应用/跳过/已有 AI 标签/样例素材；
 * - 「应用此组合」→ 二次确认 → POST apply → useTaskPolling 轮询 apply_analysis 任务 →
 *   完成后提示并刷新对比；「回滚上次应用」同理（POST rollback → 轮询 → 刷新）；
 * - 应用/回滚任务在后台继续执行：关闭弹窗只停止本地轮询，重新打开时按
 *   latest_apply / apply_batches 自动接管进行中的任务轮询；提交在途关闭/切任务不接管、不 emit；
 * - 「应用记录」逐批次展示，可对任一 can_rollback 批次单独回滚（失败新批次不遮蔽旧批次）；
 * - 预览与确认展示全部跳过原因（无日志/失败/已删除/无标签），合计与 skipped_count 同口径；
 * - 旧任务/未完成/无成功日志/网络失败均给出中文错误态（不显示空表）。
 */

import { computed, h, onBeforeUnmount, ref, watch } from 'vue'
import { Message, Tag, type TableColumnData, type TableData } from '@arco-design/web-vue'
import { IconRefresh } from '@arco-design/web-vue/es/icon'
import StatusTag from '@/components/common/StatusTag.vue'
import { getFileUrl } from '@/api/inspirations'
import {
  applyRecommendedCombo,
  fetchApplyPreview,
  fetchTaskComparison,
  rollbackApplyBatch,
} from '@/api/analysisReview'
import { describeAnalysisReviewError } from '@/api/analysisReviewError'
import { useTaskPolling } from '@/composables/useTaskPolling'
import { formatDateTime } from '@/utils/format'
import { isTaskTerminalStatus } from '@/types/task'
import type {
  ApplyAnalysisResult,
  ApplyDoneEvent,
  ApplyPreview,
  ComboMetrics,
  LatestApply,
  RollbackDoneEvent,
  TaskComparison,
} from '@/types/analysisReview'

const props = defineProps<{
  visible: boolean
  /** 源 multi_analyze 任务 id；null 时不加载（显示未选择任务） */
  taskId: number | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  /** 应用任务成功完成（父级可据此刷新任务列表/统计） */
  (e: 'applied', payload: ApplyDoneEvent): void
  /** 回滚任务成功完成 */
  (e: 'rolled-back', payload: RollbackDoneEvent): void
}>()

/** 正在跟踪的后台任务类型：apply 或 rollback（同一时刻最多一个，避免重复提交） */
type ActiveKind = 'apply' | 'rollback' | null

/** 弹窗是否已卸载：提交在途响应/轮询回调据此避免更新已销毁的界面 */
let unmounted = false
/** 会话代际：打开/关闭/切换任务时递增；提交在途响应只在同一会话内接管轮询/emit */
let sessionSeq = 0
/** 当前正在轮询的任务 id：丢弃旧任务/旧会话的终态快照 */
let activePollingTaskId: number | null = null

const {
  task: pollingTask,
  pollTask,
  stopPolling,
} = useTaskPolling({
  // 连续失败达上限 / 任务被删除（404）时 useTaskPolling 会停止轮询并回调这里
  onError: handlePollingError,
})

const comparison = ref<TaskComparison | null>(null)
const loading = ref(false)
/** 首次加载失败（旧任务 400 / 未完成 409 / 无日志 / 网络失败）：整块错误态，不显示空表 */
const loadError = ref('')
/** 已有数据时刷新失败：保留旧数据并给出可重试提示 */
const refreshError = ref('')

/** 当前选中的组合 key */
const selectedKey = ref<string | null>(null)
const preview = ref<ApplyPreview | null>(null)
const previewLoading = ref(false)
const previewError = ref('')

const formulaOpen = ref(false)

/** 应用 / 回滚轮询中（按钮 loading，避免重复提交） */
const applying = ref(false)
const rollingBack = ref(false)
const activeKind = ref<ActiveKind>(null)
/** 轮询因不可恢复错误停止：仅当最新批次仍有进行中任务时展示「刷新可重新接管」提示 */
const pollingStopped = ref(false)
/** 本地发起/自动接管的回滚目标批次 id（标记「应用记录」行与「上次应用」按钮） */
const rollbackTargetBatchId = ref<number | null>(null)

const applyConfirmVisible = ref(false)
const rollbackConfirmVisible = ref(false)
/** 回滚二次确认的目标批次（可能不是 latest_apply：旧批次可单独回滚） */
const rollbackConfirmTarget = ref<LatestApply | null>(null)

/** 请求代际号：弹窗关闭/切换任务/重新加载后，慢的旧响应不能覆盖新状态 */
let comparisonSeq = 0
let previewSeq = 0
/** 已自动接管轮询的任务 id：刷新对比后不重复启动同一任务的轮询 */
let autoResumedTaskId: number | null = null

// ===== 派生数据 =====

/** 组合列表（后端已排序；前端按综合分稳定排序兜底，不篡改 rank） */
const combinations = computed<ComboMetrics[]>(() =>
  [...(comparison.value?.combinations ?? [])].sort((a, b) => (b.score ?? 0) - (a.score ?? 0)),
)

const selectedCombo = computed<ComboMetrics | null>(
  () => combinations.value.find((c) => c.combo_key === selectedKey.value) ?? null,
)

const latestApply = computed<LatestApply | null>(() => comparison.value?.latest_apply ?? null)

/** 应用批次历史：优先后端 apply_batches（最新 20 条）；旧数据无该字段时回退 [latest_apply] */
const applyBatches = computed<LatestApply[]>(() => {
  const list = comparison.value?.apply_batches
  const latest = latestApply.value
  if (Array.isArray(list) && list.length > 0) {
    // 防御：后端列表万一漏掉最新批次，也把它补在首位，避免「上次应用」有记录但应用记录里没有
    return latest && !list.some((batch) => batch.id === latest.id) ? [latest, ...list] : list
  }
  return latest ? [latest] : []
})

/** 最新批次自己的回滚任务是否进行中（本地目标命中或服务端 pending/running） */
const latestRollbackBusy = computed(() => {
  const latest = latestApply.value
  if (!latest) return false
  if (rollingBack.value && rollbackTargetBatchId.value === latest.id) return true
  const status = latest.rollback_task_status
  return status === 'pending' || status === 'running'
})

/** 任意批次是否有回滚任务进行中（本地已发起或服务端 pending/running） */
const anyRollbackRunning = computed(() => {
  if (rollingBack.value) return true
  return applyBatches.value.some(
    (batch) => batch.rollback_task_status === 'pending' || batch.rollback_task_status === 'running',
  )
})

/** 回滚任务是否进行中（latest 视角；用于「上次应用」提示与禁用） */
const rollbackRunning = computed(() => anyRollbackRunning.value)
const rollbackFailed = computed(() => latestApply.value?.rollback_task_status === 'failed')
const rollbackCancelled = computed(() => latestApply.value?.rollback_task_status === 'cancelled')

/** 应用任务是否进行中（local applying、任一批次 apply 任务 pending/running 或 latest 状态；重开弹窗时也据此禁用） */
const applyRunning = computed(() => {
  if (applying.value) return true
  if (
    applyBatches.value.some(
      (batch) =>
        batch.apply_task_id != null && (batch.status === 'pending' || batch.status === 'running'),
    )
  ) {
    return true
  }
  const status = latestApply.value?.status
  return status === 'pending' || status === 'running'
})

/** 回滚按钮：可回滚或回滚任务进行中时展示；失败/取消后 can_rollback 恢复为 true 即「重试回滚」 */
const rollbackButtonVisible = computed(
  () => !!latestApply.value && (latestApply.value.can_rollback || latestRollbackBusy.value),
)

const rollbackButtonLabel = computed(() => {
  if (anyRollbackRunning.value) return '回滚中…'
  if (rollbackFailed.value || rollbackCancelled.value) return '重试回滚'
  return '回滚上次应用'
})

const rollbackButtonDisabled = computed(() => {
  if (applying.value || applyRunning.value || anyRollbackRunning.value) return true
  // 只在该字段允许时发起回滚（失败/取消后快照仍在时后端会把 can_rollback 重新置 true）
  return !latestApply.value?.can_rollback
})

/** 应用按钮禁用：无选中/加载中/任务执行中/该组合没有可应用素材（预览失败时允许点击重试） */
const applyButtonDisabled = computed(() => {
  if (!selectedKey.value || !comparison.value) return true
  if (applying.value || rollingBack.value || applyRunning.value || anyRollbackRunning.value)
    return true
  if (loading.value || previewLoading.value) return true
  const current = preview.value
  if (current && current.combo_key === selectedKey.value) return current.applicable_count <= 0
  return false
})

const applyButtonTitle = computed(() => {
  if (applying.value) return '应用任务执行中，请稍候'
  if (applyRunning.value) return '应用任务进行中，请在任务中心查看进度或取消'
  if (rollingBack.value) return '回滚任务执行中，请稍候'
  if (anyRollbackRunning.value) return '回滚任务执行中，请稍候'
  const current = preview.value
  if (current && current.combo_key === selectedKey.value && current.applicable_count <= 0) {
    return '该组合没有可应用的素材'
  }
  return ''
})

const modalTitle = computed(() => {
  const id = comparison.value?.task.id ?? props.taskId
  return id != null ? `组合分析结果对比 · 任务 #${id}` : '组合分析结果对比'
})

const recommendedCombo = computed<ComboMetrics | null>(() => {
  const key = comparison.value?.recommendation?.combo_key
  if (!key) return null
  return combinations.value.find((c) => c.combo_key === key) ?? null
})

/** 单组合任务：无法做组合间对比（comparable=false），给出说明但仍可应用 */
const singleComboHint = computed(
  () =>
    !!comparison.value && combinations.value.length === 1 && comparison.value.comparable === false,
)

const radioGroupName = computed(() => `combo-select-${props.taskId ?? 'task'}`)

const FORMULA_METRIC_LABELS: Record<string, string> = {
  success: '成功率',
  confidence: '平均置信度',
  tag_coverage: '标签覆盖',
  consistency: '组合一致性',
  speed: '耗时',
}

const formulaWeightItems = computed(() => {
  const weights = comparison.value?.formula?.weights ?? {}
  return Object.entries(weights).map(([key, value]) => ({
    key,
    label: FORMULA_METRIC_LABELS[key] ?? key,
    percent: formatWeightPercent(value),
  }))
})

// ===== 格式化辅助 =====

function formatNumber(value: number | null | undefined, digits: number): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return Number(value).toFixed(digits)
}

function formatPercent(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${(value * 100).toFixed(1)}%`
}

/** 平均耗时：毫秒 → 秒（null 显示 —） */
function formatSeconds(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return '—'
  return `${(Number(ms) / 1000).toFixed(1)}s`
}

function formatWeightPercent(weight: number): string {
  if (!Number.isFinite(weight)) return '—'
  const pct = Math.round(weight * 1000) / 10
  return Number.isInteger(pct) ? String(pct) : pct.toFixed(1)
}

function comboLabel(row: Pick<ComboMetrics, 'model_name' | 'prompt_label'>): string {
  return `${row.model_name} × ${row.prompt_label || '未命名提示词'}`
}

function sampleAuthor(sample: { inspiration_id: string; source_author: string | null }): string {
  if (sample.source_author) return sample.source_author
  return sample.inspiration_id ? `素材 ${sample.inspiration_id.slice(0, 8)}` : '未命名素材'
}

/** 预览跳过原因项（无日志 / 失败 / 已删除 / 无标签） */
interface PreviewSkipItem {
  key: 'no_log' | 'failed' | 'deleted' | 'no_tags'
  label: string
  count: number
}

/**
 * 应用预览跳过原因拆解。
 *
 * 合计口径 = material_count - applicable_count（与后端应用时 skipped_count 同口径），
 * 确保确认弹窗里列出的跳过项加起来与实际跳过数一致；旧后端未下发 skipped_failed_count
 * 时按总数反推失败跳过数，避免出现「跳过合计对不上」。
 */
const previewSkipped = computed<{ items: PreviewSkipItem[]; total: number }>(() => {
  const p = preview.value
  if (!p) return { items: [], total: 0 }
  const noLog = Math.max(0, p.skipped_no_log_count ?? 0)
  const deleted = Math.max(0, p.skipped_deleted_count ?? 0)
  const derivedTotal = Math.max(0, (p.material_count ?? 0) - (p.applicable_count ?? 0))
  let failed = p.skipped_failed_count != null ? Math.max(0, p.skipped_failed_count) : 0
  let noTags = p.skipped_no_tags_count != null ? Math.max(0, p.skipped_no_tags_count) : 0
  // 旧后端/字段暂缺时，把「实际跳过合计 - 已知分项」的差额归入缺失项，保证合计与 skipped_count 对齐
  const known = noLog + failed + deleted + noTags
  if (known < derivedTotal) {
    const residual = derivedTotal - known
    if (p.skipped_failed_count == null) failed += residual
    else noTags += residual
  }
  const items: PreviewSkipItem[] = [
    { key: 'no_log', label: '跳过无日志', count: noLog },
    { key: 'failed', label: '跳过失败', count: failed },
    { key: 'deleted', label: '跳过已删除', count: deleted },
    { key: 'no_tags', label: '跳过无标签', count: noTags },
  ]
  return { items, total: items.reduce((sum, item) => sum + item.count, 0) }
})

function previewSkipCount(key: PreviewSkipItem['key']): number {
  return previewSkipped.value.items.find((item) => item.key === key)?.count ?? 0
}

/** 跳过原因一行文案：跳过无日志 1、跳过失败 2、跳过已删除 0、跳过无标签 1 */
const previewSkippedText = computed(() =>
  previewSkipped.value.items.map((item) => `${item.label} ${item.count}`).join('、'),
)

/** 回滚确认弹窗标题：最新批次沿用「上次应用」，旧批次明确到批次号 */
const rollbackConfirmTitle = computed(() => {
  const target = rollbackConfirmTarget.value
  if (!target) return '确认回滚上次应用'
  if (latestApply.value && target.id === latestApply.value.id) return '确认回滚上次应用'
  return `确认回滚批次 #${target.id}`
})

/** 「应用记录」行：该批次回滚是否进行中（本地目标命中或服务端 pending/running） */
function batchRollbackBusy(batch: LatestApply): boolean {
  if (rollingBack.value && rollbackTargetBatchId.value === batch.id) return true
  return batch.rollback_task_status === 'pending' || batch.rollback_task_status === 'running'
}

function batchRollbackVisible(batch: LatestApply): boolean {
  return batch.can_rollback || batchRollbackBusy(batch)
}

function batchRollbackLabel(batch: LatestApply): string {
  if (batchRollbackBusy(batch)) return '回滚中…'
  return '回滚此批次'
}

function batchRollbackDisabled(batch: LatestApply): boolean {
  if (applying.value || applyRunning.value || rollingBack.value || anyRollbackRunning.value)
    return true
  return !batch.can_rollback
}

/** 「应用记录」行的回滚状态说明（是否已回滚 / 进行中 / 失败 / 可回滚 / 无快照） */
function batchRollbackStateText(batch: LatestApply): string {
  if (batch.rolled_back_at) return `已回滚（${formatDateTime(batch.rolled_back_at)}）`
  if (batchRollbackBusy(batch)) return '回滚中…'
  if (batch.rollback_task_status === 'failed') return '上次回滚失败，可重试'
  if (batch.rollback_task_status === 'cancelled') return '上次回滚已取消，可重试'
  if (batch.status === 'pending' || batch.status === 'running') return '应用进行中，暂不可回滚'
  if (batch.can_rollback) return '可回滚（未回滚）'
  if (anyRollbackRunning.value || applyRunning.value) return '其它批次任务进行中，暂不可回滚'
  if (batch.applied_count === 0) return '无快照可回滚'
  return '不可回滚'
}

const APPLY_STATUS_LABELS: Record<string, string> = {
  pending: '排队中',
  running: '应用中',
  success: '已完成',
  failed: '失败',
  cancelled: '已取消',
  rolled_back: '已回滚',
}

function applyStatusLabel(status: string): string {
  return APPLY_STATUS_LABELS[status] ?? status
}

function applyStatusColor(status: string): string {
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

/** 上次应用状态的可操作提示（失败/取消仍可回滚；应用进行中提示去任务中心） */
const applyHint = computed(() => {
  const latest = latestApply.value
  if (!latest) return ''
  if (latest.status === 'pending' || latest.status === 'running') {
    return '应用任务进行中：关闭弹窗后仍会继续，可在任务中心查看进度或取消。'
  }
  if (latest.status === 'failed') {
    if (latest.can_rollback) {
      return '上次应用失败：已应用的素材仍可回滚，未应用的素材不会进入快照。'
    }
    if (anyRollbackRunning.value || applyRunning.value) {
      return '上次应用失败：当前有其它应用/回滚任务进行中，完成后再查看是否可回滚。'
    }
    return '上次应用失败：未应用任何素材（无快照可回滚），可重新选择组合应用。'
  }
  if (latest.status === 'cancelled') {
    if (latest.can_rollback) {
      return '上次应用已取消：已应用的素材仍可回滚，未应用的素材不会进入快照。'
    }
    if (anyRollbackRunning.value || applyRunning.value) {
      return '上次应用已取消：当前有其它应用/回滚任务进行中，完成后再查看是否可回滚。'
    }
    return '上次应用已取消或未执行：未应用任何素材（无快照可回滚），可重新选择组合应用。'
  }
  if (latest.applied_count === 0 && latest.can_rollback) {
    // worker 可能崩溃在「快照已落库、计数尚未落库」之间：计数为 0 但快照可回滚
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
})

/** 回滚状态提示：进行中 / 失败可重试 / 已取消 / 已回滚 */
const rollbackHint = computed(() => {
  const latest = latestApply.value
  if (!latest) return ''
  if (rollbackRunning.value) {
    return '回滚任务执行中：恢复应用前的 AI 标签与主色，关闭弹窗后仍会继续，可在任务中心查看进度或取消。'
  }
  if (rollbackFailed.value) {
    if (latest.can_rollback) {
      return '上次回滚失败：可重试回滚（回滚只针对快照内素材，已删除素材会跳过）。'
    }
    if (anyRollbackRunning.value || applyRunning.value) {
      return '上次回滚失败：当前有其它任务进行中，完成后再重试回滚。'
    }
    return '上次回滚失败：该批次没有可回滚的快照，无法重试。'
  }
  if (rollbackCancelled.value) {
    return latest.can_rollback ? '上次回滚已取消：可重新发起回滚。' : '上次回滚已取消。'
  }
  if (latest.rolled_back_at) {
    return '已回滚：应用前的 AI 标签与主色已恢复，手动标签保持不变。'
  }
  return ''
})

// ===== 组合汇总表列定义 =====

const comboColumns = computed<TableColumnData[]>(() => [
  {
    title: '',
    dataIndex: 'select',
    width: 44,
    render: ({ record }) => {
      const row = record as unknown as ComboMetrics
      return h('input', {
        type: 'radio',
        class: 'combo-radio',
        name: radioGroupName.value,
        checked: selectedKey.value === row.combo_key,
        'aria-label': `选择组合 ${comboLabel(row)}`,
        onChange: () => onComboSelect(row.combo_key),
        // 阻止冒泡：避免同时触发 row-click 造成重复选择/重复加载预览
        onClick: (e: MouseEvent) => e.stopPropagation(),
      })
    },
  },
  {
    title: '组合',
    dataIndex: 'combo_key',
    render: ({ record }) => {
      const row = record as unknown as ComboMetrics
      return h('div', { class: 'combo-cell' }, [
        h('div', { class: 'combo-name' }, comboLabel(row)),
        row.prompt_version
          ? h('div', { class: 'combo-version' }, `执行时 Prompt 版本 ${row.prompt_version}`)
          : null,
      ])
    },
  },
  {
    title: '成功 / 失败',
    dataIndex: 'success_count',
    width: 102,
    render: ({ record }) => {
      const row = record as unknown as ComboMetrics
      const notAttempted = row.not_attempted_count || 0
      return h('div', { class: 'metric-cell' }, [
        h('span', { class: 'metric-main' }, `${row.success_count} / ${row.failed_count}`),
        notAttempted > 0 ? h('span', { class: 'metric-sub' }, `未跑 ${notAttempted}`) : null,
      ])
    },
  },
  {
    title: '成功率',
    dataIndex: 'success_rate',
    width: 92,
    render: ({ record }) => {
      const row = record as unknown as ComboMetrics
      const total = row.success_count + row.failed_count + (row.not_attempted_count || 0)
      return h('div', { class: 'metric-cell' }, [
        h('span', { class: 'metric-main' }, formatPercent(row.success_rate)),
        h('span', { class: 'metric-sub' }, `${row.success_count}/${total}`),
      ])
    },
  },
  {
    title: '平均标签',
    dataIndex: 'avg_tags',
    width: 82,
    render: ({ record }) => formatNumber((record as unknown as ComboMetrics).avg_tags, 1),
  },
  {
    title: '平均置信度',
    dataIndex: 'avg_confidence',
    width: 94,
    render: ({ record }) => formatNumber((record as unknown as ComboMetrics).avg_confidence, 2),
  },
  {
    title: '一致性',
    dataIndex: 'consistency',
    width: 78,
    render: ({ record }) => {
      const value = (record as unknown as ComboMetrics).consistency
      return value == null ? '—' : formatNumber(value, 2)
    },
  },
  {
    title: '平均耗时',
    dataIndex: 'avg_time_ms',
    width: 88,
    render: ({ record }) => formatSeconds((record as unknown as ComboMetrics).avg_time_ms),
  },
  {
    title: '综合分',
    dataIndex: 'score',
    width: 92,
    render: ({ record }) => {
      const row = record as unknown as ComboMetrics
      return h('div', { class: 'score-cell' }, [
        h('span', { class: 'score-main' }, formatNumber(row.score, 1)),
        row.rank ? h('span', { class: 'score-rank' }, `第 ${row.rank} 名`) : null,
      ])
    },
  },
  {
    title: '推荐',
    dataIndex: 'recommended',
    width: 72,
    render: ({ record }) => {
      const row = record as unknown as ComboMetrics
      return row.recommended
        ? h(Tag, { size: 'small', color: 'green', class: 'recommend-tag' }, () => '推荐')
        : h('span', { class: 'muted' }, '—')
    },
  },
])

function comboRowClass(record: TableData): string {
  const row = record as unknown as ComboMetrics
  return selectedKey.value === row.combo_key ? 'combo-row-selected' : ''
}

function onComboRowClick(record: TableData): void {
  const row = record as unknown as ComboMetrics
  onComboSelect(row.combo_key)
}

// ===== 加载：对比 + 预览 =====

/** 重置一次打开/切换任务的全部内存态（不触发请求） */
function resetState(): void {
  // 新会话：此前在途的提交响应/轮询回调不再接管或 emit
  sessionSeq += 1
  activePollingTaskId = null
  comparisonSeq += 1
  previewSeq += 1
  loading.value = false
  previewLoading.value = false
  applying.value = false
  rollingBack.value = false
  activeKind.value = null
  pollingStopped.value = false
  rollbackTargetBatchId.value = null
  autoResumedTaskId = null
  selectedKey.value = null
  comparison.value = null
  preview.value = null
  previewError.value = ''
  loadError.value = ''
  refreshError.value = ''
  formulaOpen.value = false
  applyConfirmVisible.value = false
  rollbackConfirmVisible.value = false
  rollbackConfirmTarget.value = null
}

/** 选中组合：保持用户当前选择；首次/失效时回退推荐组合，无推荐选第一行 */
function syncSelection(data: TaskComparison): void {
  const keys = new Set((data.combinations ?? []).map((c) => c.combo_key))
  if (selectedKey.value && keys.has(selectedKey.value)) return
  const recommended = data.recommendation?.combo_key
  if (recommended && keys.has(recommended)) {
    selectedKey.value = recommended
    return
  }
  selectedKey.value = data.combinations?.[0]?.combo_key ?? null
}

/** 批次候选顺序：latest_apply 优先，其余按后端返回顺序（最新在前） */
function orderedBatches(data: TaskComparison): LatestApply[] {
  const list = data.apply_batches
  const batches =
    Array.isArray(list) && list.length > 0 ? list : data.latest_apply ? [data.latest_apply] : []
  const latest = data.latest_apply
  if (!latest) return batches
  return [latest, ...batches.filter((batch) => batch.id !== latest.id)]
}

/**
 * 找出需要重新接管的进行中任务。
 *
 * 仅当「对应任务真实存在（任务 id 非空）且状态确为 pending/running」时才返回：
 * - 回滚优先（回滚进行中时批次 status 仍可能是 success，只能看 rollback_task_status）；
 * - 应用任务要求 apply_task_id 非空且批次 status 为 pending/running；pending 任务被删除时
 *   后端会把批次归一为 cancelled，此时自然不会再轮询（避免永久「应用中」）。
 * - 旧数据没有 apply_batches 时仅看 latest_apply。
 */
function findActiveResumeTask(
  data: TaskComparison,
): { kind: 'apply' | 'rollback'; taskId: number; batchId: number } | null {
  const batches = orderedBatches(data)
  for (const batch of batches) {
    if (
      batch.rollback_task_id != null &&
      (batch.rollback_task_status === 'pending' || batch.rollback_task_status === 'running')
    ) {
      return { kind: 'rollback', taskId: batch.rollback_task_id, batchId: batch.id }
    }
  }
  for (const batch of batches) {
    if (batch.apply_task_id != null && (batch.status === 'pending' || batch.status === 'running')) {
      return { kind: 'apply', taskId: batch.apply_task_id, batchId: batch.id }
    }
  }
  return null
}

/**
 * 重新打开弹窗/刷新时，若应用或回滚任务仍在进行，自动恢复轮询。
 *
 * 关闭弹窗只停本地轮询，后台任务继续；重开时按 latest_apply / apply_batches 的
 * 任务存在性与 pending/running 状态接管，避免对已删除任务或不存在的任务 id 空转。
 */
function resumeActiveTaskIfNeeded(data: TaskComparison): void {
  if (!props.visible || activeKind.value !== null || unmounted) return
  const active = findActiveResumeTask(data)
  if (!active) return
  if (autoResumedTaskId === active.taskId) return
  autoResumedTaskId = active.taskId
  if (active.kind === 'rollback') {
    startRollbackPolling(active.taskId, data.task.id, sessionSeq, active.batchId)
  } else {
    startApplyPolling(active.taskId, data.task.id, sessionSeq)
  }
}

/**
 * 加载对比数据（打开、刷新、应用/回滚完成后共用）。
 *
 * @param options.autoResume 是否自动接管进行中的任务轮询（默认 true）；轮询失败回调里
 *   刷新时传 false，避免失败循环，同时保留用户点「刷新」重新接管的能力。
 */
async function loadComparison(options: { autoResume?: boolean } = {}): Promise<void> {
  const autoResume = options.autoResume !== false
  const taskId = props.taskId
  if (taskId == null) {
    resetState()
    return
  }
  const seq = ++comparisonSeq
  loading.value = true
  loadError.value = ''
  refreshError.value = ''
  let loaded = false
  try {
    const data = await fetchTaskComparison(taskId)
    if (seq !== comparisonSeq || props.taskId !== taskId) return
    comparison.value = data
    syncSelection(data)
    loaded = true
    // 进行中的任务先接管轮询（不等待预览），按钮立即进入 loading/禁用态
    if (autoResume) {
      pollingStopped.value = false
      resumeActiveTaskIfNeeded(data)
    }
  } catch (e) {
    if (seq !== comparisonSeq || props.taskId !== taskId) return
    const msg = describeAnalysisReviewError(e, '加载组合对比失败')
    if (comparison.value && comparison.value.task.id === taskId) {
      // 已有数据时刷新失败：保留旧表格，提示可重试（避免一次网络抖动清空界面）
      refreshError.value = `${msg}（当前显示的是上次加载的数据，可点击刷新重试）`
      Message.error(msg)
    } else {
      comparison.value = null
      preview.value = null
      previewError.value = ''
      selectedKey.value = null
      loadError.value = msg
    }
  } finally {
    if (seq === comparisonSeq) loading.value = false
  }
  if (loaded && seq === comparisonSeq) {
    await loadPreviewForSelection()
  }
}

/** 为当前选中组合加载应用预览（先清掉旧组合预览，避免张冠李戴） */
async function loadPreview(comboKey: string): Promise<void> {
  const taskId = props.taskId
  if (taskId == null || !comboKey) {
    preview.value = null
    return
  }
  const seq = ++previewSeq
  previewLoading.value = true
  previewError.value = ''
  if (preview.value?.combo_key !== comboKey) preview.value = null
  try {
    const data = await fetchApplyPreview(taskId, comboKey)
    if (seq !== previewSeq || props.taskId !== taskId || selectedKey.value !== comboKey) return
    preview.value = data
  } catch (e) {
    if (seq !== previewSeq || props.taskId !== taskId || selectedKey.value !== comboKey) return
    preview.value = null
    previewError.value = describeAnalysisReviewError(e, '加载应用预览失败')
  } finally {
    if (seq === previewSeq) previewLoading.value = false
  }
}

async function loadPreviewForSelection(): Promise<void> {
  const key = selectedKey.value
  if (!key) {
    preview.value = null
    previewError.value = ''
    return
  }
  await loadPreview(key)
}

/** 刷新按钮：重新拉对比与预览（保留当前选中的组合） */
function refresh(): void {
  if (props.taskId == null || loading.value) return
  void loadComparison()
}

/** 切换组合：仅在预览缺失/失败时允许对同一组合重试，避免重复请求 */
function onComboSelect(key: string): void {
  if (!comparison.value) return
  if (key === selectedKey.value) {
    if (!previewLoading.value && preview.value?.combo_key !== key) {
      void loadPreview(key)
    }
    return
  }
  selectedKey.value = key
  previewError.value = ''
  void loadPreview(key)
}

function retryPreview(): void {
  if (!selectedKey.value || previewLoading.value) return
  void loadPreview(selectedKey.value)
}

// ===== 任务轮询：应用 / 回滚 =====

/** 当前会话是否仍是发起请求/轮询的那个弹窗会话（可见、同一任务、未卸载、未重开/切任务） */
function isCurrentSession(sourceTaskId: number | null, session: number): boolean {
  return !unmounted && props.visible && props.taskId === sourceTaskId && sessionSeq === session
}

/**
 * 提交在途会话已变化（关闭/切任务/关闭后重开）时的收尾：
 * 不直接启动轮询/emit；若弹窗此刻又回到同一任务（关闭后马上重开），刷新对比让
 * latest_apply / apply_batches 自动接管（后台任务可能已创建，避免界面漏掉）。
 */
function reloadIfBackOnTask(sourceTaskId: number): void {
  if (!unmounted && props.visible && props.taskId === sourceTaskId) {
    void loadComparison()
  }
}

/** 启动应用任务轮询；sourceTaskId/session 在启动时捕获，完成回调不会 emit/刷新错任务 */
function startApplyPolling(taskId: number, sourceTaskId: number, session: number): void {
  applying.value = true
  activeKind.value = 'apply'
  activePollingTaskId = taskId
  pollingStopped.value = false
  pollTask(taskId, (result) => {
    // 弹窗已关闭/已切换任务/已重开新会话：不 emit、不刷新错任务（后台任务仍在执行）
    if (!isCurrentSession(sourceTaskId, session)) return
    applying.value = false
    activeKind.value = null
    activePollingTaskId = null
    const r = (result ?? {}) as Partial<ApplyAnalysisResult>
    const applied = Number(r.applied_count ?? 0)
    const failed = Number(r.failed_count ?? 0)
    const skipped = Number(r.skipped_count ?? 0)
    const parts = [`应用完成：${applied} 个素材`]
    if (failed > 0) parts.push(`失败 ${failed}`)
    if (skipped > 0) parts.push(`跳过 ${skipped}`)
    if (applied > 0) Message.success(parts.join('，'))
    else Message.warning(parts.join('，'))
    emit('applied', {
      sourceTaskId,
      applyTaskId: taskId,
      count: applied,
      failedCount: failed,
      skippedCount: skipped,
    })
    void loadComparison()
  })
}

/** 启动回滚任务轮询；batchId 标记目标批次（旧批次回滚时高亮对应行与「回滚中…」） */
function startRollbackPolling(
  taskId: number,
  sourceTaskId: number,
  session: number,
  batchId: number,
): void {
  rollingBack.value = true
  rollbackTargetBatchId.value = batchId
  activeKind.value = 'rollback'
  activePollingTaskId = taskId
  pollingStopped.value = false
  pollTask(taskId, (result) => {
    if (!isCurrentSession(sourceTaskId, session)) return
    rollingBack.value = false
    rollbackTargetBatchId.value = null
    activeKind.value = null
    activePollingTaskId = null
    const r = (result ?? {}) as Partial<ApplyAnalysisResult>
    const restored = Number(r.restored_count ?? 0)
    const failed = Number(r.failed_count ?? 0)
    const skipped = Number(r.skipped_count ?? 0)
    const parts = [`回滚完成：恢复 ${restored} 个素材`]
    if (failed > 0) parts.push(`失败 ${failed}`)
    if (skipped > 0) parts.push(`跳过 ${skipped}`)
    Message.success(parts.join('，'))
    emit('rolled-back', {
      sourceTaskId,
      rollbackTaskId: taskId,
      count: restored,
      failedCount: failed,
      skippedCount: skipped,
    })
    void loadComparison()
  })
}

/**
 * 轮询到非成功终态（失败/取消）时的收尾：
 * 失败/取消提示由 useTaskPolling 统一弹出（「任务失败：…」/「任务已取消」），
 * 这里补可操作提示、复位 loading 并刷新 latest_apply（失败/取消后仍可回滚或重试）。
 */
watch(pollingTask, (snapshot) => {
  if (!snapshot || !activeKind.value || !isTaskTerminalStatus(snapshot.status)) return
  if (snapshot.status === 'success') return
  // 只处理当前正在轮询的任务：切任务/关闭后迟到的旧快照不能复位/刷新新会话
  if (activePollingTaskId == null || snapshot.id !== activePollingTaskId) return
  const kind = activeKind.value
  activeKind.value = null
  activePollingTaskId = null
  applying.value = false
  rollingBack.value = false
  rollbackTargetBatchId.value = null
  if (kind === 'apply') {
    if (snapshot.status === 'cancelled') {
      Message.info('应用任务已取消：已应用的素材仍可回滚，未应用的素材不会进入快照')
    }
  } else {
    if (snapshot.status === 'cancelled') {
      Message.info('回滚任务已取消：可稍后重新发起回滚')
    } else {
      Message.warning('回滚失败：可稍后重试回滚')
    }
  }
  void loadComparison()
})

/**
 * 轮询因不可恢复原因停止（连续失败达上限 / 任务被删除 404）时的收尾。
 *
 * useTaskPolling 已弹出中文提示；这里复位 loading 与 activeKind、停止「应用中/回滚中」态、
 * 刷新最新对比。刷新时不自动恢复轮询（避免失败循环）；用户点「刷新」时 autoResume 默认
 * 为 true，会按 latest_apply / apply_batches 重新接管（`autoResumedTaskId` 已清空）。
 */
function handlePollingError(_error: unknown): void {
  const kind = activeKind.value
  if (!kind) return
  // 兜底停止（真实 useTaskPolling 在回调前已 stopPolling；这里保证无残留定时器）
  stopPolling()
  activeKind.value = null
  activePollingTaskId = null
  applying.value = false
  rollingBack.value = false
  rollbackTargetBatchId.value = null
  pollingTask.value = null
  autoResumedTaskId = null
  pollingStopped.value = true
  if (props.visible && props.taskId != null && !unmounted) {
    void loadComparison({ autoResume: false })
  }
}

// ===== 应用 / 回滚点击与确认 =====

/** 「应用此组合」：先确保预览已加载（缺失/失败时先重试），再弹二次确认 */
async function onApplyClick(): Promise<void> {
  const taskId = props.taskId
  const key = selectedKey.value
  if (
    taskId == null ||
    !key ||
    applying.value ||
    rollingBack.value ||
    applyRunning.value ||
    anyRollbackRunning.value
  ) {
    return
  }
  if (loading.value || previewLoading.value) return
  if (preview.value?.combo_key !== key) {
    await loadPreview(key)
  }
  if (props.taskId !== taskId || selectedKey.value !== key) return
  if (!preview.value || preview.value.combo_key !== key) {
    Message.error(previewError.value || '应用预览尚未就绪，请稍后重试')
    return
  }
  if (preview.value.applicable_count <= 0) {
    Message.warning('该组合没有可应用的素材，无法应用')
    return
  }
  applyConfirmVisible.value = true
}

/** 确认应用：调用 apply 接口创建后台任务并开始轮询 */
async function confirmApply(): Promise<void> {
  const taskId = props.taskId
  const comboKey = selectedKey.value
  if (taskId == null || !comboKey || applying.value || rollingBack.value) return
  const session = sessionSeq
  applyConfirmVisible.value = false
  pollingStopped.value = false
  applying.value = true
  activeKind.value = 'apply'
  try {
    const res = await applyRecommendedCombo(taskId, comboKey)
    // 提交在途已关闭/切任务/卸载：不启动隐藏轮询、不更新状态/emit；任务仍后台执行，
    // 重新打开时由 latest_apply / apply_batches 接管
    if (!isCurrentSession(taskId, session)) {
      reloadIfBackOnTask(taskId)
      return
    }
    Message.success(res.message || `已创建应用任务 #${res.task_id}`)
    autoResumedTaskId = res.task_id
    startApplyPolling(res.task_id, taskId, session)
  } catch (e) {
    if (!isCurrentSession(taskId, session)) {
      // 关闭后马上重开同一任务时请求失败仍提示；关闭/切走则不打扰当前界面
      if (!unmounted && props.visible && props.taskId === taskId) {
        Message.error(describeAnalysisReviewError(e, '创建应用任务失败'))
      }
      return
    }
    applying.value = false
    activeKind.value = null
    Message.error(describeAnalysisReviewError(e, '创建应用任务失败'))
  }
}

/** 打开回滚二次确认（「上次应用」按钮与「应用记录」行共用；目标批次决定回滚哪一批） */
function openRollbackConfirm(batch: LatestApply): void {
  if (applying.value || applyRunning.value || rollingBack.value || anyRollbackRunning.value) return
  if (!batch.can_rollback) return
  rollbackConfirmTarget.value = batch
  rollbackConfirmVisible.value = true
}

/** 「回滚上次应用」/「重试回滚」：满足条件才弹二次确认 */
function onRollbackClick(): void {
  const latest = latestApply.value
  if (!latest) return
  openRollbackConfirm(latest)
}

/** 确认回滚：按目标批次 id 调 rollback 接口创建后台任务并开始轮询 */
async function confirmRollback(): Promise<void> {
  const target = rollbackConfirmTarget.value
  const taskId = props.taskId
  if (!target || taskId == null || rollingBack.value || applying.value) return
  const session = sessionSeq
  rollbackConfirmVisible.value = false
  pollingStopped.value = false
  rollingBack.value = true
  rollbackTargetBatchId.value = target.id
  activeKind.value = 'rollback'
  try {
    const res = await rollbackApplyBatch(target.id)
    // 提交在途已关闭/切任务/卸载：不启动隐藏轮询、不 emit；任务仍后台执行
    if (!isCurrentSession(taskId, session)) {
      reloadIfBackOnTask(taskId)
      return
    }
    Message.success(res.message || `已创建回滚任务 #${res.task_id}`)
    autoResumedTaskId = res.task_id
    startRollbackPolling(res.task_id, taskId, session, target.id)
  } catch (e) {
    if (!isCurrentSession(taskId, session)) {
      if (!unmounted && props.visible && props.taskId === taskId) {
        Message.error(describeAnalysisReviewError(e, '创建回滚任务失败'))
      }
      return
    }
    rollingBack.value = false
    rollbackTargetBatchId.value = null
    activeKind.value = null
    Message.error(describeAnalysisReviewError(e, '创建回滚任务失败'))
  }
}

// ===== 显隐与生命周期 =====

/** 打开：重置内存态并按 taskId 加载（关闭后重开时以 latest_apply / apply_batches 为准恢复状态） */
function open(): void {
  stopPolling()
  pollingTask.value = null
  resetState()
  if (props.taskId != null) void loadComparison()
}

/** 关闭：停止本地轮询并复位状态；后台任务继续，重新打开后按 latest/apply_batches 接管 */
function closeSideEffects(): void {
  stopPolling()
  pollingTask.value = null
  // 关闭即结束当前会话：在途提交响应不再接管/emit（任务仍后台执行）
  sessionSeq += 1
  activePollingTaskId = null
  comparisonSeq += 1
  previewSeq += 1
  loading.value = false
  previewLoading.value = false
  applying.value = false
  rollingBack.value = false
  activeKind.value = null
  pollingStopped.value = false
  rollbackTargetBatchId.value = null
  autoResumedTaskId = null
  applyConfirmVisible.value = false
  rollbackConfirmVisible.value = false
  rollbackConfirmTarget.value = null
}

function onVisibleChange(value: boolean): void {
  emit('update:visible', value)
}

// 合并监听显隐与 taskId：同一 tick 内「切任务 + 打开」只触发一次加载（避免重复请求与
// 先开的请求被后开的 resetState 作废）；打开期间切换任务则重新加载。
watch(
  () => [props.visible, props.taskId] as const,
  ([visible, taskId], old) => {
    const prevVisible = old?.[0] ?? false
    const prevTaskId = old?.[1] ?? null
    if (visible) {
      if (!prevVisible || taskId !== prevTaskId) open()
    } else if (prevVisible) {
      closeSideEffects()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  unmounted = true
  sessionSeq += 1
  activePollingTaskId = null
  stopPolling()
  comparisonSeq += 1
  previewSeq += 1
})
</script>

<template>
  <a-modal
    :visible="visible"
    :title="modalTitle"
    :width="1080"
    :footer="false"
    :modal-style="{ maxWidth: '96vw' }"
    :mask-closable="true"
    @update:visible="onVisibleChange"
  >
    <div class="compare-modal">
      <!-- 首次加载 -->
      <div v-if="loading && !comparison" class="compare-loading" role="status">
        <a-spin :loading="true" />
        <span>正在加载组合对比数据…</span>
      </div>

      <!-- 错误态：旧任务 / 未完成 / 无成功日志 / 网络失败（不显示空表） -->
      <div v-else-if="loadError" class="compare-error">
        <a-alert type="error" show-icon title="无法加载组合对比">
          <div class="compare-error-msg">{{ loadError }}</div>
          <div class="compare-error-hint">
            仅支持已结束且分析日志带任务 ID
            的组合分析任务；旧任务、未完成任务或无成功日志的任务暂不支持自动对比。
          </div>
        </a-alert>
        <div class="compare-error-actions">
          <a-button size="small" :loading="loading" @click="refresh">
            <template #icon><IconRefresh /></template>
            重试
          </a-button>
        </div>
      </div>

      <!-- 200 但没有任何组合结果：明确空态而不是空表 -->
      <div v-else-if="comparison && combinations.length === 0" class="compare-error">
        <a-empty
          description="该任务没有可对比的组合结果（可能没有成功日志、任务被取消或组合均未执行）"
        />
        <div class="compare-error-actions">
          <a-button size="small" :loading="loading" @click="refresh">重新加载</a-button>
        </div>
      </div>

      <template v-else-if="comparison">
        <!-- 头部：任务 id / 状态 / 素材数 / 组合数 / 完成时间 + 刷新 -->
        <div class="compare-header">
          <div class="compare-header-meta">
            <span class="compare-task-id">任务 #{{ comparison.task.id }}</span>
            <StatusTag :status="comparison.task.status" />
            <span class="meta-item">素材 {{ comparison.material_count }}</span>
            <span class="meta-item">组合 {{ comparison.combination_count }}</span>
            <span class="meta-item">
              完成时间
              <span class="nowrap">{{ formatDateTime(comparison.task.updated_at) }}</span>
            </span>
          </div>
          <a-button size="small" :loading="loading" @click="refresh">
            <template #icon><IconRefresh /></template>
            刷新
          </a-button>
        </div>

        <a-alert v-if="refreshError" type="warning" show-icon class="refresh-error">
          {{ refreshError }}
        </a-alert>
        <!-- 轮询因连续失败/任务被删除而停止：任务仍可能在后台执行，刷新可重新接管 -->
        <a-alert
          v-if="pollingStopped && (applyRunning || anyRollbackRunning)"
          type="warning"
          show-icon
          title="状态轮询已停止"
          class="polling-stopped"
        >
          任务仍在后台执行；点击右上角「刷新」可重新获取最新状态并接管轮询，或到任务中心查看进度/取消。
        </a-alert>

        <!-- 推荐摘要 / 无推荐说明 -->
        <div v-if="comparison.recommendation" class="recommend-banner">
          <div class="recommend-title">
            <a-tag color="green" size="small">推荐组合</a-tag>
            <span class="recommend-name">
              {{
                recommendedCombo
                  ? comboLabel(recommendedCombo)
                  : comparison.recommendation.combo_key
              }}
            </span>
            <span class="recommend-score">
              综合分 {{ formatNumber(comparison.recommendation.score, 1) }}
            </span>
          </div>
          <div class="recommend-reason">{{ comparison.recommendation.reason }}</div>
        </div>
        <a-alert v-else type="info" show-icon title="未自动推荐组合" class="recommend-banner">
          本次任务没有成功日志或所有组合得分均为
          0，未自动推荐；请手动选择组合查看应用预览（默认选中第一行）。
        </a-alert>
        <a-alert v-if="singleComboHint" type="info" show-icon class="single-combo-hint">
          本次任务只有 1 个组合，无法计算组合间一致性；仍可查看指标并应用该组合。
        </a-alert>

        <!-- 组合汇总表（按综合分排序，点选行/单选框切换） -->
        <section class="compare-section" aria-label="组合指标汇总">
          <div class="section-head">
            <h3 class="section-title">组合指标汇总</h3>
            <span class="section-sub">按综合分从高到低排序；点击行或单选按钮切换组合</span>
          </div>
          <div class="combo-table-wrap">
            <a-table
              class="combo-table"
              :columns="comboColumns"
              :data="combinations"
              :pagination="false"
              :loading="loading"
              :bordered="false"
              size="small"
              row-key="combo_key"
              :row-class="comboRowClass"
              @row-click="onComboRowClick"
            />
          </div>
        </section>

        <!-- 公式说明（可折叠） -->
        <section class="compare-section" aria-label="推荐公式说明">
          <div class="section-head">
            <h3 class="section-title">推荐公式说明</h3>
            <a-button
              size="mini"
              type="text"
              :aria-expanded="formulaOpen"
              @click="formulaOpen = !formulaOpen"
            >
              {{ formulaOpen ? '收起' : '展开' }}
            </a-button>
          </div>
          <div v-if="formulaOpen" class="formula-panel">
            <div class="formula-weights">
              <span class="formula-label">权重：</span>
              <a-tag
                v-for="item in formulaWeightItems"
                :key="item.key"
                size="small"
                color="arcoblue"
              >
                {{ item.label }} {{ item.percent }}%
              </a-tag>
              <span v-if="formulaWeightItems.length === 0" class="muted">—</span>
            </div>
            <p v-if="comparison.formula.consistency_available === false" class="formula-note">
              本次组合间的一致性不可用（仅一个组合或没有可比较的标签对），综合分已去掉一致性项并按其余权重归一化。
            </p>
            <p v-if="comparison.formula.notes" class="formula-note">
              {{ comparison.formula.notes }}
            </p>
            <p class="formula-note muted">
              综合分 =
              成功率、平均置信度、标签覆盖、一致性、耗时各项得分按权重加权求和（0~100）；平均耗时越短速度分越高。
            </p>
          </div>
        </section>

        <!-- 应用预览 -->
        <section class="compare-section" aria-label="应用预览">
          <div class="section-head">
            <h3 class="section-title">应用预览</h3>
            <span v-if="selectedCombo" class="section-sub">{{ comboLabel(selectedCombo) }}</span>
          </div>
          <a-spin :loading="previewLoading" style="display: block">
            <div v-if="previewError" class="preview-error">
              <a-alert type="error" show-icon title="应用预览加载失败">
                {{ previewError }}
              </a-alert>
              <a-button size="small" :loading="previewLoading" @click="retryPreview">
                重试加载预览
              </a-button>
            </div>
            <template v-else-if="preview && preview.combo_key === selectedKey">
              <div class="preview-stats">
                <div class="preview-stat">
                  <span class="stat-label">可应用</span>
                  <span class="stat-value stat-strong">{{ preview.applicable_count }} 个素材</span>
                </div>
                <div class="preview-stat">
                  <span class="stat-label">跳过无日志</span>
                  <span class="stat-value">{{ previewSkipCount('no_log') }} 个</span>
                </div>
                <div class="preview-stat">
                  <span class="stat-label">跳过失败</span>
                  <span class="stat-value">{{ previewSkipCount('failed') }} 个</span>
                </div>
                <div class="preview-stat">
                  <span class="stat-label">跳过已删除</span>
                  <span class="stat-value">{{ previewSkipCount('deleted') }} 个</span>
                </div>
                <div class="preview-stat">
                  <span class="stat-label">跳过无标签</span>
                  <span class="stat-value">{{ previewSkipCount('no_tags') }} 个</span>
                </div>
                <div class="preview-stat preview-stat-wide">
                  <span class="stat-label">已有 AI 标签</span>
                  <span v-if="preview.existing_ai_tagged_count > 0" class="stat-value warn">
                    将覆盖 {{ preview.existing_ai_tagged_count }} 个素材的
                    {{ preview.existing_ai_tag_count }} 个 AI 标签（手动标签保留）
                  </span>
                  <span v-else class="stat-value ok">不会覆盖现有 AI 标签</span>
                </div>
              </div>
              <p class="preview-note">
                应用会覆盖这些素材现有的 AI
                标签，保留手动/种子标签；应用前自动保存快照，可在下方「上次应用与回滚」/「应用记录」中回滚。
                无日志、失败、已删除、无标签（成功但 0 标签）的素材不会应用，也不进入快照（跳过合计
                {{ previewSkipped.total }} 个）。
              </p>
              <a-alert
                v-if="preview.applicable_count === 0"
                type="warning"
                show-icon
                class="preview-empty"
              >
                该组合没有可应用的素材（可能素材已删除、分析失败、无日志或成功但 0
                标签），无法应用。
              </a-alert>
              <div v-if="preview.sample.length" class="sample-grid" aria-label="应用预览样例素材">
                <div
                  v-for="sample in preview.sample.slice(0, 20)"
                  :key="sample.inspiration_id"
                  class="sample-card"
                >
                  <div class="sample-thumb">
                    <img
                      v-if="sample.thumbnail_path"
                      :src="getFileUrl(sample.thumbnail_path)"
                      :alt="`素材 ${sample.inspiration_id} 缩略图`"
                      loading="lazy"
                    />
                    <span v-else class="sample-thumb-placeholder">无缩略图</span>
                  </div>
                  <div class="sample-meta">
                    <div class="sample-author">{{ sampleAuthor(sample) }}</div>
                    <div class="sample-tags">
                      <a-tag
                        v-for="tag in sample.tags.slice(0, 8)"
                        :key="`${sample.inspiration_id}-${tag.category}-${tag.name}`"
                        size="small"
                      >
                        {{ tag.name }}
                      </a-tag>
                      <span v-if="sample.tags.length > 8" class="more-tags">
                        +{{ sample.tags.length - 8 }}
                      </span>
                      <span v-if="sample.tags.length === 0" class="muted">（无标签）</span>
                    </div>
                  </div>
                </div>
              </div>
              <p v-else class="muted">暂无样例素材</p>
            </template>
            <div v-else-if="!previewLoading" class="preview-placeholder">
              {{
                selectedKey ? '请稍候，正在加载所选组合的应用预览…' : '请选择一个组合查看应用预览'
              }}
            </div>
          </a-spin>
          <!-- 应用按钮固定在预览区底部：预览失败时也可点击（会先重试加载预览再弹确认） -->
          <div class="preview-actions">
            <span v-if="applying" class="action-hint">
              应用任务执行中…关闭弹窗后仍会继续，可在任务中心查看进度或取消。
            </span>
            <a-button
              type="primary"
              size="small"
              :loading="applying"
              :disabled="applyButtonDisabled"
              :title="applyButtonTitle"
              @click="onApplyClick"
            >
              应用此组合
            </a-button>
          </div>
        </section>

        <!-- 上次应用与回滚 -->
        <section class="compare-section" aria-label="上次应用与回滚">
          <div class="section-head">
            <h3 class="section-title">上次应用与回滚</h3>
          </div>
          <template v-if="latestApply">
            <div class="latest-apply">
              <div class="latest-row">
                <span class="latest-label">应用组合</span>
                <span class="latest-value">
                  {{ latestApply.model_name }} × {{ latestApply.prompt_label }}
                </span>
                <a-tag :color="applyStatusColor(latestApply.status)" size="small">
                  {{ applyStatusLabel(latestApply.status) }}
                </a-tag>
              </div>
              <div class="latest-row">
                <span class="latest-label">应用结果</span>
                <span class="latest-value">
                  已应用 {{ latestApply.applied_count }} 个素材
                  <template v-if="latestApply.failed_count > 0">
                    · 失败 {{ latestApply.failed_count }}
                  </template>
                  <template v-if="latestApply.skipped_count > 0">
                    · 跳过 {{ latestApply.skipped_count }}
                  </template>
                </span>
              </div>
              <div class="latest-row">
                <span class="latest-label">应用时间</span>
                <span class="latest-value nowrap">
                  {{ formatDateTime(latestApply.finished_at || latestApply.created_at) }}
                </span>
                <span v-if="latestApply.rolled_back_at" class="latest-rolled">
                  已回滚于 {{ formatDateTime(latestApply.rolled_back_at) }}
                </span>
              </div>
              <p v-if="applyHint" class="latest-hint">{{ applyHint }}</p>
              <p v-if="rollbackHint" class="latest-hint">{{ rollbackHint }}</p>
              <div class="rollback-actions">
                <span v-if="rollingBack || rollbackRunning" class="action-hint">
                  回滚中…关闭弹窗后仍会继续，可在任务中心查看进度或取消。
                </span>
                <a-button
                  v-if="rollbackButtonVisible"
                  size="small"
                  type="outline"
                  status="warning"
                  :loading="rollingBack || rollbackRunning"
                  :disabled="rollbackButtonDisabled"
                  @click="onRollbackClick"
                >
                  {{ rollbackButtonLabel }}
                </a-button>
              </div>
            </div>
          </template>
          <p v-else class="muted">尚未应用过任何组合；应用后可在此查看批次并回滚。</p>
        </section>

        <!-- 应用记录：逐批次查看与回滚（失败/无快照的新批次不会遮蔽旧批次的可回滚入口） -->
        <section v-if="applyBatches.length > 0" class="compare-section" aria-label="应用记录">
          <div class="section-head">
            <h3 class="section-title">应用记录</h3>
            <span class="section-sub">
              最近
              {{ applyBatches.length }}
              个应用批次（最新在前）；每行可单独回滚，旧批次不会被失败的新批次遮蔽
            </span>
          </div>
          <div class="batch-list">
            <div
              v-for="batch in applyBatches"
              :key="batch.id"
              class="batch-row"
              :class="{
                'batch-row-latest': !!latestApply && batch.id === latestApply.id,
                'batch-row-busy': batchRollbackBusy(batch),
              }"
            >
              <div class="batch-main">
                <div class="batch-title">
                  <span class="batch-id">批次 #{{ batch.id }}</span>
                  <a-tag :color="applyStatusColor(batch.status)" size="small">
                    {{ applyStatusLabel(batch.status) }}
                  </a-tag>
                  <a-tag
                    v-if="latestApply && batch.id === latestApply.id"
                    size="small"
                    color="arcoblue"
                  >
                    最新
                  </a-tag>
                  <span class="batch-combo">
                    {{ batch.model_name }} × {{ batch.prompt_label }}
                  </span>
                </div>
                <div class="batch-meta">
                  <span>已应用 {{ batch.applied_count }} 个素材</span>
                  <span v-if="batch.failed_count > 0">失败 {{ batch.failed_count }}</span>
                  <span v-if="batch.skipped_count > 0">跳过 {{ batch.skipped_count }}</span>
                  <span class="nowrap">
                    应用时间 {{ formatDateTime(batch.finished_at || batch.created_at) }}
                  </span>
                </div>
                <div class="batch-state">回滚状态：{{ batchRollbackStateText(batch) }}</div>
              </div>
              <div class="batch-actions">
                <a-button
                  v-if="batchRollbackVisible(batch)"
                  size="small"
                  type="outline"
                  status="warning"
                  :loading="batchRollbackBusy(batch)"
                  :disabled="batchRollbackDisabled(batch)"
                  @click="openRollbackConfirm(batch)"
                >
                  {{ batchRollbackLabel(batch) }}
                </a-button>
              </div>
            </div>
          </div>
        </section>
      </template>

      <div v-else class="preview-placeholder">未选择任务</div>
    </div>
  </a-modal>

  <!-- 二次确认：应用组合 -->
  <a-modal
    :visible="applyConfirmVisible"
    title="确认应用组合"
    :width="560"
    :footer="false"
    :modal-style="{ maxWidth: '92vw' }"
    @update:visible="(v: boolean) => (applyConfirmVisible = v)"
  >
    <div v-if="preview" class="confirm-body">
      <p class="confirm-lead">
        即将把「{{ preview.model_name }} × {{ preview.prompt_label }}」的 AI 标签应用到素材：
      </p>
      <ul class="confirm-list">
        <li>
          可应用 <strong>{{ preview.applicable_count }}</strong> 个素材；将跳过
          <strong>{{ previewSkipped.total }}</strong> 个素材（{{
            previewSkippedText
          }}）。跳过项不会写入，也不进入快照。
        </li>
        <li v-if="preview.existing_ai_tagged_count > 0">
          将覆盖 {{ preview.existing_ai_tagged_count }} 个素材上现有的
          {{ preview.existing_ai_tag_count }} 个 AI 标签；<strong>手动/种子标签会保留</strong>。
        </li>
        <li v-else>
          这些素材当前没有 AI 标签，<strong>不会覆盖现有 AI 标签</strong>；手动/种子标签会保留。
        </li>
        <li>应用前会自动保存快照，之后可在「上次应用与回滚」/「应用记录」中一键回滚。</li>
        <li>应用由后台任务执行，关闭弹窗后仍会继续，可在任务中心查看进度或取消。</li>
      </ul>
      <div class="confirm-actions">
        <a-button size="small" :disabled="applying" @click="applyConfirmVisible = false">
          取消
        </a-button>
        <a-button type="primary" size="small" :loading="applying" @click="confirmApply">
          确认应用
        </a-button>
      </div>
    </div>
  </a-modal>

  <!-- 二次确认：回滚上次应用 -->
  <a-modal
    :visible="rollbackConfirmVisible"
    :title="rollbackConfirmTitle"
    :width="560"
    :footer="false"
    :modal-style="{ maxWidth: '92vw' }"
    @update:visible="(v: boolean) => (rollbackConfirmVisible = v)"
  >
    <div v-if="rollbackConfirmTarget" class="confirm-body">
      <p class="confirm-lead">
        确定回滚批次 #{{ rollbackConfirmTarget.id }}（{{ rollbackConfirmTarget.model_name }} ×
        {{ rollbackConfirmTarget.prompt_label }}）的应用？
      </p>
      <ul class="confirm-list">
        <li v-if="rollbackConfirmTarget.rolled_back_at">
          该批次已于 {{ formatDateTime(rollbackConfirmTarget.rolled_back_at) }} 回滚，无需重复回滚。
        </li>
        <li v-else-if="rollbackConfirmTarget.applied_count > 0">
          将恢复 {{ rollbackConfirmTarget.applied_count }} 个素材在应用前的 AI 标签与主色。
        </li>
        <li v-else>将按已保存的快照恢复快照内素材在应用前的 AI 标签与主色。</li>
        <li>
          <strong>若这些素材之后又写入了新的 AI 标签，也会被覆盖</strong>；手动/种子标签保留。
        </li>
        <li>回滚只针对快照内素材；已删除/在垃圾桶的素材会跳过。</li>
        <li>
          本次回滚只影响批次 #{{
            rollbackConfirmTarget.id
          }}；该任务下其它批次不会自动回滚，可分别回滚。
        </li>
        <li>回滚由后台任务执行，关闭弹窗后仍会继续，可在任务中心查看进度或取消。</li>
      </ul>
      <div class="confirm-actions">
        <a-button size="small" :disabled="rollingBack" @click="rollbackConfirmVisible = false">
          取消
        </a-button>
        <a-button
          type="primary"
          status="warning"
          size="small"
          :loading="rollingBack"
          @click="confirmRollback"
        >
          确认回滚
        </a-button>
      </div>
    </div>
  </a-modal>
</template>

<style scoped>
.compare-modal {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.compare-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 180px;
  color: var(--ink-2);
  font-size: 13px;
}

.compare-error {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 8px 0;
}

.compare-error-msg {
  font-size: 13px;
  line-height: 1.6;
  word-break: break-word;
}

.compare-error-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.6;
}

.compare-error-actions {
  display: flex;
  justify-content: flex-start;
}

.compare-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.compare-header-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13px;
  color: var(--ink-2);
}

.compare-task-id {
  font-weight: 600;
  color: var(--ink);
  font-size: 14px;
}

.meta-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.nowrap {
  white-space: nowrap;
}

.recommend-banner {
  padding: 10px 12px;
  background: var(--pine-soft);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
}

.recommend-title {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.recommend-name {
  font-weight: 600;
  font-size: 13px;
  color: var(--ink);
}

.recommend-score {
  font-size: 12px;
  color: var(--ink-2);
}

.recommend-reason {
  margin-top: 6px;
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.6;
}

.single-combo-hint {
  margin-top: -4px;
}

.refresh-error {
  margin-top: -4px;
}

.compare-section {
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  padding: 12px;
  background: var(--sheet);
}

.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.section-title {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

.section-sub {
  font-size: 12px;
  color: var(--ink-3);
}

.combo-table-wrap {
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
}

.combo-table {
  width: 100%;
  /* 10 列指标表：窄屏（iPad/手机）下横向滚动，避免组合名列被压成一条缝 */
  min-width: 980px;
}

.combo-table :deep(tr) {
  cursor: pointer;
}

.combo-table :deep(.combo-row-selected) {
  background: var(--pine-soft);
}

.combo-table :deep(.combo-row-selected td) {
  background: var(--pine-soft) !important;
}

.combo-radio {
  accent-color: var(--pine);
  cursor: pointer;
  width: 15px;
  height: 15px;
}

.combo-cell {
  line-height: 1.45;
}

.combo-name {
  font-size: 13px;
  color: var(--ink);
  word-break: break-word;
}

.combo-version {
  margin-top: 2px;
  font-size: 11px;
  color: var(--ink-3);
}

.metric-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
  line-height: 1.35;
}

.metric-main {
  font-size: 13px;
  color: var(--ink);
}

.metric-sub {
  font-size: 11px;
  color: var(--ink-3);
}

.score-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
  line-height: 1.35;
}

.score-main {
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.score-rank {
  font-size: 11px;
  color: var(--ink-3);
}

.muted {
  color: var(--ink-3);
  font-size: 12px;
}

.formula-panel {
  padding: 10px;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.7;
}

.formula-weights {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.formula-label {
  color: var(--ink-2);
}

.formula-note {
  margin: 6px 0 0;
}

.preview-error {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.preview-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.preview-stat {
  flex: 1 1 180px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  background: var(--sheet-2);
  border-radius: var(--radius-sm);
}

.stat-label {
  font-size: 11px;
  color: var(--ink-3);
}

.stat-value {
  font-size: 13px;
  color: var(--ink);
  line-height: 1.45;
}

.stat-strong {
  font-weight: 600;
}

.stat-value.warn {
  color: var(--seal);
}

.stat-value.ok {
  color: var(--pine);
}

.preview-note {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.6;
}

.preview-empty {
  margin-top: 8px;
}

.sample-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(132px, 1fr));
  gap: 8px;
  margin-top: 10px;
  max-height: 320px;
  overflow-y: auto;
}

.sample-card {
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--sheet);
}

.sample-thumb {
  height: 104px;
  background: var(--sheet-2);
  display: flex;
  align-items: center;
  justify-content: center;
}

.sample-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.sample-thumb-placeholder {
  font-size: 11px;
  color: var(--ink-3);
}

.sample-meta {
  padding: 6px;
}

.sample-author {
  font-size: 12px;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-bottom: 4px;
}

.sample-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 3px;
}

.more-tags {
  font-size: 11px;
  color: var(--ink-3);
}

.preview-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
}

.action-hint {
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.5;
}

.preview-placeholder {
  font-size: 12px;
  color: var(--ink-3);
  padding: 8px 0;
}

.latest-apply {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.latest-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 13px;
}

.latest-label {
  width: 64px;
  flex-shrink: 0;
  font-size: 12px;
  color: var(--ink-3);
}

.latest-value {
  color: var(--ink);
}

.latest-rolled {
  font-size: 12px;
  color: var(--pine);
}

.latest-hint {
  margin: 0;
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.6;
}

.rollback-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  flex-wrap: wrap;
}

.polling-stopped {
  margin-top: -4px;
}

.preview-stat-wide {
  flex: 2 1 260px;
}

/* 应用记录：逐批次列表（窄屏下操作按钮换行到下一行，不挤压组合名） */
.batch-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.batch-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 10px;
  background: var(--sheet-2);
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
}

.batch-row-latest {
  border-color: var(--pine);
}

.batch-row-busy {
  background: var(--seal-soft);
}

.batch-main {
  flex: 1 1 320px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.batch-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.batch-id {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
}

.batch-combo {
  font-size: 13px;
  color: var(--ink);
  word-break: break-word;
}

.batch-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--ink-2);
}

.batch-state {
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.5;
}

.batch-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.confirm-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.confirm-lead {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.6;
}

.confirm-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  color: var(--ink-2);
  line-height: 1.8;
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 6px;
}

@media (max-width: 640px) {
  .sample-grid {
    grid-template-columns: repeat(auto-fill, minmax(110px, 1fr));
  }

  .latest-label {
    width: auto;
  }
}
</style>
