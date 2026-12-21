<script setup lang="ts">
/**
 * 「组合分析结果」卡片：展示最近的 multi_analyze 任务，并打开对比/推荐弹窗。
 *
 * 数据：GET /tasks?type=multi_analyze&size=20（列表项 result 为后端裁剪的 result_summary，
 * 足够展示素材数/组合数与成功/失败摘要；完整对比数据由弹窗单独拉取）。
 *
 * 刷新时机：
 * - 挂载时加载；父级在组合任务结算后递增 refreshKey（AnalysisPanel 的 onTaskSettled）→ 重载；
 * - 卡片自带刷新按钮；低频轮询（默认 15s）只作兜底，页面不可见时跳过，且 usePolling 自带
 *   「上一轮未结束不叠加」保护，避免请求风暴；
 * - 应用/回滚任务成功后弹窗 emit，卡片重载并通知父级刷新队列/统计；
 * - 运行中/已暂停任务不可点「查看对比 / 推荐」（按钮禁用并提示），终态才可点；
 *   旧任务点击后由弹窗展示后端返回的「旧任务不支持自动对比」中文错误。
 */

import { computed, h, onMounted, ref, watch } from 'vue'
import { Button, type TableColumnData } from '@arco-design/web-vue'
import { IconRefresh } from '@arco-design/web-vue/es/icon'
import StatusTag from '@/components/common/StatusTag.vue'
import AnalysisTaskCompareModal from '@/components/model/AnalysisTaskCompareModal.vue'
import { fetchRecentMultiTasks } from '@/api/analysisReview'
import { describeAnalysisReviewError } from '@/api/analysisReviewError'
import { usePolling } from '@/composables/usePolling'
import { formatDateTime, renderTimeCell } from '@/utils/format'
import { summarizeResult } from '@/utils/taskPresentation'
import { isTaskTerminalStatus } from '@/types/task'
import type { MultiAnalyzeTaskItem } from '@/types/analysisReview'

const props = withDefaults(
  defineProps<{
    /** 父级在组合分析任务结算后递增，用于触发列表刷新 */
    refreshKey?: number
    /** 兜底轮询间隔（毫秒）；<=0 关闭自动轮询（测试可显式关闭） */
    pollIntervalMs?: number
  }>(),
  { refreshKey: 0, pollIntervalMs: 15000 },
)

const emit = defineEmits<{
  /** 应用/回滚任务成功完成，父级可刷新队列统计/分析任务列表 */
  (e: 'changed'): void
}>()

/** 最近 20 条组合分析任务 */
const MAX_TASKS = 20

const tasks = ref<MultiAnalyzeTaskItem[]>([])
const loading = ref(false)
const error = ref('')

/** 对比弹窗状态：由卡片内部持有，AnalysisPanel / 任务中心共用同一个弹窗组件 */
const compareVisible = ref(false)
const compareTaskId = ref<number | null>(null)

let loadSeq = 0

/** 加载最近组合分析任务（慢的旧响应不覆盖新响应；失败保留旧列表并提示） */
async function loadTasks(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  try {
    const items = await fetchRecentMultiTasks(MAX_TASKS)
    if (seq !== loadSeq) return
    tasks.value = items
    error.value = ''
  } catch (e) {
    if (seq !== loadSeq) return
    error.value = describeAnalysisReviewError(e, '加载组合分析任务失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 兜底低频轮询：页面隐藏时跳过（避免后台标签页持续打接口） */
const { start: startPoll } = usePolling({
  intervalMs: () => Math.max(0, props.pollIntervalMs),
  immediate: false,
  callback: () => {
    if (typeof document !== 'undefined' && document.hidden) return
    return loadTasks()
  },
})

onMounted(() => {
  void loadTasks()
  if (props.pollIntervalMs > 0) startPoll()
})

// 父级在任务结算/提交后递增 refreshKey → 立即重载（不依赖 15s 兜底轮询）
watch(
  () => props.refreshKey,
  (value, oldValue) => {
    if (value === oldValue) return
    void loadTasks()
  },
)

/**
 * 从 result_summary 与 task.total 解析素材数/组合数。
 *
 * 素材数优先取「实际分析素材数」：后端实际值（result.material_count，若下发）或
 * `floor(task.total / 组合数)`（与对比接口 material_count 同口径）；`total_requested`
 * 是请求分析素材数（可能含被过滤素材），仅作降级/差异标注，避免与弹窗 material_count 不一致。
 */
function taskScale(row: MultiAnalyzeTaskItem): {
  materialCount: number | null
  combinationCount: number | null
  requestedCount: number | null
  totalItems: number
} {
  const result = (row.result ?? {}) as Record<string, unknown>
  const rawCombinations = result.combinations
  const combinationCount = Array.isArray(rawCombinations)
    ? rawCombinations.length
    : typeof result.combination_count === 'number'
      ? result.combination_count
      : null
  const requestedCount = typeof result.total_requested === 'number' ? result.total_requested : null
  const backendMaterial =
    typeof result.material_count === 'number'
      ? result.material_count
      : typeof result.actual_material_count === 'number'
        ? result.actual_material_count
        : null
  let materialCount: number | null = backendMaterial
  if (combinationCount != null && combinationCount > 0 && row.total > 0) {
    const derived = Math.floor(row.total / combinationCount)
    if (derived > 0) {
      materialCount = materialCount == null ? derived : Math.max(materialCount, derived)
    }
  }
  return { materialCount, combinationCount, requestedCount, totalItems: row.total }
}

function scaleText(row: MultiAnalyzeTaskItem): string {
  const { materialCount, combinationCount, requestedCount, totalItems } = taskScale(row)
  const parts: string[] = []
  if (materialCount != null) {
    parts.push(`素材 ${materialCount}`)
    if (combinationCount != null) parts.push(`组合 ${combinationCount}`)
    else if (totalItems > 0) parts.push(`共 ${totalItems} 项`)
    // 请求数 ≠ 实际分析数时才标注，避免把「请求素材 N」误当实际素材数
    if (requestedCount != null && requestedCount !== materialCount) {
      parts.push(`请求素材 ${requestedCount}`)
    }
    return parts.join(' · ')
  }
  if (combinationCount != null) {
    parts.push(`组合 ${combinationCount}`)
    if (requestedCount != null) parts.push(`请求素材 ${requestedCount}`)
    else if (totalItems > 0) parts.push(`共 ${totalItems} 项`)
    return parts.join(' · ')
  }
  if (requestedCount != null) {
    parts.push(`请求素材 ${requestedCount}`)
    if (totalItems > 0) parts.push(`共 ${totalItems} 项`)
    return parts.join(' · ')
  }
  return totalItems > 0 ? `共 ${totalItems} 项分析` : '—'
}

/** 终态展示结果摘要；非终态说明当前阶段与「完成后可查看」 */
function summaryText(row: MultiAnalyzeTaskItem): string {
  if (!isTaskTerminalStatus(row.status)) {
    if (row.status === 'running') return '任务运行中，完成后可查看对比与推荐'
    if (row.status === 'paused') return '任务已暂停，恢复并完成后可查看'
    return '任务排队中，完成后可查看对比与推荐'
  }
  const text = summarizeResult('multi_analyze', row.result, row.error || '')
  if (text) return text
  const rawTotal = row.result?.total
  const totalItems = typeof rawTotal === 'number' ? rawTotal : row.total
  return totalItems > 0 ? `共 ${totalItems} 项分析` : '—'
}

/** 打开对比弹窗：仅终态任务允许（旧任务由弹窗展示后端中文错误） */
function openCompare(row: MultiAnalyzeTaskItem): void {
  if (!isTaskTerminalStatus(row.status)) return
  compareTaskId.value = row.id
  compareVisible.value = true
}

/** 应用/回滚成功后：重载列表并通知父级刷新队列/统计 */
function onReviewChanged(): void {
  emit('changed')
  void loadTasks()
}

const columns = computed<TableColumnData[]>(() => [
  {
    title: '任务ID',
    dataIndex: 'id',
    width: 78,
    render: ({ record }) => {
      const row = record as unknown as MultiAnalyzeTaskItem
      return h('span', { class: 'task-id' }, `#${row.id}`)
    },
  },
  {
    title: '状态',
    dataIndex: 'status',
    width: 128,
    render: ({ record }) => {
      const row = record as unknown as MultiAnalyzeTaskItem
      const terminal = isTaskTerminalStatus(row.status)
      return h('div', { class: 'status-cell' }, [
        h(StatusTag, { status: row.status }),
        terminal
          ? null
          : h(
              'span',
              { class: 'status-hint' },
              row.status === 'paused' ? '已暂停，恢复后可查看' : '完成后可查看',
            ),
      ])
    },
  },
  {
    title: '素材 / 组合',
    dataIndex: 'scale',
    width: 150,
    render: ({ record }) => scaleText(record as unknown as MultiAnalyzeTaskItem),
  },
  {
    title: '结果摘要',
    dataIndex: 'summary',
    render: ({ record }) => {
      const row = record as unknown as MultiAnalyzeTaskItem
      const text = summaryText(row)
      // 失败任务的 error 往往较长：给个 tooltip 标题，完整内容仍可读
      return h('span', { class: 'summary-text', title: text }, text)
    },
  },
  {
    title: '创建时间',
    dataIndex: 'created_at',
    width: 156,
    render: ({ record }) => {
      const row = record as unknown as MultiAnalyzeTaskItem
      return renderTimeCell(formatDateTime(row.created_at), {
        style: 'color: var(--color-text-2)',
      })
    },
  },
  {
    title: '完成时间',
    dataIndex: 'finished_at',
    width: 156,
    render: ({ record }) => {
      const row = record as unknown as MultiAnalyzeTaskItem
      if (!isTaskTerminalStatus(row.status)) return renderTimeCell('—')
      return renderTimeCell(formatDateTime(row.updated_at), {
        style: 'color: var(--color-text-2)',
      })
    },
  },
  {
    title: '操作',
    dataIndex: 'actions',
    width: 170,
    render: ({ record }) => {
      const row = record as unknown as MultiAnalyzeTaskItem
      const terminal = isTaskTerminalStatus(row.status)
      return h(
        Button,
        {
          size: 'medium',
          type: terminal ? 'outline' : 'text',
          disabled: !terminal,
          title: terminal ? '查看组合对比与推荐并批量应用' : '任务结束后可查看对比与推荐',
          onClick: () => openCompare(row),
        },
        { default: () => '查看对比 / 推荐' },
      )
    },
  },
])
</script>

<template>
  <a-card title="组合分析结果" size="small" style="margin-bottom: 16px">
    <template #extra>
      <a-button size="small" :loading="loading" @click="loadTasks">
        <template #icon><IconRefresh /></template>
        刷新
      </a-button>
    </template>

    <!-- 失败提示：保留已有列表，可重试（不把整块内容替换成空白） -->
    <div v-if="error" class="results-error">
      <a-alert type="error" show-icon title="加载组合分析任务失败">
        {{ error }}
      </a-alert>
      <a-button size="small" :loading="loading" @click="loadTasks">重试</a-button>
    </div>

    <div v-if="loading && tasks.length === 0" class="results-loading" role="status">
      <a-spin :loading="true" />
      <span>正在加载组合分析任务…</span>
    </div>

    <div v-else-if="tasks.length > 0" role="region" aria-label="组合分析任务列表">
      <a-table
        :columns="columns"
        :data="tasks"
        :loading="loading"
        :bordered="false"
        :pagination="false"
        size="small"
        row-key="id"
      />
    </div>

    <template v-else-if="!error">
      <a-empty description="暂无组合分析任务" />
      <p class="empty-hint">
        在上方提交「多模型 ×
        多提示词组合分析」后，任务完成即可在此查看结果对比与推荐，并批量应用标签（应用前可预览、可回滚）。
      </p>
    </template>

    <!-- 对比 / 推荐 / 应用 / 回滚弹窗（任务中心共用同一组件） -->
    <AnalysisTaskCompareModal
      v-model:visible="compareVisible"
      :task-id="compareTaskId"
      @applied="onReviewChanged"
      @rolled-back="onReviewChanged"
    />
  </a-card>
</template>

<style scoped>
.results-error {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 10px;
}

.results-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 20px 0;
  color: var(--ink-2);
  font-size: 13px;
}

.task-id {
  font-weight: 600;
  color: var(--ink);
}

.status-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  align-items: flex-start;
}

.status-hint {
  font-size: 11px;
  color: var(--ink-3);
  white-space: nowrap;
}

.summary-text {
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.empty-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--ink-3);
  line-height: 1.6;
  text-align: center;
}
</style>
