<script setup lang="ts">
/** 服饰单品提取弹窗：创建/恢复提取任务 → 轮询进度 → 候选确认入库或丢弃。
 *
 * 交互参照出图候选区：候选默认全选，可逐项改名/改类目/改颜色；确认入库后
 * 候选复制进独立素材库（garment_items），丢弃则删候选目录与任务记录。
 */

import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import {
  confirmGarmentCandidates,
  discardGarmentExtractionJob,
  fetchGarmentExtractionJob,
  fetchLatestGarmentJob,
  startGarmentExtraction,
} from '@/api/garments'
import { getFileUrl } from '@/api/inspirations'
import { getApiErrorMessage } from '@/utils/apiError'
import { GARMENT_CATEGORY_OPTIONS, GARMENT_JOB_STATUS_LABELS } from '@/constants/garment'
import type { GarmentCategory, GarmentExtractionJob } from '@/types/garment'

const props = defineProps<{
  visible: boolean
  /** 目标素材 ID（图片；由素材详情页 / 博主详情页传入） */
  inspirationId: string | null
}>()

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'confirmed', count: number): void
}>()

const POLL_INTERVAL_MS = 2000
/** 轮询连续失败上限：达到后暂停自动轮询，界面给出错误 + 「重试查询」入口 */
const MAX_POLL_FAILURES = 4
const POLL_RETRY_MAX_DELAY_MS = 8000

const job = ref<GarmentExtractionJob | null>(null)
const starting = ref(false)
const error = ref('')
const confirming = ref(false)
const discarding = ref(false)
const selected = ref<Set<string>>(new Set())
/** 候选编辑值：filename → { name, category, color } */
const edits = reactive<Record<string, { name: string; category: GarmentCategory; color: string }>>(
  {},
)

let pollTimer: ReturnType<typeof setTimeout> | null = null
let pollSeq = 0
let pollFailures = 0
/** 已见过的候选文件名（新增候选自动勾选；已见候选保留用户的勾选/取消状态） */
const knownFiles = new Set<string>()

const statusLabel = computed(() =>
  job.value ? (GARMENT_JOB_STATUS_LABELS[job.value.status] ?? job.value.status) : '',
)
const isBusy = computed(
  () => starting.value || job.value?.status === 'pending' || job.value?.status === 'running',
)
const progressPercent = computed(() => {
  const j = job.value
  if (!j || !j.total_items) return 0
  return Math.min(100, Math.round((j.done_items / j.total_items) * 100))
})
const okCandidates = computed(() => (job.value?.candidates ?? []).filter((c) => c.status === 'ok'))
const failedCandidates = computed(() =>
  (job.value?.candidates ?? []).filter((c) => c.status !== 'ok'),
)
const selectableCandidates = computed(() => okCandidates.value.filter((c) => !c.confirmed))
const allSelected = computed(
  () =>
    selectableCandidates.value.length > 0 &&
    selectableCandidates.value.every((c) => selected.value.has(c.filename)),
)
const sourcePreviewUrl = computed(() => {
  const j = job.value
  const path = j?.source_thumbnail_path || j?.source_file_path
  return path ? getFileUrl(path) : ''
})

function stopPolling() {
  pollSeq += 1
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function resetState() {
  stopPolling()
  job.value = null
  error.value = ''
  starting.value = false
  confirming.value = false
  discarding.value = false
  selected.value = new Set()
  pollFailures = 0
  knownFiles.clear()
  for (const key of Object.keys(edits)) delete edits[key]
}

function syncSelection(current: GarmentExtractionJob) {
  const selectable = new Set<string>()
  const next = new Set(selected.value)
  for (const cand of current.candidates ?? []) {
    if (cand.status !== 'ok') continue
    if (!edits[cand.filename]) {
      edits[cand.filename] = {
        name: cand.name,
        category: (cand.category || 'other') as GarmentCategory,
        color: cand.color || '',
      }
    }
    if (cand.confirmed) {
      next.delete(cand.filename)
      continue
    }
    selectable.add(cand.filename)
    // 首次见到的新候选默认勾选；用户此前的取消勾选在后续轮询中保留
    if (!knownFiles.has(cand.filename)) {
      knownFiles.add(cand.filename)
      next.add(cand.filename)
    }
  }
  selected.value = new Set([...next].filter((name) => selectable.has(name)))
}

function applyJob(data: GarmentExtractionJob) {
  job.value = data
  syncSelection(data)
  if (data.status === 'pending' || data.status === 'running') schedulePoll(data.id)
}

function schedulePoll(jobId: number, delay = POLL_INTERVAL_MS) {
  stopPolling()
  const seq = pollSeq
  pollTimer = setTimeout(async () => {
    pollTimer = null
    if (seq !== pollSeq || !props.visible) return
    try {
      const data = await fetchGarmentExtractionJob(jobId)
      if (seq !== pollSeq || !props.visible) return
      pollFailures = 0
      error.value = ''
      applyJob(data)
    } catch (e) {
      if (seq !== pollSeq || !props.visible) return
      pollFailures += 1
      const base = getApiErrorMessage(e, '查询提取任务状态失败')
      if (pollFailures < MAX_POLL_FAILURES) {
        error.value = `${base}，正在重试…`
        schedulePoll(
          jobId,
          Math.min(POLL_INTERVAL_MS * (pollFailures + 1), POLL_RETRY_MAX_DELAY_MS),
        )
      } else {
        error.value = `${base}（已暂停自动刷新，可点「重试查询」恢复）`
      }
    }
  }, delay)
}

/** 手动重试查询当前任务（轮询暂停/错误态恢复） */
async function refreshCurrentJob() {
  const current = job.value
  if (!current) {
    if (props.inspirationId) await openFor(props.inspirationId)
    return
  }
  const seq = pollSeq
  error.value = ''
  pollFailures = 0
  try {
    const data = await fetchGarmentExtractionJob(current.id)
    if (seq !== pollSeq || !props.visible) return
    applyJob(data)
  } catch (e) {
    if (seq !== pollSeq || !props.visible) return
    error.value = getApiErrorMessage(e, '查询提取任务状态失败')
  }
}

async function startNewJob(inspirationId: string) {
  const seq = pollSeq
  starting.value = true
  error.value = ''
  try {
    const created = await startGarmentExtraction({ inspiration_id: inspirationId })
    if (seq !== pollSeq || !props.visible) return
    const data = await fetchGarmentExtractionJob(created.job_id)
    if (seq !== pollSeq || !props.visible) return
    applyJob(data)
  } catch (e) {
    if (seq !== pollSeq || !props.visible) return
    // 并发窗口内另一入口已创建任务（409）：回退尝试接回进行中任务
    if ((e as { response?: { status?: number } } | undefined)?.response?.status === 409) {
      try {
        const latest = await fetchLatestGarmentJob(inspirationId)
        if (seq !== pollSeq || !props.visible) return
        if (latest) {
          applyJob(latest)
          return
        }
      } catch {
        /* 回退失败则展示原始 409 文案 */
      }
    }
    error.value = getApiErrorMessage(e, '创建提取任务失败，请稍后重试')
  } finally {
    if (seq === pollSeq) starting.value = false
  }
}

async function openFor(inspirationId: string) {
  resetState()
  const seq = pollSeq
  try {
    // 优先接回进行中的任务（弹窗关闭后任务仍在后台跑）
    const latest = await fetchLatestGarmentJob(inspirationId)
    if (seq !== pollSeq || !props.visible) return
    if (latest) {
      applyJob(latest)
      return
    }
  } catch {
    /* 查询进行中任务失败不阻塞新任务创建 */
  }
  if (seq !== pollSeq || !props.visible) return
  await startNewJob(inspirationId)
}

function retryOpen() {
  if (props.inspirationId) void openFor(props.inspirationId)
}

function close() {
  stopPolling()
  emit('update:visible', false)
}

function toggleSelect(filename: string) {
  const next = new Set(selected.value)
  if (next.has(filename)) next.delete(filename)
  else next.add(filename)
  selected.value = next
}

function toggleAll() {
  selected.value = allSelected.value
    ? new Set()
    : new Set(selectableCandidates.value.map((c) => c.filename))
}

async function confirmSelected() {
  const current = job.value
  if (!current || confirming.value) return
  const filenames = [...selected.value]
  if (filenames.length === 0) {
    Message.warning('请先勾选要入库的候选单品')
    return
  }
  confirming.value = true
  try {
    const res = await confirmGarmentCandidates(
      current.id,
      filenames.map((filename) => {
        const edit = edits[filename]
        return {
          filename,
          name: edit?.name?.trim() || undefined,
          category: edit?.category,
          color: edit?.color ?? '',
        }
      }),
    )
    Message.success(res.message || `已入库 ${res.count} 件单品`)
    emit('confirmed', res.count)
    close()
  } catch (e) {
    Message.error(getApiErrorMessage(e, '确认入库失败'))
  } finally {
    confirming.value = false
  }
}

function discardCurrent() {
  const current = job.value
  if (!current || discarding.value) return
  Modal.confirm({
    title: '丢弃本次候选？',
    content: '丢弃后候选图与任务记录会被删除（已入库的单品不受影响），此操作不可恢复。',
    okText: '确认丢弃',
    cancelText: '取消',
    okButtonProps: { status: 'danger' },
    onOk: async () => {
      discarding.value = true
      try {
        await discardGarmentExtractionJob(current.id)
        Message.success('已丢弃候选')
        close()
      } catch (e) {
        Message.error(getApiErrorMessage(e, '丢弃失败'))
      } finally {
        discarding.value = false
      }
    },
  })
}

watch(
  () => [props.visible, props.inspirationId] as const,
  ([visible, inspirationId], old) => {
    const wasVisible = old?.[0] ?? false
    const prevId = old?.[1] ?? null
    if (visible && inspirationId && (!wasVisible || inspirationId !== prevId)) {
      void openFor(inspirationId)
    } else if (!visible && wasVisible) {
      stopPolling()
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopPolling)
</script>

<template>
  <a-modal
    :visible="visible"
    :width="960"
    :footer="false"
    :mask-closable="!isBusy"
    title="提取服饰单品"
    unmount-on-close
    @cancel="close"
  >
    <div class="garment-extract-dialog">
      <a-alert v-if="error && !job" type="error" :title="error">
        <div style="margin-top: 8px">
          <a-button size="small" type="primary" :loading="starting" @click="retryOpen">
            重试
          </a-button>
        </div>
      </a-alert>

      <template v-else>
        <!-- 顶部：来源素材 + 状态 -->
        <div class="extract-head">
          <div v-if="sourcePreviewUrl" class="source-thumb">
            <img :src="sourcePreviewUrl" alt="来源素材预览" />
          </div>
          <div class="extract-status">
            <div class="status-line">
              <span>状态：</span>
              <a-tag
                v-if="job"
                :color="
                  job.status === 'done' ? 'green' : job.status === 'failed' ? 'red' : 'arcoblue'
                "
              >
                {{ statusLabel }}
              </a-tag>
              <a-spin v-else-if="starting" :size="16" />
              <span v-if="job && job.source_blogger_name" class="blogger-name">
                来源博主：{{ job.source_blogger_name }}
              </span>
            </div>
            <div v-if="isBusy && job" class="status-progress">
              <a-progress :percent="progressPercent / 100" size="small" />
              <span class="progress-text">
                已处理 {{ job.done_items }} / {{ job.total_items }} 件（每件约 30
                秒，请保持页面打开）
              </span>
            </div>
            <div v-else-if="starting" class="status-progress">
              <a-spin :size="16" />
              <span class="progress-text">正在创建提取任务…</span>
            </div>
            <div v-if="job?.error" class="status-error">{{ job.error }}</div>
            <div v-if="error && job" class="status-error">
              {{ error }}
              <a-link @click="refreshCurrentJob">重试查询</a-link>
            </div>
          </div>
        </div>

        <!-- 已完成：候选区 -->
        <template v-if="job && job.status === 'done'">
          <div class="candidate-toolbar">
            <a-checkbox
              :model-value="allSelected"
              :disabled="selectableCandidates.length === 0"
              @change="toggleAll"
            >
              全选可入库候选（{{ selectableCandidates.length }}）
            </a-checkbox>
            <span class="tip">确认入库后进入独立「服饰鞋履」素材库；未勾选的候选将随任务丢弃</span>
          </div>
          <a-empty v-if="okCandidates.length === 0" description="本次没有生成成功的单品候选" />
          <div v-else class="candidate-grid">
            <div
              v-for="cand in okCandidates"
              :key="cand.filename"
              class="candidate-card"
              :class="{ confirmed: cand.confirmed }"
            >
              <div class="candidate-image">
                <img :src="cand.thumb_url || cand.url" :alt="cand.name" />
                <a-tag v-if="cand.confirmed" color="green" class="confirmed-tag">已入库</a-tag>
              </div>
              <div class="candidate-fields">
                <a-checkbox
                  v-if="!cand.confirmed"
                  :model-value="selected.has(cand.filename)"
                  class="select-box"
                  @change="toggleSelect(cand.filename)"
                >
                  入库
                </a-checkbox>
                <span v-else class="select-box muted">已入库 #{{ cand.garment_id }}</span>
                <a-input
                  v-model="edits[cand.filename].name"
                  size="small"
                  placeholder="单品名称"
                  :disabled="cand.confirmed"
                />
                <div class="field-row">
                  <a-select
                    v-model="edits[cand.filename].category"
                    size="small"
                    :options="GARMENT_CATEGORY_OPTIONS"
                    :disabled="cand.confirmed"
                  />
                  <a-input
                    v-model="edits[cand.filename].color"
                    size="small"
                    placeholder="颜色"
                    :disabled="cand.confirmed"
                  />
                </div>
                <div v-if="cand.features.length" class="features">
                  {{ cand.features.join(' / ') }}
                </div>
              </div>
            </div>
          </div>
          <div v-if="failedCandidates.length" class="failed-list">
            <div class="failed-title">生成失败的单品（{{ failedCandidates.length }}）</div>
            <div v-for="cand in failedCandidates" :key="cand.filename" class="failed-row">
              {{ cand.name }}：{{ cand.error || '生成失败' }}
            </div>
          </div>
        </template>

        <!-- 失败/取消态 -->
        <a-alert
          v-else-if="job && job.status === 'failed'"
          type="error"
          :title="job.error || '单品提取失败'"
          style="margin-top: 12px"
        />
        <a-alert
          v-else-if="job && job.status === 'cancelled'"
          type="warning"
          title="提取任务已取消"
          style="margin-top: 12px"
        />

        <!-- 底部操作 -->
        <div class="dialog-footer">
          <a-button
            v-if="job && job.status !== 'done' && !isBusy"
            @click="discardCurrent"
            :loading="discarding"
          >
            丢弃
          </a-button>
          <span style="flex: 1" />
          <a-button @click="close">{{ isBusy ? '后台运行（关闭弹窗）' : '关闭' }}</a-button>
          <a-button
            v-if="job && job.status === 'done'"
            :loading="discarding"
            @click="discardCurrent"
          >
            丢弃候选
          </a-button>
          <a-button
            v-if="job && job.status === 'done'"
            type="primary"
            :loading="confirming"
            :disabled="selected.size === 0"
            @click="confirmSelected"
          >
            确认入库（{{ selected.size }}）
          </a-button>
        </div>
      </template>
    </div>
  </a-modal>
</template>

<style scoped>
.garment-extract-dialog {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.extract-head {
  display: flex;
  gap: 16px;
  align-items: flex-start;
}
.source-thumb img {
  width: 96px;
  height: 128px;
  object-fit: cover;
  border-radius: var(--radius-sm);
  border: 1px solid var(--sheet-2);
}
.extract-status {
  flex: 1;
  min-width: 0;
}
.status-line {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}
.blogger-name {
  color: var(--ink-3);
  font-size: 13px;
}
.status-progress {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
}
.progress-text {
  color: var(--ink-3);
  font-size: 12px;
  white-space: nowrap;
}
.status-error {
  margin-top: 8px;
  color: var(--red, #a6402f);
  font-size: 13px;
}
.candidate-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.candidate-toolbar .tip {
  color: var(--ink-3);
  font-size: 12px;
}
.candidate-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 12px;
  max-height: 54vh;
  overflow-y: auto;
  padding-right: 4px;
}
.candidate-card {
  border: 1px solid var(--sheet-2);
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--sheet-1);
  display: flex;
  flex-direction: column;
}
.candidate-card.confirmed {
  opacity: 0.75;
}
.candidate-image {
  position: relative;
  background: #fff;
  aspect-ratio: 1 / 1;
  display: flex;
  align-items: center;
  justify-content: center;
}
.candidate-image img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.confirmed-tag {
  position: absolute;
  top: 6px;
  right: 6px;
}
.candidate-fields {
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.select-box {
  font-size: 12px;
}
.select-box.muted {
  color: var(--ink-3);
}
.field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.features {
  color: var(--ink-3);
  font-size: 11px;
  line-height: 1.4;
  word-break: break-all;
}
.failed-list {
  border-top: 1px dashed var(--sheet-2);
  padding-top: 8px;
  font-size: 12px;
  color: var(--ink-3);
}
.failed-title {
  font-weight: 600;
  margin-bottom: 4px;
}
.dialog-footer {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
}
</style>
