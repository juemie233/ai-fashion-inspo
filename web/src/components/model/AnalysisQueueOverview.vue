<script setup lang="ts">
/** AI 分析队列总览：进度条、分析任务列表（含暂停/进行中/排队）、活动分析与排队素材。 */

import { computed, ref } from 'vue'
import { Modal } from '@arco-design/web-vue'
import { getFileUrl } from '@/api/inspirations'
import StatusTag from '@/components/common/StatusTag.vue'
import { MAX_ANALYZE_LIMIT } from '@/constants/analysis'
import { isPausedSettling } from '@/utils/taskPresentation'
import type { QueueStats, TaskInfo, QueueItem } from '@/types/analysis'

const props = defineProps<{
  queueStats: QueueStats
  batchAnalyzing: boolean
  /** 分析任务（batch/multi，仅 pending/running/paused 未完成任务——已完成的不再展示），按 id 倒序 */
  analysisTasks: TaskInfo[]
  activeAnalyses: Record<string, string>
  pendingQueue: QueueItem[]
  queuePaused: boolean
  /** 行级操作在途的任务 id（防双击 loading/禁用），由 AnalysisPanel 从 useAnalysisQueue 传入 */
  pendingTaskIds?: number[]
}>()

const emit = defineEmits<{
  (e: 'analyzeAll'): void
  /** 按指定数量分析：只提交前 N 个未分析素材 */
  (e: 'analyzeCount', count: number): void
  (e: 'pauseTask', task: TaskInfo): void
  (e: 'resumeTask', task: TaskInfo): void
  (e: 'cancelTask', task: TaskInfo): void
  (e: 'togglePause'): void
  (e: 'cancelQueueItem', inspirationId: string): void
}>()

/** 自定义分析数量（默认为一批较小的量，便于分批打标而不必一次跑完全库） */
const DEFAULT_ANALYZE_COUNT = 50
const analyzeCount = ref(DEFAULT_ANALYZE_COUNT)

/** 已成功数 = 总素材 - 未分析（queueStats.analyzed 是「有过日志」的尝试数，含失败，不能当成功） */
const successCount = computed(() =>
  Math.max(0, props.queueStats.total - props.queueStats.unanalyzed),
)

/** 输入框请求数量（清空/非法值按 1 兜底，避免 NaN 提交） */
const requestedCount = computed(() => {
  const value = Number(analyzeCount.value)
  return Number.isFinite(value) && value > 0 ? Math.floor(value) : 1
})

/** 实际提交数量：夹在 1 ~ min(当前未分析数, 单次上限 5000) 之间，避免文案与实际提交不一致 */
const analyzeLimit = computed(() =>
  Math.max(1, Math.min(requestedCount.value, props.queueStats.unanalyzed, MAX_ANALYZE_LIMIT)),
)

/** 「分析 N 个」按钮文案（无可分析素材时不谎报数量） */
const analyzeButtonLabel = computed(() =>
  props.queueStats.unanalyzed === 0 ? '无可分析素材' : `分析 ${analyzeLimit.value} 个`,
)

/** 单次上限提示：未分析数超上限，或用户输入超上限被夹取时明确告知 */
const analyzeHint = computed(() => {
  if (props.queueStats.unanalyzed > MAX_ANALYZE_LIMIT) {
    return `单次最多分析 ${MAX_ANALYZE_LIMIT} 个（当前未分析 ${props.queueStats.unanalyzed} 个，可分批进行）`
  }
  if (requestedCount.value > MAX_ANALYZE_LIMIT) {
    return `单次最多分析 ${MAX_ANALYZE_LIMIT} 个，已按 ${analyzeLimit.value} 个提交`
  }
  return ''
})

/** 行级操作在途判据（防双击） */
function isRowBusy(taskId: number): boolean {
  return props.pendingTaskIds?.includes(taskId) ?? false
}

/** 暂停且执行器仍在收尾：恢复会 409，按钮禁用并显示收尾文案 */
function isSettling(task: TaskInfo): boolean {
  return isPausedSettling(task.status, task.claimed_by)
}

/**
 * 显式批量分析（分析全部 / 分析 N 个）确认：后端默认会物理删除模型判定「无穿搭内容」的图片
 * （不进垃圾桶、不可恢复）。组合分析不删图，因此只对这两个普通批量入口加确认。
 */
function confirmBatchAnalyze(run: () => void) {
  Modal.confirm({
    title: '确认开始批量分析',
    content:
      '模型判定「无穿搭内容」的图片会被永久删除：不进入垃圾桶，且不可恢复。组合分析不会删除图片。确认继续批量分析吗？',
    okText: '确认分析',
    cancelText: '取消',
    onOk: () => run(),
  })
}

function onAnalyzeAll() {
  confirmBatchAnalyze(() => emit('analyzeAll'))
}

function onAnalyzeCount() {
  confirmBatchAnalyze(() => emit('analyzeCount', analyzeLimit.value))
}

/** 判断文件路径是否为视频（缩略图缺失时禁止把 mp4 当 <img> 加载） */
function isVideoFile(path: string | null): boolean {
  return !!path && /\.(mp4|webm|mov|m4v)$/i.test(path)
}

/** 任务类型中文 */
function taskTypeLabel(type: string): string {
  return type === 'multi_analyze' ? '组合分析' : '批量分析'
}
</script>

<template>
  <div>
    <!-- 进度条 + 操作（窄屏下允许换行，避免数量输入框把进度条挤成一条缝） -->
    <div
      style="display: flex; align-items: center; gap: 16px; margin-bottom: 20px; flex-wrap: wrap"
    >
      <div v-if="queueStats.total > 0" class="queue-progress">
        <a-progress
          type="line"
          :percent="Math.round((successCount / queueStats.total) * 100) / 100"
          :stroke-width="24"
        />
        <div class="queue-progress-text">
          已成功 {{ successCount }} / {{ queueStats.total }} · 未分析 {{ queueStats.unanalyzed }} ·
          失败 {{ queueStats.failed }}
        </div>
      </div>

      <a-button
        type="primary"
        @click="onAnalyzeAll"
        :loading="batchAnalyzing"
        :disabled="queueStats.unanalyzed === 0"
      >
        {{ queueStats.unanalyzed > 0 ? `分析全部未分析 (${queueStats.unanalyzed})` : '全部已分析' }}
      </a-button>

      <!-- 指定数量分析：输入任意 N（上限为当前未分析数），分批打标不必一次跑完全库 -->
      <div class="analyze-count">
        <span class="analyze-count-label">分析数量</span>
        <a-input-number
          v-model="analyzeCount"
          :min="1"
          :max="Math.min(Math.max(queueStats.unanalyzed, 1), MAX_ANALYZE_LIMIT)"
          :step="10"
          :disabled="queueStats.unanalyzed === 0"
          size="small"
          style="width: 110px"
        />
        <a-button
          type="outline"
          :loading="batchAnalyzing"
          :disabled="queueStats.unanalyzed === 0"
          @click="onAnalyzeCount"
        >
          {{ analyzeButtonLabel }}
        </a-button>
      </div>
      <span v-if="analyzeHint" class="analyze-hint">{{ analyzeHint }}</span>
    </div>

    <!-- 分析任务列表（仅暂停/进行中/排队中；已完成任务自动移除，不再展示） -->
    <a-card v-if="analysisTasks.length > 0" size="small" style="margin-bottom: 16px">
      <template #title>
        <span>分析任务（{{ analysisTasks.length }}）</span>
        <span style="font-size: 12px; color: var(--ink-3); margin-left: 8px"
          >仅显示未完成任务；已完成的批量分析不会出现在这里</span
        >
      </template>

      <div v-for="task in analysisTasks" :key="task.id" class="task-row">
        <div class="task-head">
          <span class="task-title">
            {{ taskTypeLabel(task.type) }} #{{ task.id }}
            <StatusTag :status="task.status" style="margin-left: 6px" />
          </span>
          <span class="task-meta">
            {{ task.done }} / {{ task.total }} 已完成
            <template v-if="task.retry_count > 0"> · 已重试 {{ task.retry_count }} 次</template>
          </span>
        </div>

        <!-- 运行中：进度条；pending（含等待自动重试）：提示；paused：显示已保存进度 -->
        <!-- 注意：后端 task.progress 为 0~100 整数，arco a-progress 的 percent 是 0~1 比例，需 /100 -->
        <a-progress
          v-if="task.status === 'running'"
          type="line"
          :percent="task.progress / 100"
          :stroke-width="14"
          size="small"
        />
        <div
          v-else-if="task.status === 'pending' && task.next_retry_at"
          style="font-size: 12px; color: var(--amber)"
        >
          等待自动重试中...
        </div>
        <div v-else-if="task.status === 'paused'" style="font-size: 12px; color: var(--ink-2)">
          <template v-if="isSettling(task)">
            ⏸ 暂停收尾中…（执行器正在当前批次边界收尾，完成后自动变为已暂停）
          </template>
          <template v-else>
            ⏸ 已暂停于 {{ task.progress }}%（{{ task.done }}/{{ task.total }}），恢复后从断点续算
          </template>
        </div>

        <div v-if="task.error" class="task-error">{{ task.error }}</div>

        <div class="task-actions">
          <a-button
            v-if="
              task.status === 'pending' || task.status === 'running' || task.status === 'paused'
            "
            size="mini"
            type="outline"
            status="danger"
            :loading="isRowBusy(task.id)"
            :disabled="isRowBusy(task.id)"
            @click="emit('cancelTask', task)"
          >
            取消
          </a-button>
          <a-button
            v-if="task.status === 'running'"
            size="mini"
            type="outline"
            status="warning"
            :loading="isRowBusy(task.id)"
            :disabled="isRowBusy(task.id)"
            @click="emit('pauseTask', task)"
          >
            ⏸ 暂停
          </a-button>
          <a-button
            v-if="task.status === 'paused'"
            size="mini"
            type="outline"
            status="success"
            :loading="isRowBusy(task.id)"
            :disabled="isSettling(task) || isRowBusy(task.id)"
            @click="emit('resumeTask', task)"
          >
            ▶ 恢复
          </a-button>
        </div>
      </div>
    </a-card>

    <!-- 正在分析提示 + 暂停/恢复 -->
    <div
      style="display: flex; align-items: center; gap: 12px; margin-bottom: 16px; flex-wrap: wrap"
    >
      <a-alert
        v-if="Object.keys(activeAnalyses).length > 0"
        type="info"
        style="flex: 1; min-width: 300px"
        closable
      >
        <template #title>正在分析 {{ Object.keys(activeAnalyses).length }} 个素材...</template>
        <div
          v-for="(status, id) in activeAnalyses"
          :key="id"
          style="font-size: 12px; color: var(--ink-2)"
        >
          素材 {{ id.slice(0, 8) }}... — {{ status }}
        </div>
      </a-alert>
      <a-button
        v-if="Object.keys(activeAnalyses).length > 0 || pendingQueue.length > 0"
        :type="queuePaused ? 'primary' : 'secondary'"
        :status="queuePaused ? 'success' : 'warning'"
        size="small"
        @click="emit('togglePause')"
      >
        {{ queuePaused ? '▶ 恢复队列' : '⏸ 暂停队列' }}
      </a-button>
    </div>

    <!-- 排队中素材缩略图 -->
    <div v-if="pendingQueue.length > 0" class="pending-queue">
      <div style="font-size: 13px; font-weight: 600; margin-bottom: 8px">
        排队中 ({{ pendingQueue.length }})
        <span v-if="queuePaused" style="color: var(--amber); font-size: 12px"> — 已暂停</span>
      </div>
      <div class="pending-grid">
        <div v-for="item in pendingQueue" :key="item.inspiration_id" class="pending-card">
          <img
            v-if="item.thumbnail_path"
            :src="getFileUrl(item.thumbnail_path)"
            style="width: 80px; height: 120px; object-fit: cover; border-radius: var(--radius-sm)"
          />
          <!-- 视频素材：file_path 是 mp4，不能当 <img> 加载（必破图），显示占位符 -->
          <div
            v-else-if="isVideoFile(item.file_path)"
            title="视频素材（缩略图生成中或缺失）"
            class="video-placeholder"
          ></div>
          <img
            v-else-if="item.file_path"
            :src="getFileUrl(item.file_path)"
            style="width: 80px; height: 120px; object-fit: cover; border-radius: var(--radius-sm)"
          />
          <div style="font-size: 10px; color: var(--ink-3); text-align: center; margin-top: 2px">
            {{ item.inspiration_id.slice(0, 6) }}...
          </div>
          <div style="font-size: 10px; color: var(--ink-2); text-align: center">
            {{ item.status }}
          </div>
          <a-button
            v-if="item.status === '排队中'"
            size="mini"
            type="outline"
            status="danger"
            style="margin-top: 2px; font-size: 10px"
            @click="emit('cancelQueueItem', item.inspiration_id)"
          >
            取消
          </a-button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 指定数量分析：数量输入框 + 「分析 N 个」按钮 */
.analyze-count {
  display: flex;
  align-items: center;
  gap: 8px;
}
.analyze-count-label {
  font-size: 13px;
  color: var(--ink-2);
  white-space: nowrap;
}
.analyze-hint {
  font-size: 12px;
  color: var(--amber);
  white-space: normal;
}

/* 进度条 + 成功/未分析/失败统计 */
.queue-progress {
  flex: 1;
  min-width: 240px;
}
.queue-progress-text {
  margin-top: 4px;
  font-size: 12px;
  color: var(--ink-2);
}

.task-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 0;
  border-bottom: 1px dashed var(--line);
}
.task-row:last-child {
  border-bottom: none;
}
.task-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.task-title {
  font-size: 13px;
  font-weight: 500;
}
.task-meta {
  font-size: 12px;
  color: var(--ink-3);
}
.task-error {
  font-size: 12px;
  color: var(--seal);
}
.task-actions {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
}

/* 排队素材 */
.pending-queue {
  margin-bottom: 16px;
}
.pending-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.pending-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 4px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
}

.video-placeholder {
  width: 80px;
  height: 120px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--radius-sm);
  background: var(--sheet-2);
  color: var(--ink-3);
  font-size: 24px;
}
</style>
