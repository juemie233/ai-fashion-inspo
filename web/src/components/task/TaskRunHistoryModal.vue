<script setup lang="ts">
/**
 * 任务运行记录弹窗：展示 ``task_run_logs`` 台账（2026-11-02 日志扫描 P1-4）。
 *
 * 每次执行尝试一行（含重试），字段：第几次、状态、开始/结束、耗时、处理量、
 * GPU 型号、错误摘要。此前台账只有表、没有读接口，排障只能手写 SQL；这里接
 * ``GET /api/tasks/{id}/runs``，任务管理页「运行记录」按钮打开。
 *
 * 2026-12-03：表格改为原生 table + 显式纸面色。
 * 背景：用户环境里该弹层 `.arco-table-td` 被外部/深色主题覆盖成白字，和纸面背景
 * 同色；只加 `:deep(.arco-table-td)` 仍压不住注入样式（可能带 !important 或更高
 * 特异性）。这里彻底不再用 Arco table 的类名，所有文字/背景走本组件自己的
 * `.run-table` 规则，避免再被 `.arco-table-*` 主题命中。
 */

import { computed, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import type { TaskRunOut, UnifiedTask } from '@/types/task'
import { fetchTaskRuns } from '@/api/tasks'
import { getApiErrorMessage } from '@/utils/apiError'
import { formatDate } from '@/utils/format'
import { TASK_TYPE_LABELS } from '@/utils/taskLabel'

const props = defineProps<{
  visible: boolean
  task: UnifiedTask | null
}>()
const emit = defineEmits<{ 'update:visible': [value: boolean] }>()

const loading = ref(false)
const runs = ref<TaskRunOut[]>([])

/** 状态中文文案与颜色（台账状态：running/success/retry/failed） */
const RUN_STATUS: Record<string, { label: string; color: string }> = {
  running: { label: '运行中', color: 'blue' },
  success: { label: '成功', color: 'green' },
  retry: { label: '待重试', color: 'orange' },
  failed: { label: '失败', color: 'red' },
}

function attemptLabel(row: TaskRunOut): string {
  return row.attempt === 0 ? '首次' : `第 ${row.attempt + 1} 次`
}

function statusMeta(row: TaskRunOut): { label: string; color: string } {
  return RUN_STATUS[row.status] || { label: row.status, color: 'gray' }
}

/** 单次执行耗时（毫秒转可读文本；未结束返回「进行中」） */
function formatDuration(row: TaskRunOut): string {
  if (!row.finished_at) return row.status === 'running' ? '进行中' : '—'
  const ms = new Date(row.finished_at).getTime() - new Date(row.started_at).getTime()
  if (!Number.isFinite(ms) || ms < 0) return '—'
  if (ms < 1000) return `${ms} ms`
  const seconds = ms / 1000
  if (seconds < 60) return `${seconds.toFixed(1)} s`
  const minutes = Math.floor(seconds / 60)
  return `${minutes} 分 ${Math.round(seconds % 60)} 秒`
}

/** 处理量：f2「我的喜欢/收藏」开始时总数未知（total_count=0），结束后用 item_count 兜底。 */
function countText(row: TaskRunOut): string {
  const total = row.total_count > 0 ? row.total_count : row.item_count
  return `${row.item_count} / ${total}`
}

const title = computed(() => {
  if (!props.task) return '运行记录'
  const typeLabel = TASK_TYPE_LABELS[props.task.type] || props.task.type
  return `运行记录 · ${typeLabel} #${props.task.id}`
})

async function loadRuns() {
  if (!props.task) return
  loading.value = true
  try {
    runs.value = await fetchTaskRuns(props.task.id)
  } catch (e) {
    runs.value = []
    Message.error(getApiErrorMessage(e, '加载运行记录失败'))
  } finally {
    loading.value = false
  }
}

// 打开弹窗或切换任务时拉取；关闭时不清空，避免弹窗收起动画期间闪空态
watch(
  () => [props.visible, props.task?.id] as const,
  ([visible]) => {
    if (visible) loadRuns()
  },
  { immediate: true },
)

function close() {
  emit('update:visible', false)
}
</script>

<template>
  <a-modal :visible="visible" :title="title" :footer="false" :width="960" @cancel="close">
    <div class="run-history-table">
      <div v-if="loading" class="run-history-loading">
        <a-spin :size="20" />
        <span>加载运行记录...</span>
      </div>
      <table v-else class="run-table">
        <colgroup>
          <col class="col-attempt" />
          <col class="col-status" />
          <col class="col-time" />
          <col class="col-time" />
          <col class="col-duration" />
          <col class="col-count" />
          <col class="col-gpu" />
          <col class="col-error" />
        </colgroup>
        <thead>
          <tr>
            <th>第几次</th>
            <th>状态</th>
            <th>开始时间</th>
            <th>结束时间</th>
            <th>耗时</th>
            <th>处理量</th>
            <th>显卡</th>
            <th>错误摘要</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in runs" :key="row.id">
            <td>{{ attemptLabel(row) }}</td>
            <td>
              <a-tag :color="statusMeta(row).color" size="small">
                {{ statusMeta(row).label }}
              </a-tag>
            </td>
            <td class="run-time">{{ formatDate(row.started_at) }}</td>
            <td class="run-time">{{ row.finished_at ? formatDate(row.finished_at) : '—' }}</td>
            <td>{{ formatDuration(row) }}</td>
            <td>{{ countText(row) }}</td>
            <td class="run-gpu">{{ row.gpu_model || '—' }}</td>
            <td class="run-error" :title="row.error || ''">{{ row.error || '—' }}</td>
          </tr>
          <tr v-if="runs.length === 0">
            <td colspan="8" class="run-empty">
              <a-empty description="暂无执行记录（worker 重启后才有台账）" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </a-modal>
</template>

<style scoped>
/* 全部使用本组件自己的类名，显式色值；不再命中 .arco-table-*。
 * !important 用于兜底用户环境里可能注入的“表格文字白色”主题扩展。 */
.run-history-table {
  width: 100%;
  overflow-x: auto;
  color: var(--ink);
  background: var(--sheet);
  border: 1px solid var(--line);
  border-radius: 2px;
}

.run-table {
  width: 100%;
  min-width: 900px;
  border-collapse: separate;
  border-spacing: 0;
  table-layout: fixed;
  color: var(--ink);
  background: var(--sheet);
  font-size: 14px;
}

.run-table th {
  color: var(--ink-2) !important;
  background: var(--sheet-2) !important;
  font-weight: 500;
  text-align: left;
}

.run-table td {
  color: var(--ink) !important;
  background: var(--sheet) !important;
  text-align: left;
}

.run-table th,
.run-table td {
  padding: 10px 12px;
  border-bottom: 1px solid var(--line);
  vertical-align: middle;
  line-height: 1.5;
}

.run-table tbody tr:last-child td {
  border-bottom: none;
}

.run-table tbody tr:hover td {
  background: var(--row-hover) !important;
}

.col-attempt {
  width: 70px;
}

.col-status {
  width: 80px;
}

.col-time {
  width: 150px;
}

.col-duration {
  width: 90px;
}

.col-count {
  width: 90px;
}

.col-gpu {
  width: 120px;
}

.col-error {
  width: 150px;
}

.run-time {
  white-space: nowrap;
}

.run-gpu {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.run-error {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.run-empty {
  text-align: center !important;
  padding: 28px 12px !important;
}

.run-history-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 32px 0;
  color: var(--ink-2);
}
</style>
