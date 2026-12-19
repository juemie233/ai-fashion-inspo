<script setup lang="ts">
/** 上传页：拖拽/粘贴/URL/文件夹，预览编辑，元数据，队列管理，去重检测。 */

import { getApiErrorMessage } from '@/utils/apiError'
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { useInspirationsStore } from '@/stores/inspirations'
import {
  addTagsToInspiration,
  analyzeInspiration,
  importInspirationFromUrl,
} from '@/api/inspirations'
import { checkDuplicateHash } from '@/api/admin'
import { bloggersApi, type PersonBrief } from '@/api/persons'
import type { UploadQueueItem } from '@/types/upload'
import { useUploadPrefs } from '@/composables/useUploadPrefs'
import { useRecentUploads } from '@/composables/useRecentUploads'
import { isVideoFile } from '@/utils/media'
import { openInNewTab } from '@/utils/openInNewTab'
import { MAX_UPLOAD_QUEUE_SIZE } from '@/constants/upload'
import UploadDropZone from '@/components/upload/UploadDropZone.vue'
import UploadQueue from '@/components/upload/UploadQueue.vue'
import UploadOptionsPanel from '@/components/upload/UploadOptionsPanel.vue'
import RecentUploads from '@/components/upload/RecentUploads.vue'

const router = useRouter()
const store = useInspirationsStore()

// ── 偏好（localStorage 持久化）──
const { autoAnalyze, afterUpload, skipDuplicates, savePrefs } = useUploadPrefs()

// ── 最近上传（sessionStorage 持久化）──
const { recentUploads, prependRecent } = useRecentUploads()

// ── 可上传扩展名（含视频；命名用 UPLOAD 而非 IMG 避免误导）──
const UPLOAD_EXTS = new Set(['.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.mp4'])

// ── 拖拽状态 ──
const isDragging = ref(false)
const dragCount = ref(0)

// ── 预览队列 ──
const queue = ref<UploadQueueItem[]>([])

// ── 上传状态 ──
const uploading = ref(false)
const uploadSpeed = ref('')
let _lastBytes = 0
let _lastTime = 0

// ── 停止上传 ──
let _stopRequested = false
let _abortCtrl: AbortController | null = null

/** 停止上传：中止当前请求并中断队列循环，剩余文件保持「待上传」可再次开始 */
function stopUpload() {
  _stopRequested = true
  _abortCtrl?.abort()
}

// ── 元数据 ──
const sourceAuthor = ref('')
const quickTags = ref('')

// ── 绑定穿搭博主：上传成功后把素材关联到所选博主（可选，不选=不绑定）──
const linkBloggerId = ref<number>()
/** 博主候选（全部已建博主，名称搜索过滤） */
const bloggerOptions = ref<Array<{ label: string; value: number }>>([])

/** 分页拉取全部穿搭博主作为候选池（与 PersonLinkSection 一致，单页上限 200） */
async function loadBloggers() {
  try {
    const all: PersonBrief[] = []
    let page = 1
    while (true) {
      const { items, total } = await bloggersApi.fetchList({ page, size: 200, sort: 'count' })
      all.push(...items)
      if (all.length >= total || items.length === 0) break
      page += 1
    }
    bloggerOptions.value = all.map((b) => ({ label: b.name, value: b.id }))
  } catch {
    // 博主列表加载失败静默：下拉为空，不影响上传主流程
    bloggerOptions.value = []
  }
}

// ── URL 导入 ──
const urlInput = ref('')
const urlImporting = ref(false)

// ── 视频预览（模态框）──
const videoModalOpen = ref(false)
const videoModalSrc = ref('')

// ── 去重 ──
let _dedupHashes = new Set<string>()

// ── 拖拽处理 ──
function onDragEnter(e: DragEvent) {
  e.preventDefault()
  isDragging.value = true
  dragCount.value = e.dataTransfer?.items.length || 0
}
function onDragOver(e: DragEvent) {
  e.preventDefault()
}
function onDragLeave(e: DragEvent) {
  if ((e.currentTarget as HTMLElement)?.contains(e.relatedTarget as HTMLElement)) return
  isDragging.value = false
}
function onDrop(e: DragEvent) {
  e.preventDefault()
  isDragging.value = false
  const files = Array.from(e.dataTransfer?.files || [])
  if (files.length > 0) addFiles(files)
}

// ── 剪贴板粘贴 ──
function onPaste(e: ClipboardEvent) {
  const items = e.clipboardData?.items
  if (!items) return
  const files: File[] = []
  for (const item of items) {
    if (item.type.startsWith('image/')) {
      const file = item.getAsFile()
      if (file) files.push(file)
    }
  }
  if (files.length > 0) addFiles(files)
}

// ── 添加文件到队列 ──
function addFiles(files: File[]) {
  const imageFiles = files.filter((f) => {
    const ext = '.' + (f.name.split('.').pop()?.toLowerCase() || '')
    return UPLOAD_EXTS.has(ext)
  })
  if (imageFiles.length === 0) {
    Message.warning('没有可识别的图片文件')
    return
  }
  // 数量校验：队列已有 + 本次拖入超过上限时，按剩余容量截断
  const remaining = MAX_UPLOAD_QUEUE_SIZE - queue.value.length
  const accepted = remaining > 0 ? imageFiles.slice(0, remaining) : []
  if (accepted.length < imageFiles.length) {
    if (remaining <= 0) {
      Message.warning(`队列已满（最多 ${MAX_UPLOAD_QUEUE_SIZE} 个），未添加任何文件`)
    } else {
      Message.warning(
        `队列已接近上限：本次仅保留前 ${accepted.length} 个文件（上限 ${MAX_UPLOAD_QUEUE_SIZE} 个）`,
      )
    }
  }
  for (const file of accepted) {
    const id = crypto.randomUUID()
    queue.value.push({
      id,
      file,
      thumbnail: URL.createObjectURL(file),
      status: 'pending',
      progress: 0,
    })
  }
}

// ── 移除队列项 ──
function removeFromQueue(id: string) {
  const item = queue.value.find((q) => q.id === id)
  if (item) URL.revokeObjectURL(item.thumbnail)
  queue.value = queue.value.filter((q) => q.id !== id)
}

function clearQueue() {
  queue.value.forEach((q) => URL.revokeObjectURL(q.thumbnail))
  queue.value = []
}

// ── 去重检测 ──
async function checkDuplicate(file: File): Promise<boolean> {
  const buffer = await file.arrayBuffer()
  const hashBuf = await crypto.subtle.digest('SHA-256', buffer)
  const hash = Array.from(new Uint8Array(hashBuf))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
  if (_dedupHashes.has(hash)) return true
  _dedupHashes.add(hash) // 记录已检测哈希，同批队列内直接拦截重复文件
  try {
    if (await checkDuplicateHash(hash)) return true
  } catch {
    /* 忽略 */
  }
  return false
}

// ── 开始上传 ──
async function startUpload() {
  const pending = queue.value.filter((q) => q.status === 'pending')
  if (pending.length === 0) {
    Message.warning('没有待上传的文件')
    return
  }
  uploading.value = true
  _stopRequested = false
  _abortCtrl = new AbortController()
  const abortSignal = _abortCtrl.signal
  _lastBytes = 0
  _lastTime = Date.now()
  uploadSpeed.value = ''

  const tags = quickTags.value
    .split(/[,，\s]+/)
    .map((t) => t.trim())
    .filter(Boolean)

  let taggedCount = 0 // 快速标签添加成功数
  let tagFailedCount = 0 // 快速标签添加失败数
  let linkedCount = 0 // 博主绑定成功数
  let linkFailedCount = 0 // 博主绑定失败数

  for (const item of pending) {
    if (_stopRequested) break

    // 去重检测
    if (skipDuplicates.value) {
      const dup = await checkDuplicate(item.file)
      if (dup) {
        item.status = 'duplicate'
        item.errorMsg = '文件已存在'
        continue
      }
    }

    item.status = 'uploading'
    try {
      const formData = new FormData()
      formData.append('file', item.file)
      formData.append('source_type', 'manual_upload')
      if (sourceAuthor.value.trim()) formData.append('source_author', sourceAuthor.value.trim())

      const result = await store.upload(formData, makeProgressHandler(item), abortSignal)
      item.status = 'done'
      item.resultId = result.id
      item.progress = 100

      // 自动 AI 分析：后端只负责入队（worker 执行），保持 fire-and-forget；
      // 分析结果到「分析历史 / 任务管理」查看，不阻塞上传主流程
      if (autoAnalyze.value) {
        analyzeInspiration(result.id).catch(() => {})
      }

      // 绑定穿搭博主（幂等关联；失败不影响上传主流程，只计数提示）
      if (linkBloggerId.value) {
        try {
          await bloggersApi.link(result.id, [linkBloggerId.value])
          linkedCount++
          // 来源可信场景（F2 下载博主作品）：归属绑定后异步触发「主脸绑定」——
          // 后台检测素材人脸、主脸直接绑定该博主（合照仅绑主脸，无人脸不绑）
          bloggersApi.bindFace(linkBloggerId.value, result.id).catch(() => {})
        } catch {
          linkFailedCount++
        }
      }

      // 关联快速标签（自由类目，来源为手动）
      if (tags.length > 0) {
        try {
          await addTagsToInspiration(result.id, tags, 'free', 'manual')
          taggedCount++
        } catch {
          tagFailedCount++
        }
      }

      prependRecent(result.id, result.thumbnail_path ?? null, result.file_path, result.media_type)
      _lastBytes += item.file.size
    } catch (e) {
      if (_stopRequested) {
        // 用户主动停止：当前项回滚为待上传，剩余队列保持原样
        item.status = 'pending'
        item.progress = 0
        break
      }
      item.status = 'failed'
      item.errorMsg = getApiErrorMessage(e, '上传失败')
    }
  }

  const stopped = _stopRequested
  _abortCtrl = null
  uploading.value = false
  uploadSpeed.value = ''
  const done = queue.value.filter((q) => q.status === 'done').length
  const failed = queue.value.filter((q) => q.status === 'failed').length
  const dups = queue.value.filter((q) => q.status === 'duplicate').length

  if (stopped) {
    const remain = queue.value.filter((q) => q.status === 'pending').length
    Message.info(`已停止上传：完成 ${done} 个，剩余 ${remain} 个待上传`)
    return
  }

  const parts = [`${done} 成功`]
  if (failed > 0) parts.push(`${failed} 失败`)
  if (dups > 0) parts.push(`${dups} 已跳过`)
  Message.success('上传完成：' + parts.join('，'))

  // 快速标签处理结果提示
  if (tags.length > 0) {
    if (taggedCount > 0) Message.success(`已为 ${taggedCount} 个素材添加快速标签`)
    if (tagFailedCount > 0) Message.warning(`${tagFailedCount} 个素材快速标签添加失败`)
  }

  // 博主绑定结果提示
  if (linkBloggerId.value) {
    if (linkedCount > 0) Message.success(`已绑定穿搭博主 ${linkedCount} 个素材`)
    if (linkFailedCount > 0) Message.warning(`${linkFailedCount} 个素材博主绑定失败`)
  }

  // 上传后行为
  if (afterUpload.value === 'home') router.push('/')
  else if (afterUpload.value === 'models?tab=queue') {
    router.push({ path: '/models', query: { tab: 'queue' } })
  } else if (afterUpload.value === 'detail' && done === 1) {
    const uploaded = queue.value.find((q) => q.status === 'done')
    // 新开标签页查看详情（被浏览器拦截时降级当前页跳转）
    if (uploaded?.resultId) goToDetail(uploaded.resultId)
  }
}

// ── URL 导入 ──
async function importFromUrl() {
  const url = urlInput.value.trim()
  if (!url) return
  urlImporting.value = true
  try {
    const tags = quickTags.value
      .split(',')
      .map((t) => t.trim())
      .filter(Boolean)
    const data = await importInspirationFromUrl<{
      id: string
      thumbnail_path: string | null
      file_path: string
      media_type: string
    }>({
      url,
      source_author: sourceAuthor.value.trim() || undefined,
      tags,
    })
    Message.success('URL 导入成功')
    prependRecent(data.id, data.thumbnail_path, data.file_path, data.media_type)
    urlInput.value = ''
    if (autoAnalyze.value) {
      // 同上：URL 导入后的自动分析仍 fire-and-forget（任务入队即返回）
      analyzeInspiration(data.id).catch(() => {})
    }
    // 绑定穿搭博主（幂等；失败仅提示，不影响导入结果）
    if (linkBloggerId.value) {
      try {
        await bloggersApi.link(data.id, [linkBloggerId.value])
        Message.success('已绑定所选穿搭博主')
        // 归属绑定后异步触发「主脸绑定」（来源可信场景，合照仅绑主脸）
        bloggersApi.bindFace(linkBloggerId.value, data.id).catch(() => {})
      } catch {
        Message.warning('博主绑定失败')
      }
    }
  } catch (e) {
    Message.error(getApiErrorMessage(e, 'URL 导入失败'))
  } finally {
    urlImporting.value = false
  }
}

// ── 视频预览 ──
/** 点击队列中的视频项，在模态框中播放预览 */
function previewQueueItem(item: UploadQueueItem) {
  if (!isVideoFile(item.file)) return
  videoModalSrc.value = item.thumbnail
  videoModalOpen.value = true
}

/** 生成上传进度回调：更新单项百分比并计算整体速度 */
function makeProgressHandler(item: UploadQueueItem) {
  return (e: any) => {
    if (e?.total > 0) {
      item.progress = Math.min(100, Math.round((e.loaded / e.total) * 100))
    }
    const totalBytes = _lastBytes + (e?.loaded || 0)
    const elapsed = (Date.now() - _lastTime) / 1000
    const mbps = elapsed > 0 ? totalBytes / 1024 / 1024 / elapsed : 0
    uploadSpeed.value = `${item.progress}% · ${mbps.toFixed(1)} MB/s`
  }
}

/** 新开浏览器标签页查看素材详情（不离开上传页，保留上传队列与最近上传状态）。
 *  非用户手势触发时（如上传完成后自动打开）可能被浏览器拦截，此时降级为当前页跳转，
 *  避免「点了没反应」；openInNewTab 的返回值可靠（内部不使用 noopener feature——
 *  带 noopener 时 window.open 恒返回 null，会把「成功打开」误判为「被拦截」）。 */
function goToDetail(id: string) {
  const { href } = router.resolve({ path: `/detail/${id}` })
  if (!openInNewTab(href)) router.push(`/detail/${id}`)
}

// ── 队列统计 ──
const queuePending = computed(() => queue.value.filter((q) => q.status === 'pending').length)
const queueDone = computed(() => queue.value.filter((q) => q.status === 'done').length)
const queueFailed = computed(() => queue.value.filter((q) => q.status === 'failed').length)
const queueDups = computed(() => queue.value.filter((q) => q.status === 'duplicate').length)

// ── 快捷键 ──
/** 清空队列确认弹窗是否可见（按钮与 Esc 共用同一确认） */
const showClearConfirm = ref(false)

function onKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    // 与 SearchView.onGlobalKeydown 对齐：焦点在输入框/文本域时放行，避免干扰输入
    const target = e.target as HTMLElement | null
    const tag = target?.tagName
    if (tag === 'INPUT' || tag === 'TEXTAREA' || target?.isContentEditable) return
    // 任一弹窗打开时忽略，避免 Esc 关闭弹窗的同时误弹「清空队列」确认框
    if (videoModalOpen.value || showClearConfirm.value) return
    // Esc 不再直接清空队列，改为弹出确认，防止误触一次性清掉整批文件
    if (queue.value.length === 0 || uploading.value) return
    showClearConfirm.value = true
  }
}

// ── 生命周期 ──
onMounted(() => {
  document.addEventListener('paste', onPaste)
  document.addEventListener('keydown', onKeyDown)
  void loadBloggers()
})

onUnmounted(() => {
  document.removeEventListener('paste', onPaste)
  document.removeEventListener('keydown', onKeyDown)
  queue.value.forEach((q) => URL.revokeObjectURL(q.thumbnail))
})
</script>

<template>
  <div
    class="upload-page"
    @dragenter="onDragEnter"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDrop"
  >
    <h2 class="page-title">上传素材</h2>

    <!-- 拖拽覆盖层 -->
    <div v-if="isDragging" class="drag-overlay">
      <div class="drag-hint">
        <p>松开以上传{{ dragCount > 0 ? ` ${dragCount} 个` : '' }}文件</p>
      </div>
    </div>

    <!-- 上传区域 -->
    <UploadDropZone
      v-model:url-input="urlInput"
      :url-importing="urlImporting"
      :has-queue="queue.length > 0"
      @import-url="importFromUrl"
      @files-selected="addFiles"
    />

    <!-- 预览队列 -->
    <UploadQueue
      v-if="queue.length > 0"
      :queue="queue"
      :pending="queuePending"
      :done="queueDone"
      :failed="queueFailed"
      :dups="queueDups"
      :uploading="uploading"
      :speed="uploadSpeed"
      @clear="showClearConfirm = true"
      @remove="removeFromQueue"
      @preview="previewQueueItem"
    />

    <!-- 元数据 + 选项 -->
    <UploadOptionsPanel
      v-if="queue.length > 0"
      v-model:source-author="sourceAuthor"
      v-model:quick-tags="quickTags"
      v-model:auto-analyze="autoAnalyze"
      v-model:skip-duplicates="skipDuplicates"
      v-model:after-upload="afterUpload"
      v-model:link-blogger-id="linkBloggerId"
      :blogger-options="bloggerOptions"
      :uploading="uploading"
      :pending="queuePending"
      @save-prefs="savePrefs"
      @start="startUpload"
      @stop="stopUpload"
    />

    <!-- 最近上传 -->
    <RecentUploads
      v-if="recentUploads.length > 0"
      :items="recentUploads"
      @open-detail="goToDetail"
    />

    <!-- 清空队列确认弹窗 -->
    <a-modal
      v-model:visible="showClearConfirm"
      title="确认清空待上传队列？"
      @ok="clearQueue"
      @cancel="showClearConfirm = false"
      :ok-button-props="{ status: 'danger' }"
    >
      已选择的文件将全部移除，此操作不可恢复。
    </a-modal>

    <!-- 视频预览弹窗 -->
    <a-modal v-model:visible="videoModalOpen" title="视频预览" :width="640" :footer="false">
      <video
        v-if="videoModalSrc"
        :src="videoModalSrc"
        controls
        autoplay
        playsinline
        style="width: 100%; border-radius: var(--radius-md)"
      />
    </a-modal>
  </div>
</template>

<style scoped>
.upload-page {
  max-width: 780px;
  margin: 0 auto;
  padding-bottom: 40px;
}

/* 拖拽覆盖层 */
.drag-overlay {
  position: fixed;
  inset: 0;
  z-index: 999;
  background: var(--pine-soft);
  display: flex;
  align-items: center;
  justify-content: center;
}

.drag-hint {
  text-align: center;
  color: var(--pine);
}

.drag-icon {
  font-size: 80px;
  margin-bottom: 16px;
}

.drag-hint p {
  font-size: 24px;
  font-weight: 600;
  margin: 0;
}

/* ── 印样台页眉（与素材库同一条排印规则）── */
.upload-page {
  max-width: 860px;
  margin: 0 auto;
  padding-bottom: 48px;
}

.page-title {
  margin: 0 0 18px;
  padding-bottom: 14px;
  font-size: 32px;
  font-weight: 600;
  line-height: 1.1;
  color: var(--ink);
  border-bottom: 1px solid var(--line);
}

/* 拖拽覆盖层：纸面 + 墨线，不用紫色渐变毛玻璃 */
.drag-overlay {
  background: var(--glass);
  backdrop-filter: none;
}

.drag-hint {
  padding: 28px 40px;
  background: var(--sheet);
  border: 1px solid var(--ink);
  color: var(--ink);
}

.drag-hint p {
  font-size: 20px;
  font-weight: 600;
  margin: 0;
}

@media (max-width: 767px) {
  .page-title {
    font-size: 26px;
  }
}
</style>
