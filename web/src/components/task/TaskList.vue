<script setup lang="ts">
/** 任务列表：统一展示任务队列与采集任务。 */

import { h, onMounted, ref } from 'vue'
import {
  Tag,
  Progress,
  Spin,
  Button,
  Popconfirm,
  TypographyText,
  type TableColumnData,
} from '@arco-design/web-vue'
import StatusTag from '@/components/common/StatusTag.vue'
import TaskRunHistoryModal from '@/components/task/TaskRunHistoryModal.vue'
import { isTaskTerminalStatus, type UnifiedTask } from '@/types/task'
import { TASK_TYPE_ICONS, taskTypeTagColor, predictEta } from '@/utils/taskLabel'
import { formatDate, renderTimeCell } from '@/utils/format'
import { cancelTaskConfirmText, isPausedSettling, taskRowActions } from '@/utils/taskPresentation'
import { fetchModelStats, overallAvgMs } from '@/api/aiModelStats'

/** 批量 AI 分析的「平均耗时（毫秒）」：取自 AI 模型管理的统计（全部模型汇总）。
 *  拿不到就留 null，`predictEta` 会回退到按实测速率外推。 */
const modelAvgMs = ref<number | null>(null)
onMounted(async () => {
  try {
    modelAvgMs.value = overallAvgMs(await fetchModelStats())
  } catch {
    modelAvgMs.value = null
  }
})

/** 运行记录弹窗（P1-4）：队列任务在 worker 里有 task_run_logs 台账，可看每次执行 */
const historyVisible = ref(false)
const historyTask = ref<UnifiedTask | null>(null)
function openRunHistory(task: UnifiedTask) {
  historyTask.value = task
  historyVisible.value = true
}

const props = defineProps<{
  tasks: UnifiedTask[]
  loading: boolean
  /** 该行是否可点开「查看结果」（按域决定：目前只有 f2 一键获取的批次结果可浏览）；
   *  不传则「操作」列不出现该按钮 */
  canViewResults?: (t: UnifiedTask) => boolean
  /** 该行是否可点开「对比/推荐」（组合分析结果对比：仅 queue 的 multi_analyze 终态，
   *  由调用方判定；不传则不出现该按钮，与「查看结果」互不冲突） */
  canCompareAnalysis?: (t: UnifiedTask) => boolean
}>()
const emit = defineEmits<{
  cancel: [t: UnifiedTask]
  delete: [t: UnifiedTask]
  pause: [t: UnifiedTask]
  resume: [t: UnifiedTask]
  results: [t: UnifiedTask]
  'compare-analysis': [t: UnifiedTask]
}>()

/** 进度列：队列任务显示百分比进度条，采集任务运行中显示加载态 */
function renderProgress(row: UnifiedTask) {
  if (row.progress >= 0) {
    return h(Progress, {
      type: 'line',
      percent: row.progress / 100,
      strokeWidth: 8,
      style: 'width:140px',
    })
  }
  if (row.status === 'running') {
    return h('div', { style: 'display:flex;align-items:center;gap:6px' }, [
      h(Spin, { size: 14 }),
      h(TypographyText, { type: 'secondary' }, { default: () => '运行中' }),
    ])
  }
  return h(TypographyText, { type: 'secondary' }, { default: () => '—' })
}

/** 完成数 / 总数列 */
function renderCount(row: UnifiedTask) {
  // 明确展示「完成数 / 总数」：即使总数为 0（如「我的喜欢」未采到作品）也写 0 / 0，
  // 不再用「—」让用户以为这一列没数据；旧任务 total 为 0 但有 done 时按 done 兜底。
  let text: string
  if (row.total > 0) text = `${row.done} / ${row.total}`
  else if (row.done > 0) text = `${row.done} / ${row.done}`
  else text = isTaskTerminalStatus(row.status) ? '0 / 0' : '—'
  return h(TypographyText, { type: 'secondary' }, { default: () => text })
}

const columns: TableColumnData[] = [
  {
    title: '任务ID',
    dataIndex: 'id',
    width: 80,
    render: ({ record }) => {
      const row = record as UnifiedTask
      return h(TypographyText, { type: 'secondary' }, { default: () => String(row.id) })
    },
  },
  {
    title: '任务',
    dataIndex: 'title',
    render: ({ record }) => {
      const row = record as UnifiedTask
      // 类型标签：中文名 + 区分图标（未知类型回退为无图标纯文本）
      const typeIcon = TASK_TYPE_ICONS[row.type]
      return h('div', { style: 'line-height:1.4' }, [
        h(
          Tag,
          { size: 'small', color: taskTypeTagColor(row.type) },
          {
            default: () =>
              h('span', { style: 'display:inline-flex;align-items:center;gap:4px' }, [
                typeIcon ? h(typeIcon, { size: 14 }) : null,
                row.title,
              ]),
          },
        ),
        row.detail
          ? h(
              TypographyText,
              { type: 'secondary', style: 'font-size:12px;display:block;margin-top:6px' },
              { default: () => row.detail },
            )
          : null,
      ])
    },
  },
  {
    title: '状态',
    dataIndex: 'status',
    width: 108,
    render: ({ record }) => {
      const row = record as UnifiedTask
      const settling = isPausedSettling(row.status, row.claimed_by)
      return h(
        'div',
        { style: 'display:flex;flex-direction:column;gap:4px;align-items:flex-start' },
        [
          h(StatusTag, { status: row.status }),
          settling
            ? h(
                TypographyText,
                { type: 'secondary', style: 'font-size:12px;white-space:nowrap' },
                { default: () => '暂停收尾中…' },
              )
            : null,
        ],
      )
    },
  },
  {
    title: '进度',
    dataIndex: 'progress',
    width: 160,
    render: ({ record }) => renderProgress(record as UnifiedTask),
  },
  {
    title: '完成',
    dataIndex: 'count',
    width: 100,
    render: ({ record }) => renderCount(record as UnifiedTask),
  },
  {
    title: '预计剩余',
    dataIndex: 'eta',
    width: 110,
    render: ({ record }) => {
      const row = record as UnifiedTask
      const eta = predictEta(row, modelAvgMs.value)
      return eta
        ? h(TypographyText, { type: 'secondary' }, { default: () => eta })
        : h(TypographyText, { type: 'secondary' }, { default: () => '—' })
    },
  },
  {
    title: '创建时间',
    dataIndex: 'created_at',
    width: 170,
    render: ({ record }) => {
      const row = record as UnifiedTask
      // 用 renderTimeCell 保证单行；secondary 灰色等价 TypographyText type="secondary"
      return renderTimeCell(formatDate(row.created_at), { style: 'color: var(--color-text-2)' })
    },
  },
  {
    title: '操作',
    dataIndex: 'actions',
    width: 280,
    render: ({ record }) => {
      const row = record as UnifiedTask
      // 按钮矩阵的唯一判据（与后端接收矩阵同口径、可单测；见 taskRowActions 注释）
      const actions = taskRowActions(row.status, row.type, row.source)
      // 暂停且执行器仍在收尾：恢复/删除会被后端 409 拒绝，禁用并提示稍候
      const settling = isPausedSettling(row.status, row.claimed_by)
      return h('div', { style: 'display:flex;gap:8px;flex-wrap:wrap' }, [
        row.source === 'queue'
          ? h(
              Button,
              { size: 'small', type: 'text', onClick: () => openRunHistory(row) },
              { default: () => '运行记录' },
            )
          : null,
        // 结果浏览入口（按域开关，如 f2 一键获取的批次结果）：由调用方决定哪些行可点开
        props.canViewResults?.(row)
          ? h(
              Button,
              {
                size: 'small',
                type: 'outline',
                onClick: () => emit('results', row),
              },
              { default: () => '查看结果' },
            )
          : null,
        // 组合分析结果对比入口（仅终态 multi_analyze 由调用方允许）：
        // 与 f2「查看结果」并存，点击后由任务管理页打开对比/推荐弹窗
        props.canCompareAnalysis?.(row)
          ? h(
              Button,
              {
                size: 'small',
                type: 'outline',
                onClick: () => emit('compare-analysis', row),
              },
              { default: () => '对比/推荐' },
            )
          : null,
        // 运行中 + 可暂停类型 → 暂停
        actions.canPause
          ? h(
              Button,
              {
                size: 'small',
                type: 'outline',
                status: 'warning',
                onClick: () => emit('pause', row),
              },
              { default: () => '暂停' },
            )
          : null,
        // 已暂停 + 可暂停类型 → 恢复
        actions.canResume
          ? h(
              Button,
              {
                size: 'small',
                type: 'outline',
                status: 'success',
                disabled: settling,
                title: settling ? '任务正在暂停收尾，请稍候再恢复' : undefined,
                onClick: () => emit('resume', row),
              },
              { default: () => '恢复' },
            )
          : null,
        // 可取消（运行中按可取消白名单、已暂停按可暂停白名单）：后端标记 cancelled，
        // 执行器在下一个检查点感知后自行停止；产物（已下载文件、已入库素材、已写入的
        // 向量/标签/审核结果）全部保留，重跑幂等跳过
        actions.canCancel
          ? h(
              Popconfirm,
              {
                // apply_analysis 应用/回滚取消语义不同（快照回滚 / 已恢复状态保留），其余类型保持原文案
                content: cancelTaskConfirmText(row),
                onOk: () => emit('cancel', row),
              },
              {
                default: () =>
                  h(
                    Button,
                    { size: 'small', type: 'outline', status: 'danger' },
                    { default: () => '取消' },
                  ),
              },
            )
          : null,
        actions.canDelete
          ? h(
              Popconfirm,
              {
                // 队列任务 pending 取消 = 物理删除不可恢复；采集任务取消仅标记 cancelled
                content:
                  row.source === 'queue'
                    ? '该任务将被删除且不可恢复，确定删除？'
                    : '确定取消该采集任务？',
                onOk: () => emit('cancel', row),
              },
              {
                default: () =>
                  h(
                    Button,
                    {
                      size: 'small',
                      type: 'text',
                      status: row.source === 'queue' ? 'danger' : 'warning',
                    },
                    { default: () => (row.source === 'queue' ? '删除' : '取消') },
                  ),
              },
            )
          : null,
        row.source === 'scraper'
          ? h(
              Popconfirm,
              { content: '确定删除该采集任务？', onOk: () => emit('delete', row) },
              {
                default: () =>
                  h(
                    Button,
                    { size: 'small', type: 'text', status: 'danger' },
                    { default: () => '删除' },
                  ),
              },
            )
          : null,
        // 队列任务记录清理：终态（cancelled/success/failed）与已暂停（paused）可删；
        // 运行中任务仅当执行进程已停止（心跳超时，如停电/崩溃遗留的僵尸任务）可删——
        // 由后端以心跳判定裁决，正常执行中的任务会返回 400 拒绝
        row.source === 'queue' &&
        (row.status === 'running' ||
          row.status === 'cancelled' ||
          row.status === 'success' ||
          row.status === 'failed' ||
          row.status === 'paused')
          ? h(
              Popconfirm,
              {
                content:
                  row.status === 'running'
                    ? '任务处于运行中：仅当执行进程已停止（心跳超时）时可删除，正在执行的任务将被拒绝，确定删除？'
                    : row.status === 'paused'
                      ? '任务已暂停（不会再自动执行），确定删除该任务记录？'
                      : '确定删除该任务历史记录？',
                disabled: settling,
                onOk: () => emit('delete', row),
              },
              {
                default: () =>
                  h(
                    Button,
                    {
                      size: 'small',
                      type: 'text',
                      status: 'danger',
                      disabled: settling,
                      title: settling ? '任务正在暂停收尾，请稍候再删除' : undefined,
                    },
                    { default: () => '删除任务' },
                  ),
              },
            )
          : null,
      ])
    },
  },
]
</script>

<template>
  <a-table
    :columns="columns"
    :data="tasks"
    :loading="loading"
    :bordered="false"
    :pagination="false"
    aria-label="任务列表"
  />
  <task-run-history-modal v-model:visible="historyVisible" :task="historyTask" />
</template>
