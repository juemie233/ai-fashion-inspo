<script setup lang="ts">
/** 本地出图页：填参数 → 生成 → 候选区勾选 → 确认入库。
 *
 * 为什么两段式（生成 / 入库分开）：本项目一贯「宁缺毋滥、手动确认」——
 * 生成 4 张里通常只要 1~2 张，直接入库会让废图占库容、进统计、还进打标队列烧算力。
 *
 * 显存现实（实测）：16 GB 卡上 1024² 峰值已到 15.1 GiB，所以尺寸只给预设、张数上限 4，
 * 且生成时会与打标任务互斥（后端 GPU 互斥组），必要时排队等 Ollama 释放显存。
 */

import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { readCachedModelsMeta, useImageGen } from '@/composables/useImageGen'
import GenerateCandidatesPanel from '@/components/generate/GenerateCandidatesPanel.vue'
import GenerateHistoryTable from '@/components/generate/GenerateHistoryTable.vue'
import GenerateParamForm from '@/components/generate/GenerateParamForm.vue'
import GenerateCompareModal from '@/components/generate/GenerateCompareModal.vue'
import ReferenceGalleryModal from '@/components/generate/ReferenceGalleryModal.vue'
import GenerateRunCompareModal from '@/components/generate/GenerateRunCompareModal.vue'
import { fetchInspirations } from '@/api/inspirations'
import { useReferenceItems } from '@/composables/useReferenceItems'
import ImageLightbox from '@/components/inspiration/ImageLightbox.vue'
import { confirmImport, discardRun, exportRuns, type GenerationHistoryQuery } from '@/api/generate'
import { fetchPose, type PoseItem } from '@/api/poseGallery'
import { getApiErrorMessage } from '@/utils/apiError'

const route = useRoute()
const router = useRouter()
/** 删除某条生成记录（连同批次目录里的候选图）；已入库的素材不受影响 */
const deletingId = ref<number | null>(null)

async function removeRun(id: number, runIdsOverride?: number[]) {
  deletingId.value = id
  // 多姿态合并行：删除整组（逐批调用删除接口，底层批次仍各自独立）
  const row = history.value.find((item) => item.id === id)
  const runIds = runIdsOverride?.length ? runIdsOverride : row?.run_ids?.length ? row.run_ids : [id]
  try {
    let removedFiles = 0
    for (const runId of runIds) {
      const result = await discardRun(runId)
      removedFiles += result.removed_files ?? 0
    }
    Message.success(`已删除（清理 ${removedFiles} 个文件）`)
    // 删掉的正是当前打开的批次（含多姿态组里任一批次）：清空详情区，
    // 否则用户还能对已删除的批次点「确认入库」
    if (run.value && runIds.includes(run.value.id)) reset()
    if (historyVisible.value) await refreshHistory()
    else historyDirty.value = true
  } catch (e) {
    Message.error(getApiErrorMessage(e, '删除失败'))
  } finally {
    deletingId.value = null
  }
}

const {
  status,
  statusLoading,
  submitting,
  importing,
  run,
  candidates,
  selected,
  pornographic,
  active,
  stageText,
  lastSeed,
  reset,
  history,
  historyLoading,
  historyTotal,
  historyPage,
  historyPageSize,
  historyFilters,
  historyStats,
  historyKeepDays,
  loadHistoryStats,
  updateRunMeta,
  setHistoryPage,
  setHistoryFilters,
  loadStatus,
  submit,
  submitBatch,
  retryFailedBatches,
  lastBatchFailures,
  toggle,
  togglePornographic,
  selectAll,
  clearSelection,
  confirm,
  cancel,
  promptFrom,
  promptFromQwen4,
  discard,
  stopPoll,
  loadHistory,
  retry,
  regenerate,
} = useImageGen()

/** 只有本地 ComfyUI 出图提供色情标记；云端 Seedream 没有这个入口。 */
const isLocalGeneration = computed(() => {
  const hash = run.value?.workflow_hash || ''
  return !hash.startsWith('ark:')
})

// ── 候选图大图浏览 ──
/** 灯箱开关与起始索引：缩略图看不清面料/版型，点开可按 100% 看细节并左右翻整批 */
const lightboxVisible = ref(false)
const lightboxIndex = ref(0)
const candidateUrls = computed(() => candidates.value.map((c) => c.url))

function openLightbox(index: number): void {
  if (!candidates.value.length) return
  lightboxIndex.value = Math.max(0, Math.min(index, candidates.value.length - 1))
  lightboxVisible.value = true
}

/** 用户显式点击「重试失败批次」：只重发上次 submitBatch 失败的 payload */
async function onRetryFailedBatches(): Promise<void> {
  await retryFailedBatches()
}

/** 候选图 URL 由后端直接给出（/api/generate/...），不能再套素材库的 /api/files/ 前缀 */
function resolveCandidateUrl(path: string): string {
  return path
}

const ready = computed(() => status.value?.ready === true)

/** 当前批次档位是否支持 seed（云端 Seedream 无 seed，候选区文案改「重新生成」） */
const seedSupported = computed(() => {
  const key = run.value?.model_key
  if (!key) return true
  return status.value?.models_meta?.[key]?.supports_seed !== false
})

/** 档位目录缓存（上次探测成功的 MODEL_SPECS 快照）：探测要 4.4 秒，先用它把档位列出来 */
const cachedModelsMeta = readCachedModelsMeta()

// ── 生成历史：默认收起 ──
/** 是否展开历史（**默认隐藏**：出图页的主线是「填参数 → 生成 → 勾选入库」，历史只偶尔用） */
const historyVisible = ref(false)
/** 是否已加载过（懒加载：收起时不发请求，也不因轮询白拉） */
const historyLoaded = ref(false)
/** 收起期间发生过变更（批次完成 / 删除记录）→ 下次展开时补拉 */
const historyDirty = ref(false)

/** 拉历史（只在这两种时机调用：首次展开、变更后再展开） */
async function refreshHistory(): Promise<void> {
  await Promise.all([loadHistory(), loadHistoryStats(30)])
  historyLoaded.value = true
  historyDirty.value = false
}

function toggleHistory(): void {
  historyVisible.value = !historyVisible.value
  if (historyVisible.value && (!historyLoaded.value || historyDirty.value)) void refreshHistory()
}

/** 收起历史时重置筛选与页码：下次展开是「全部历史第 1 页」的可预期状态。
 *
 * 直接改 ref 而不调 setHistoryFilters/setHistoryPage：收起时不该再发请求；
 * 置 dirty 让下次展开统一补拉。
 */
function closeHistory(): void {
  historyVisible.value = false
  const f = historyFilters.value
  const hasQuery = Boolean(f.model_key || f.status || f.has_imported || f.q || f.since || f.until)
  if (hasQuery || historyPage.value > 1) {
    historyFilters.value = {}
    historyPage.value = 1
    historyDirty.value = true
  }
}

/** 当前批次本身变了（入库/丢弃）：历史行会跟着变，按可见性决定「现在刷」还是「下次刷」 */
function touchHistory(): void {
  if (historyVisible.value) void refreshHistory()
  else historyDirty.value = true
}

/** 参数面板实例：历史行的「带入表单」要调它的 applyRunPayload */
const paramForm = ref<InstanceType<typeof GenerateParamForm> | null>(null)

/** 收藏切换（收藏的批次不会被过期清理） */
async function onToggleFavorite(runIds: number[], favorite: boolean): Promise<void> {
  // 多姿态合并行：整组一起收藏/取消，避免只保住其中一个批次
  const results = await Promise.all(runIds.map((runId) => updateRunMeta(runId, { favorite })))
  if (results.every(Boolean)) {
    Message.success(
      favorite
        ? `已收藏 ${runIds.length} 个批次（图不会被自动清理）`
        : `已取消收藏 ${runIds.length} 个批次`,
    )
  }
}

/** 保存命名 / 备注（表格的标注弹窗回抛） */
async function onSaveHistoryMeta(
  runId: number,
  patch: { title?: string; note?: string; clear_title?: boolean; clear_note?: boolean },
): Promise<void> {
  const ok = await updateRunMeta(runId, patch)
  if (ok) {
    // 成功后才关弹窗：失败时保留用户输入（错误由 composable 弹 Message）
    historyTable.value?.closeMetaEditor()
    Message.success('标注已保存')
  } else {
    // 解除保存按钮 loading，保留弹窗让用户重试
    historyTable.value?.resetMetaSaving()
  }
}

/**
 * 把历史批次的参数带进左侧表单（**不直接生成**）。
 *
 * 与「同参重跑」互补：那个是一键复制跑一遍，这个是先带进来改 seed / 加参考图再跑。
 * 参数直接取列表行里的快照（`params_json` 里本来就含 prompt/negative/reference_ids）。
 */
async function onApplyHistoryToForm(runId: number): Promise<void> {
  const row = history.value.find((item) => item.id === runId)
  if (!row) {
    Message.warning('这条记录不在当前页：请刷新历史后重试')
    return
  }
  const params = (row.params ?? {}) as {
    reference_ids?: unknown
    pose_id?: unknown
  } & Record<string, unknown>
  const refIds = Array.isArray(params.reference_ids)
    ? params.reference_ids.map(String).filter(Boolean)
    : []
  // 姿势不丢：历史里带了 pose_id 就按 id 取回完整姿势（名称/缩略图/体系），
  // 取不到时清空并提示重选，避免「带入表单后姿势悄悄没了」。
  const poseId = typeof params.pose_id === 'string' ? params.pose_id : ''
  let pose: PoseItem | null = null
  if (poseId) {
    try {
      pose = await fetchPose(poseId)
    } catch {
      Message.warning('历史姿势已不可用，请重新选择')
    }
  }
  paramForm.value?.applyRunPayload({
    prompt: row.prompt,
    negative: row.negative,
    model_key: row.model_key,
    reference_ids: refIds,
    params,
    pose,
  })
}

/** 「已入库 N 张」→ 素材库只看这批入库的素材（B5 反查） */
function onOpenImported(runId: number): void {
  void router.push({ path: '/', query: { run_id: String(runId) } })
}

/** 导出当前筛选结果（C2）：CSV 带 BOM 可直接用 Excel 打开 */
async function onExportHistory(fmt: 'csv' | 'json'): Promise<void> {
  try {
    await exportRuns(fmt, historyFilters.value)
    Message.success(`已导出 ${fmt.toUpperCase()}（共 ${historyTotal.value} 条，最多 5000 条）`)
  } catch (e) {
    Message.error(getApiErrorMessage(e, '导出失败'))
  }
}

/** 两批对比（C1）：选中两行后弹窗并排看 */
const compareRunsVisible = ref(false)
const compareRuns = ref<[number, number] | null>(null)

function onCompareRuns(ids: [number, number]): void {
  compareRuns.value = ids
  compareRunsVisible.value = true
}

/** 按参考素材聚合（C4）：只看用过这张参考图的批次 */
function onFilterByReference(referenceId: string): void {
  void setHistoryFilters({ ...historyFilters.value, reference_id: referenceId })
  Message.info('已按参考素材筛选')
}

/** 历史表实例：从历史入库成功后要清掉那一行的勾选并让它重拉候选 */
const historyTable = ref<InstanceType<typeof GenerateHistoryTable> | null>(null)
/** 历史区入库中（展开行的按钮 loading） */
const historyImporting = ref(false)

/** 从历史页直接入库选中的候选（多姿态合并行可能一次跨多个底层批次） */
async function onImportFromHistory(
  rowId: number,
  groups: Array<{ run_id: number; filenames: string[] }>,
): Promise<void> {
  historyImporting.value = true
  try {
    let imported = 0
    let skipped = 0
    for (const group of groups) {
      const result = await confirmImport(group.run_id, group.filenames)
      imported += result.imported ?? 0
      skipped += result.skipped ?? 0
    }
    if (imported > 0) {
      Message.success(`已入库 ${imported} 张${skipped ? `（跳过 ${skipped} 张已存在）` : ''}`)
    } else {
      Message.info('选中的图都已入库过了（按内容哈希去重）')
    }
    historyTable.value?.resetPicked(rowId)
    historyTable.value?.closeImportDialog()
    await refreshHistory()
  } catch (e) {
    Message.error(getApiErrorMessage(e, '入库失败'))
  } finally {
    historyImporting.value = false
  }
}

/** 历史区筛选变化（工具栏回抛）：回到第 1 页重新拉 */
async function onHistoryFilters(next: GenerationHistoryQuery): Promise<void> {
  await setHistoryFilters(next)
}

/** 确认入库：入库张数会体现在历史行里 */
async function onConfirm(): Promise<void> {
  const imported = await confirm()
  if (imported > 0) touchHistory()
}

/** 丢弃本批：这行记录随后就没了，历史必须跟上（否则展开时还看得到已丢弃的批次） */
async function onDiscard(): Promise<void> {
  await discard()
  touchHistory()
}

/** 批次进入终态：展开时立刻刷新；收起时只打脏标记，避免看不见的表格白拉接口 */
watch(
  () => run.value?.status,
  (st) => {
    if (!st || !['done', 'failed', 'cancelled'].includes(st)) return
    if (historyVisible.value) void refreshHistory()
    else historyDirty.value = true
  },
)

/** 解析 `?ref=` / `?refs=` 里的素材 ID（单张详情与作品全部图片共用一套预填入口）。 */
function queryIdList(value: unknown): string[] {
  if (typeof value === 'string') {
    return value
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean)
  }
  if (Array.isArray(value)) return value.flatMap((item) => queryIdList(item))
  return []
}

/** 从素材详情单张改款 / 人物作品一键出图跳进来时带的参考素材 ID（预填并切档位）。 */
const initialRefIds = [
  ...new Set([...queryIdList(route.query.ref), ...queryIdList(route.query.refs)]),
].join(',')
/** 从素材详情「图生图（未审查）」跳进来时显式指定的档位（缺省按图生图自动挑就绪档位） */
const initialModelKey = typeof route.query.model === 'string' ? route.query.model.trim() : ''
/** 从素材详情「换个姿势」跳进来：进页面就打开姿势选择器（参考图由 ref 参数预填） */
const initialPoseLib = route.query.pose_lib === '1'
/** 从素材详情「换个姿势」跳进来：默认走云端换姿势，且不预选姿态 */
const initialPoseCloud = route.query.pose_cloud === '1'

// ── 已选参考图：拉缩略图供「描述框上方」的缩略图条与浏览大图 ──
const referenceGalleryVisible = ref(false)
const referenceGalleryIndex = ref(0)

/** 拉一批参考素材的元数据，并按传入顺序重排（接口返回顺序不保证，实测是倒序） */
async function fetchReferenceItems(
  ids: string[],
): Promise<Array<{ id: string; file_path: string; thumbnail_path?: string | null }>> {
  const data = await fetchInspirations({ ids: ids.join(','), size: ids.length })
  const byId = new Map(data.items.map((i) => [i.id, i]))
  return ids
    .map((id) => byId.get(id))
    .filter((i): i is (typeof data.items)[number] => Boolean(i))
    .map((i) => ({
      id: i.id,
      file_path: i.file_path,
      thumbnail_path: i.thumbnail_path,
    }))
}

/**
 * 缩略图数据：**防抖 300ms + 丢过期响应**（见 `useReferenceItems`）。
 *
 * 手输 id 时 v-model 每敲一个字符都抛一次选择变化，不做防抖就会一个字符发一次请求，
 * 且响应乱序会让缩略图条闪来闪去。
 */
const { items: referenceItems, set: setReferenceIds } = useReferenceItems(fetchReferenceItems)

function onReferenceIdsChange(ids: string[]): void {
  setReferenceIds(ids)
}

function openReferenceGallery(index: number): void {
  if (!referenceItems.value.length) return
  referenceGalleryIndex.value = index
  referenceGalleryVisible.value = true
}

// ── 对比视图（与「点图看大图」的灯箱是两条独立路径：各自的索引与状态）──
const compareVisible = ref(false)
const compareIndex = ref(0)

/** 对比用的候选图（只挑弹窗需要的字段，避免把整条 run 传进去） */
const compareItems = computed(() =>
  candidates.value.map((item) => ({
    url: item.url,
    seed: item.seed,
    filename: item.filename,
    imported: item.imported,
  })),
)

/** 本批用到的参考素材 id：后端把 params.reference_ids 存下来了（顺序即参考顺序） */
const compareRefIds = computed<string[]>(() => {
  const params = run.value?.params as { reference_ids?: unknown } | undefined
  const ids = params?.reference_ids
  return Array.isArray(ids) ? ids.map(String).filter(Boolean) : []
})

function openCompare(index: number): void {
  compareIndex.value = index
  compareVisible.value = true
}

onMounted(() => {
  void loadStatus()
  // 历史默认收起 → 不在挂载时拉（首次展开时 refreshHistory 才发请求）
})
onUnmounted(stopPoll)
</script>

<template>
  <div class="gen-page">
    <div class="gen-head">
      <div>
        <h2 class="page-title gen-title">本地出图</h2>
        <div class="gen-sub">
          用本机 ComfyUI 或云端 Seedream
          生成穿搭图；生成结果先进候选区，勾选后才入库（本地/云端出图均默认通过质量审核； 标记「AI
          生成」）。
        </div>
      </div>
      <a-button :loading="statusLoading" @click="loadStatus">刷新环境</a-button>
    </div>

    <!-- 环境未就绪：给可执行引导，而不是让用户点了才失败 -->
    <a-alert v-if="status && !ready" type="warning" class="gen-alert">
      {{ status.reason || '出图环境未就绪' }}
      <div class="gen-hint">
        启动方式：双击 <code>D:\AI\ComfyUI\run_nvidia_gpu.bat</code>，等浏览器能打开
        <code>http://127.0.0.1:8188</code> 后点「刷新环境」。
        <template v-if="!status.ark?.ready">
          / 云端出图未启用：在 backend/.env 设置 ARK_ENABLED=true 与 ARK_API_KEY 后重启后端。
        </template>
      </div>
    </a-alert>
    <!-- 本地 ComfyUI 没起来但云端已就绪：不要把 undefined GiB 当成功横幅展示 -->
    <a-alert
      v-else-if="status && status.ark?.ready && !status.comfyui.version"
      type="success"
      class="gen-alert"
    >
      云端 Seedream 就绪 · {{ status.ark.model }}（仅云端档位可用；本地 ComfyUI 未启动）
      <span class="gen-hint">素材图 + 姿态图会上传到火山引擎方舟；本地档位需先启动 ComfyUI。</span>
    </a-alert>
    <a-alert v-else-if="status" type="success" class="gen-alert">
      ComfyUI {{ status.comfyui.version }} 就绪 · 显存 {{ status.comfyui.vram_free_gib }} /
      {{ status.comfyui.vram_total_gib }} GiB 可用
      <span v-if="status.ark?.ready" class="gen-hint"> · 云端 Seedream 已就绪</span>
      <span v-if="status.ollama_resident.length" class="gen-hint">
        · Ollama 占用：{{
          status.ollama_resident.map((m) => m.name).join('、')
        }}（出图会等待其释放）
      </span>
    </a-alert>

    <div class="gen-grid">
      <!-- 左：参数 -->
      <a-card class="gen-card" :bordered="false">
        <GenerateParamForm
          ref="paramForm"
          :status="status"
          :ready="ready"
          :submitting="submitting"
          :active="active"
          :initial-ref-ids="initialRefIds"
          :initial-model-key="initialModelKey"
          :initial-pose-lib="initialPoseLib"
          :initial-pose-cloud="initialPoseCloud"
          :models-meta-fallback="cachedModelsMeta"
          :prompt-from="promptFrom"
          :prompt-from-qwen4="promptFromQwen4"
          :reference-items="referenceItems"
          @submit="submit"
          @submit-batch="submitBatch"
          @cancel="cancel"
          @reference-ids-change="onReferenceIdsChange"
          @browse-references="openReferenceGallery"
        />
      </a-card>

      <!-- 右：进度与候选 -->
      <a-card class="gen-card" :bordered="false">
        <!-- 失败批次保留现场，只让用户显式点重试（不自动重发、不重复计费） -->
        <a-alert
          v-if="lastBatchFailures.length"
          type="warning"
          class="gen-alert"
          style="margin-bottom: 12px"
        >
          <template #title>
            有 {{ lastBatchFailures.length }} 个批次提交失败（失败参数已保留）
          </template>
          <div class="gen-hint">首个失败：{{ lastBatchFailures[0]?.error }}</div>
          <a-button
            size="small"
            type="primary"
            :loading="submitting"
            style="margin-top: 8px"
            @click="onRetryFailedBatches"
          >
            重试失败批次（{{ lastBatchFailures.length }}）
          </a-button>
        </a-alert>

        <GenerateCandidatesPanel
          :run="run"
          :candidates="candidates"
          :selected="selected"
          :pornographic="pornographic"
          :local-generation="isLocalGeneration"
          :stage-text="stageText"
          :last-seed="lastSeed"
          :seed-supported="seedSupported"
          :submitting="submitting"
          :importing="importing"
          @preview="openLightbox"
          @toggle="toggle"
          @toggle-pornographic="togglePornographic"
          @regenerate="regenerate"
          @select-all="selectAll"
          @clear-selection="clearSelection"
          @confirm="onConfirm"
          @discard="onDiscard"
          @compare="openCompare"
        />
      </a-card>
    </div>

    <!-- 候选图大图浏览：复用素材库的灯箱（缩放/拖动/左右切换都有） -->
    <ImageLightbox
      :show="lightboxVisible"
      :image-paths="candidateUrls"
      :initial-index="lightboxIndex"
      :url-resolver="resolveCandidateUrl"
      @close="lightboxVisible = false"
    />

    <!-- 两批对比（C1）：从生成历史选两行进来 -->
    <GenerateRunCompareModal v-model:visible="compareRunsVisible" :run-ids="compareRuns" />

    <!-- 已选参考图的大图浏览（从描述框上方的缩略图条点进来） -->
    <ReferenceGalleryModal
      v-model:visible="referenceGalleryVisible"
      :items="referenceItems"
      :start-index="referenceGalleryIndex"
    />

    <!-- 对比：参考图 ↔ 生成图（独立弹窗；打开它不会影响候选勾选与灯箱状态） -->
    <GenerateCompareModal
      :visible="compareVisible"
      :candidates="compareItems"
      :initial-index="compareIndex"
      :reference-ids="compareRefIds"
      @update:visible="compareVisible = $event"
    />

    <!-- 生成历史：默认收起（同参重跑入口；历史只存参数，图在候选区，过期会被清理）。
         收起时连表格都不渲染、也不发请求——出图页的主线是「填参数 → 生成 → 入库」 -->
    <div class="gen-history-toggle">
      <a-button size="mini" @click="historyVisible ? closeHistory() : toggleHistory()">
        {{ historyVisible ? '收起生成历史' : '展开生成历史' }}
        <span v-if="!historyVisible && history.length">（{{ history.length }} 条）</span>
      </a-button>
      <span class="gen-hint">
        同参重跑 / 删除记录；默认隐藏，展开才加载（不影响当前批次的候选与勾选）
      </span>
    </div>
    <a-card v-if="historyVisible" class="gen-card gen-history" :bordered="false">
      <GenerateHistoryTable
        ref="historyTable"
        :history="history"
        :total="historyTotal"
        :page="historyPage"
        :size="historyPageSize"
        :filters="historyFilters"
        :loading="historyLoading"
        :submitting="submitting"
        :deleting-id="deletingId"
        :status="status"
        :importing="historyImporting"
        :stats="historyStats"
        :keep-days="historyKeepDays"
        @refresh="refreshHistory"
        @retry="retry"
        @remove="removeRun"
        @page-change="setHistoryPage"
        @update:filters="onHistoryFilters"
        @import-selected-batch="onImportFromHistory"
        @toggle-favorite="onToggleFavorite"
        @save-meta="onSaveHistoryMeta"
        @apply-to-form="onApplyHistoryToForm"
        @open-imported="onOpenImported"
        @export="onExportHistory"
        @filter-by-reference="onFilterByReference"
        @compare-runs="onCompareRuns"
      />
    </a-card>
  </div>
</template>

<style scoped>
.gen-page {
  padding: 16px;
}
.gen-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 12px;
}
.gen-title {
  margin: 0 0 4px;
  font-size: 18px;
}
.gen-sub {
  color: var(--ink-3);
  font-size: 12px;
}
.gen-alert {
  margin-bottom: 12px;
}
.gen-hint {
  color: var(--ink-3);
  font-size: 12px;
  line-height: 1.7;
}
.gen-hint code {
  padding: 0 3px;
  border-radius: 3px;
  background: var(--sheet-2);
}
.gen-grid {
  display: grid;
  grid-template-columns: minmax(320px, 420px) 1fr;
  gap: 12px;
}
@media (max-width: 900px) {
  .gen-grid {
    grid-template-columns: 1fr;
  }
}
.gen-card {
  background: var(--sheet);
}
.gen-label {
  font-size: 13px;
  font-weight: 600;
  margin: 12px 0 6px;
}
.gen-result-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.gen-empty {
  color: var(--ink-3);
  font-size: 13px;
  padding: 24px 0;
  text-align: center;
}
.gen-history {
  margin-top: 8px;
}
.gen-history-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  flex-wrap: wrap;
}

/* ── 印样台：出图工作台（参数区 + 候选区）── */
.gen-page {
  max-width: 1600px;
  margin: 0 auto;
  padding: 0 0 32px;
}

.gen-head {
  align-items: flex-end;
  margin-bottom: 18px;
}

.gen-sub {
  color: var(--ink-2);
  font-size: 13px;
  line-height: 1.8;
  max-width: 52em;
}

.gen-grid {
  gap: 20px;
}

.gen-card {
  background: var(--sheet);
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
}

.gen-alert {
  border-radius: var(--radius-sm);
}

/* 375：书眉允许换行，说明文字与刷新按钮不再挤在一条线上 */
@media (max-width: 767px) {
  .gen-head {
    flex-wrap: wrap;
    row-gap: 10px;
  }

  .gen-sub {
    font-size: 13px;
    line-height: 1.8;
  }
}
</style>
